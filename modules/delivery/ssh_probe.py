"""Check the intended Linux installation as the user who will run it, without provisioning anything."""

from pathlib import Path
import shlex

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.ssh_https import channel_available
from modules.delivery.ssh_transport import SshSession
from packages.contracts.nodes.remote_bootstrap import (
    RemoteBootstrapRequest,
    SshInstallCheck,
    SshProbeRequest,
    SshSystemProbe,
)
from packages.contracts.releases.build_requests import BuildPlatform

_LINUX_ARCH_TO_PLATFORM: dict[str, BuildPlatform] = {
    "x86_64": "linux/amd64",
    "amd64": "linux/amd64",
    "aarch64": "linux/arm64",
    "arm64": "linux/arm64",
}


def resolve_linux_platform(kernel: str, arch: str) -> BuildPlatform | None:
    if kernel != "Linux":
        return None
    return _LINUX_ARCH_TO_PLATFORM.get(arch.strip())

# Debian 把 dockerd 放在 /usr/sbin。uv 只查已安装的解释器，预检不下载依赖。
INSTALL_TOOLS = r"""
dockerd=/usr/bin/dockerd
if [ ! -x "$dockerd" ]; then dockerd=/usr/sbin/dockerd; fi
py="$(command -v python3.12 || uv python find --no-python-downloads 3.12 2>/dev/null || command -v python3 || true)"
"""

# Emit only requested facts. This works even on a host without a Python interpreter.
_SYSTEM_FACTS = r"""set -eu
export LC_ALL=C
""" + INSTALL_TOOLS + r"""
fact() { printf 'ch.%s=%s\n' "$1" "$2"; }
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then fact "$name" 1; else fact "$name" 0; fi; }
fact uid "$(id -u)"
fact os "$(. /etc/os-release 2>/dev/null && printf '%s' "$PRETTY_NAME" || uname -s)"
fact kernel "$(uname -s)"
fact arch "$(uname -m)"
systemd_ready() {
    [ -d /run/systemd/system ] && command -v systemd-run && command -v journalctl &&
        systemctl is-system-running | grep -Eq '^(running|degraded)$'
}
controllers_ready() {
    if [ -f /sys/fs/cgroup/cgroup.controllers ]; then
        for controller in cpu memory pids; do
            grep -qw "$controller" /sys/fs/cgroup/cgroup.controllers || return 1
        done
        return 0
    fi
    [ -d /sys/fs/cgroup/cpu ] && [ -d /sys/fs/cgroup/memory ] && [ -d /sys/fs/cgroup/pids ] &&
        [ -f /sys/fs/cgroup/cpu/cpu.cfs_quota_us ] &&
        [ -f /sys/fs/cgroup/memory/memory.limit_in_bytes ] &&
        { [ -f /sys/fs/cgroup/pids/pids.max ] || [ -f /sys/fs/cgroup/pids/system.slice/pids.max ] || [ -f /sys/fs/cgroup/pids/cgroup.procs ]; }
}
check systemd systemd_ready
check cgroup controllers_ready
check dockerd "$dockerd" --version
check docker docker --version
check iptables /usr/sbin/iptables --version
fact python "$("$py" -B -I -c 'import platform; print(platform.python_version())' 2>/dev/null || true)"
check uv uv --version
check venv "$py" -B -I -c 'import ensurepip, venv; ensurepip.version()'
if [ "$storage" = loopback_ext4 ]; then
    loop_ready() {
        [ -c /dev/loop-control ] && [ -x /usr/sbin/mkfs.ext4 ] && command -v systemd-escape &&
            command -v losetup && { grep -qw ext4 /proc/filesystems || modinfo ext4; }
    }
    check storage loop_ready
    root=/var/lib
    [ ! -d /var/lib/cloudhelm-remote ] || root=/var/lib/cloudhelm-remote
else
    check storage "$py" -B -I -c '
import os, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve(strict=True)
sys.exit(not (root != Path("/") and root.is_dir() and root.is_mount() and os.access(root, os.W_OK)))' "$root"
fi
fact free "$(df -PB1 -- "$root" 2>/dev/null | awk 'NR==2 {print $4}')"
fact size "$(df -PB1 -- "$root" 2>/dev/null | awk 'NR==2 {print $2}')"
"""


