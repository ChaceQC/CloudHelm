"""SSH forwarding bound to one installation's key and verified host key."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from typing import Literal

from pydantic import Field, UUID4

from modules.collaboration.errors import TaskBoundaryError
from modules.platform_paths import state_path
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp


class ReconnectTunnelRequest(Contract):
    expected_installation_id: Identifier
    operation_id: UUID4


class RemoteTunnelView(Contract):
    target_id: Identifier
    installation_id: Identifier
    status: Literal["connected", "disconnected", "unconfigured"]
    reason: str | None
    checked_at: UtcTimestamp
    operation_id: UUID4 | None = None


def _directory(project_id: str, target_id: str, installation_id: str) -> Path:
    identity = json.dumps([project_id, target_id, installation_id]).encode("utf-8")
    return state_path("remote-tunnels", sha256(identity).hexdigest())


class TunnelLogin(Contract):
    host: str
    port: int
    username: str
    remote_port: int
    local_port: int
    ca_pem: str = Field(repr=False)
    reverse_tunnel_enabled: bool = True

    def prepare(self, project_id: str, target_id: str, installation_id: str, slug: str,
                known_hosts_line: str) -> str:
        directory = _directory(project_id, target_id, installation_id)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        keygen = shutil.which("ssh-keygen")
        if not keygen:
            raise TaskBoundaryError("ssh_binary_ssh_keygen_missing", status_code=503)
        subprocess.run(
            [keygen, "-t", "ed25519", "-N", "", "-C", f"cloudhelm-tunnel-{slug}", "-f", "id_ed25519"],
            cwd=directory, check=True, capture_output=True, timeout=15,
        )
        (directory / "known_hosts").write_text(known_hosts_line + "\n", encoding="utf-8")
        profile = directory / "login.json"
        profile.write_text(self.model_dump_json(), encoding="utf-8")
        profile.chmod(0o600)
        return (directory / "id_ed25519.pub").read_text(encoding="utf-8").strip()

    def ssh(self, *args: str) -> list[str]:
        return [
            "ssh", "-F", "/dev/null", "-p", str(self.port), "-oIdentityFile=id_ed25519",
            "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=/dev/null",
            "-oUserKnownHostsFile=known_hosts", "-oIdentitiesOnly=yes", "-oIdentityAgent=none",
            "-oBatchMode=yes", "-oConnectTimeout=8", "-oExitOnForwardFailure=yes",
            "-oServerAliveInterval=15", "-oServerAliveCountMax=2", "-oLogLevel=ERROR",
            *args, f"{self.username}@{self.host}",
        ]


def read_tunnel_endpoint(project_id: str, target_id: str, installation_id: str) -> tuple[str, int] | None:
    """只读返回已保存隧道的 (host, port)，不返回 ca_pem、username 或私钥路径。"""
    profile = _directory(project_id, target_id, installation_id) / "login.json"
    if not profile.is_file():
        return None
    try:
        login = TunnelLogin.model_validate_json(profile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    host = login.host.strip()
    if not host or type(login.port) is not int or not (1 <= login.port <= 65535):
        return None
    return host, login.port


def start_application_forward(*, project_id: str, target_id: str, installation_id: str,
                              local_port: int, application_port: int) -> subprocess.Popen[bytes]:
    """The authorised caller owns this process and verifies the application response."""
    directory = _directory(project_id, target_id, installation_id)
    profile = directory / "login.json"
    if not profile.is_file():
        raise TaskBoundaryError("ssh_tunnel_not_configured", status_code=409)
    login = TunnelLogin.model_validate_json(profile.read_text(encoding="utf-8"))
    return subprocess.Popen(
        login.ssh("-N", "-L", f"127.0.0.1:{local_port}:127.0.0.1:{application_port}"),
        cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _disconnect_reason(directory: Path) -> str:
    log = directory / "tunnel.log"
    if log.is_file():
        errors = log.read_text(encoding="utf-8", errors="replace").lower()
        for marker, reason in (
            ("host key verification failed", "主机指纹与安装时不符，请先核对目标机身份。"),
            ("permission denied", "SSH 拒绝了隧道密钥，请检查目标账号和公钥授权。"),
            ("remote port forwarding failed", "目标机回环端口被占用或 SSH 禁止反向转发。"),
            ("connection refused", "目标机拒绝连接，请检查 SSH 服务和端口。"),
            ("could not resolve", "无法解析目标机地址，请检查 DNS。"),
            ("no route to host", "无法到达目标机，请检查网络连接和路由。"),
            ("timed out", "目标机没有响应，请检查网络和 SSH 服务。"),
            ("timeout", "SSH 心跳超时，请检查网络和目标机状态。"),
            ("connection reset", "目标机重置了 SSH 连接。"),
            ("closed by remote host", "目标机已关闭 SSH 连接。"),
            ("broken pipe", "SSH 连接中断，请检查网络后重连。"),
        ):
            if marker in errors:
                return reason
    return "未找到运行中的 SSH 隧道，Hub 或目标机重启后需要重新连接。"


def _check_channel(directory: Path, login: TunnelLogin, reconnect: bool) -> str | None:
    if not (directory / "known_hosts").is_file() or not (directory / "id_ed25519").is_file():
        return "缺少安装时保存的主机指纹或隧道密钥，请检查 Hub 运行目录。"
    # OpenSSH runs in the installation directory so long state paths still fit a Unix socket.
    control = ("-S", "master.sock")
    try:
        current = subprocess.run(login.ssh(*control, "-O", "check"), cwd=directory,
                                 capture_output=True, timeout=3)
        if current.returncode:
            if not reconnect:
                return _disconnect_reason(directory)
            socket = directory / "master.sock"
            if socket.exists():
                if b"Connection refused" not in current.stderr:
                    return "无法确认原 SSH 连接是否已退出，请稍后重新检查。"
                socket.unlink()
            reverse = f"127.0.0.1:{login.remote_port}:127.0.0.1:{login.local_port}"
            # With ExitOnForwardFailure, -f waits for confirmation of the remote listener.
            (directory / "tunnel.log").unlink(missing_ok=True)
            started = subprocess.run(
                login.ssh(*control, "-M", "-N", "-f", "-E", "tunnel.log", "-R", reverse), cwd=directory,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, timeout=12,
            )
            if started.returncode:
                return _disconnect_reason(directory)
        # No fallback login if the master vanishes. The key forces the installed HTTPS check.
        probe = subprocess.run(
            [*login.ssh(*control, "-T", "-oProxyCommand=false"), "check-channel"],
            cwd=directory, input=login.ca_pem.encode("utf-8"), capture_output=True, timeout=8,
        )
    except subprocess.TimeoutExpired:
        return "SSH 连接或回连检查超时，请检查网络并稍后重新检查。"
    except FileNotFoundError:
        return "Hub 找不到 SSH 客户端，请检查 OpenSSH 安装。"
    if probe.returncode == 255:
        return "无法通过原 SSH 连接执行检查，请等待失效连接退出后重连。"
    if probe.returncode or b"cloudhelm-channel-ok" not in probe.stdout.splitlines():
        return "目标机经隧道访问 Hub 失败，请检查 Hub 的 HTTPS 服务、端口和证书。"
    return None


def inspect_tunnel(project_id: str, target_id: str, installation_id: str,
                   operation_id: UUID4 | None = None) -> RemoteTunnelView:
    directory = _directory(project_id, target_id, installation_id)
    profile = directory / "login.json"
    if not profile.is_file():
        return RemoteTunnelView(target_id=target_id, installation_id=installation_id,
            status="unconfigured", reason="Hub 没有这次安装的隧道配置。直连 HTTPS 的节点无需隧道。",
            checked_at=datetime.now(timezone.utc), operation_id=operation_id)

    with profile.open(encoding="utf-8") as handle:
        if operation_id:
            import fcntl

            # Duplicate submissions share one result per installation, even after an API restart.
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = directory / f"{operation_id}.json"
            if result.is_file():
                return RemoteTunnelView.model_validate_json(result.read_text(encoding="utf-8"))
        login = TunnelLogin.model_validate_json(handle.read())
        if not login.reverse_tunnel_enabled:
            view = RemoteTunnelView(
                target_id=target_id, installation_id=installation_id,
                status="unconfigured",
                reason="直连 HTTPS 节点无需反向隧道；已配置按需 SSH 本地转发用于访问已部署应用。",
                checked_at=datetime.now(timezone.utc), operation_id=operation_id,
            )
            if operation_id:
                result.write_text(view.model_dump_json(), encoding="utf-8")
            return view
        reason = _check_channel(directory, login, operation_id is not None)
        view = RemoteTunnelView(target_id=target_id, installation_id=installation_id,
            status="disconnected" if reason else "connected", reason=reason,
            checked_at=datetime.now(timezone.utc), operation_id=operation_id)
        if operation_id:
            result.write_text(view.model_dump_json(), encoding="utf-8")
        return view