def probe_installation(session: SshSession, request: SshProbeRequest | RemoteBootstrapRequest,
                       ca_pem: str) -> SshSystemProbe:
    script = (f"storage={request.storage_mode}\nroot={shlex.quote(request.existing_mount_root or '')}\n"
              + _SYSTEM_FACTS)
    if request.connection_mode == "direct_https" and ca_pem:
        source = Path(__file__).with_name("ssh_https.py").read_text(encoding="utf-8")
        script += (f"\"$py\" -B -I - <<'PYTLS' 2>/dev/null || true\n{source}\n"
                   f"print('ch.https=' + str(int(channel_available({request.hub_remote_url!r}, {ca_pem!r}))))\n"
                   "PYTLS\n")
    sudo = session.username != "root"
    proc = session.run_bash(script, sudo=sudo, sudo_password=request.sudo_password, timeout=25)
    if sudo and proc.returncode not in (0, 255):
        # An account without sudo can still see which other requirements are missing.
        proc = session.run_bash(script, timeout=20)
    if proc.returncode:
        raise TaskBoundaryError("ssh_authentication_or_probe_failed", status_code=409)
    facts = dict(line[3:].split("=", 1) for line in proc.stdout.splitlines()
                 if line.startswith("ch.") and "=" in line)
    try:
        privilege = "unprivileged"
        if facts["uid"] == "0":
            privilege = ("sudo_password" if request.sudo_password else "sudo_nopasswd") if sudo else "root"
        return SshSystemProbe(
            os_pretty_name=facts["os"][:160], arch=facts["arch"][:32],
            cgroup_v2=facts["cgroup"], systemd_active=facts["systemd"],
            dockerd_present=facts["dockerd"], iptables_present=facts["iptables"],
            python3_present=bool(facts["python"]), uv_present=facts["uv"],
            privilege_mode=privilege, free_disk_bytes=int(facts["free"] or 0),
            checks=_installation_checks(request, facts, privilege, ca_pem),
        )
    except (KeyError, ValueError):
        raise TaskBoundaryError("ssh_probe_output_invalid", status_code=409) from None


def _installation_checks(request, facts, privilege, ca_pem):
    checks = []

    def check(key, passed, success, failure):
        checks.append(SshInstallCheck(key=key, passed=passed, detail=success if passed else failure))

    check("privilege", privilege != "unprivileged",
          "已取得 root 权限" if privilege == "root" else "已验证 sudo 权限",
          "需要 root 或可执行安装脚本的 sudo 权限，请核对 sudo 密码")
    platform = resolve_linux_platform(facts["kernel"], facts["arch"])
    check(
        "platform",
        platform is not None,
        f"Linux {platform.split('/', 1)[1]}（{facts['arch']}）" if platform is not None else "",
        f"需要 Linux amd64（x86_64）或 arm64（aarch64），当前为 {facts['kernel']} {facts['arch']}",
    )
    check("systemd", facts["systemd"] == "1", "systemd 正在运行", "检查 systemd、systemd-run 和 journalctl")
    check("cgroup", facts["cgroup"] == "1", "cgroup 可限制 CPU、内存和进程数",
          "需要 cgroup 的 cpu、memory、pids 控制器")
    check("dockerd", facts["dockerd"] == "1", "已安装 Docker Engine", "在 /usr/bin 和 /usr/sbin 中找不到可执行的 dockerd")
    check("docker", facts["docker"] == "1", "已安装 Docker CLI", "找不到可用的 docker 命令")
    check("iptables", facts["iptables"] == "1", "已安装 iptables", "缺少 /usr/sbin/iptables 或无法执行")
    version = facts["python"] or "未安装"
    check("python", version.startswith("3.12."), f"Python {version}", f"需要 Python 3.12，当前为 {version}")
    uv = facts["uv"] == "1"
    check("packages", uv or facts["venv"] == "1", "使用 uv 安装依赖" if uv else "使用 venv 和 pip 安装依赖",
          "需要 uv 或 Python 3.12 的 venv 和 ensurepip")
    free, size = int(facts["free"] or 0), int(facts["size"] or 0)
    budget = request.resources.disk_bytes if request.resources else None
    if request.storage_mode == "loopback_ext4":
        check("storage", facts["storage"] == "1", "已检测到 loop 设备和 ext4 工具",
              "检查 /dev/loop-control、losetup、ext4、mkfs.ext4 和 systemd-escape")
        check("disk", free >= (budget or 1), "剩余空间足以创建磁盘镜像", "镜像所在分区剩余空间小于申请的磁盘配额")
    else:
        check("storage", facts["storage"] == "1", "已有独立挂载点可写", "请选择可写的独立挂载点，不能使用根分区")
        check("disk", free > 0 and (not budget or size <= budget), f"挂载点容量 {size / 1024**3:.2f} GiB",
              "挂载点无可用空间或总容量超过申请的磁盘配额")
    if request.connection_mode == "direct_https":
        ready = facts.get("https") == "1"
        success = "目标机已通过 HTTPS 访问 Hub 并校验证书"
    else:
        ready = channel_available(f"https://127.0.0.1:{request.reverse_tunnel_local_port}", ca_pem)
        success = "Hub 本机 HTTPS 端口和证书可用，安装时建立隧道"
    check("hub_https", ready, success, "请核对 Hub 通道地址、端口和证书" if ca_pem else "请提供当前 Hub 实例的 CA 证书")
    return tuple(checks)
