"""预热完成后，在目标机安装独立节点资源控制器和 Runner 服务。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from modules.execution.development_storage_pin import allow_cold_remount_recovery
from scripts.stack.node_tools import (
    validate_runner_name,
    validate_safe_linux_path,
    validate_service_id,
)
from scripts.stack.runtime_io import runner

REQUIRED_WORKDIR_FILES = ("host.json", "agent.json", "credential", "ca.crt")
MAX_SOCKET_PATH_BYTES = 107


@dataclass(frozen=True, slots=True)
class ServiceConfig:
    root: Path
    tools_dir: Path
    state_root: Path
    runner_name: str
    runtime_uid: int
    runtime_gid: int
    socket_path: str


def resolve_service_config(
    *,
    cwd: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> ServiceConfig:
    """校验当前运行目录、工具目录、状态目录、实例名和运行账号。"""
    env = os.environ if environ is None else environ
    raw_cwd = str(Path.cwd() if cwd is None else cwd)
    root = Path(validate_safe_linux_path(raw_cwd, label="当前工作目录"))

    raw_tools = env.get("CLOUDHELM_NODE_TOOLS_DIR", "")
    tools_dir = Path(validate_safe_linux_path(raw_tools if raw_tools else str(root.parent), label="Runner 工具目录"))
    if root.parent != tools_dir:
        raise ValueError("当前工作目录必须是 Runner 工具目录下的直接子目录。")

    raw_state = env.get("CLOUDHELM_STATE_ROOT", "")
    if not raw_state:
        raise ValueError("请先设置环境变量 CLOUDHELM_STATE_ROOT。")
    state_root = Path(validate_safe_linux_path(raw_state, label="状态根目录"))

    raw_name = env.get("CLOUDHELM_RUNNER_NAME", "")
    runner_name = validate_runner_name(raw_name if raw_name else root.name, label="Runner 实例名称")

    raw_uid = env.get("CLOUDHELM_RUNTIME_UID", "")
    raw_gid = env.get("CLOUDHELM_RUNTIME_GID", "")
    if not raw_uid:
        raise ValueError("请先设置环境变量 CLOUDHELM_RUNTIME_UID。")
    if not raw_gid:
        raise ValueError("请先设置环境变量 CLOUDHELM_RUNTIME_GID。")
    runtime_uid = validate_service_id(raw_uid, label="CLOUDHELM_RUNTIME_UID")
    runtime_gid = validate_service_id(raw_gid, label="CLOUDHELM_RUNTIME_GID")

    missing = [name for name in REQUIRED_WORKDIR_FILES if not (root / name).is_file()]
    if missing:
        raise ValueError("当前工作目录缺少必需文件：" + "、".join(missing))

    socket_path = f"{root}/host.sock"
    if len(socket_path.encode("utf-8")) > MAX_SOCKET_PATH_BYTES:
        raise ValueError("资源控制套接字路径超过 107 字节，请缩短工具目录或工作目录名称。")

    return ServiceConfig(
        root=root,
        tools_dir=tools_dir,
        state_root=state_root,
        runner_name=runner_name,
        runtime_uid=runtime_uid,
        runtime_gid=runtime_gid,
        socket_path=socket_path,
    )


def render_units(config: ServiceConfig, *, python_executable: str | None = None) -> dict[str, str]:
    """根据节点配置生成 systemd 服务文件与 AppArmor 配置文件名。"""
    profile = f"cloudhelm-buildkit-{config.runner_name}"
    host_unit_name = f"cloudhelm-{config.runner_name}-host.service"
    runner_unit_name = f"cloudhelm-{config.runner_name}-runner.service"
    python = f"{python_executable or sys.executable} -X utf8 -B -u -m"
    common = f"""[Service]
Type=exec
WorkingDirectory={config.root}
UMask=0077
Environment=PYTHONPATH={config.tools_dir}/deps
Environment=CLOUDHELM_NODE_TOOLS_DIR={config.tools_dir}
Environment=CLOUDHELM_STATE_ROOT={config.state_root}
Environment=CLOUDHELM_ENGINE_BIN_DIR={config.tools_dir}/bin
Environment=CLOUDHELM_RUNNER_NAME={config.runner_name}
Environment=CLOUDHELM_RUNTIME_UID={config.runtime_uid} CLOUDHELM_RUNTIME_GID={config.runtime_gid}
Environment=CLOUDHELM_RESOURCE_CONTROL_SOCKET={config.socket_path}
Restart=on-failure
RestartSec=5
"""
    host_unit = f"""[Unit]
Description=CloudHelm 独立节点资源控制器 ({config.runner_name})
After=docker.service apparmor.service

{common}ExecStartPre=/usr/sbin/apparmor_parser -r /etc/apparmor.d/{profile}
ExecStartPre={python} scripts.stack.node_services prepare-storage
ExecStart={python} services.dev-runner.resource_host serve-independent --registration-file host.json
ExecStartPost={python} scripts.stack.node_services wait-host

[Install]
WantedBy=multi-user.target
"""
    runner_unit = f"""[Unit]
Description=CloudHelm 独立 Runner ({config.runner_name})
Requires={host_unit_name}
After={host_unit_name} network-online.target

{common}Environment=CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={profile}
ExecStart=/usr/bin/setpriv --reuid={config.runtime_uid} --regid={config.runtime_gid} --clear-groups {python} services.dev-runner.runner_agent --config {config.state_root}/agent.json

[Install]
WantedBy={host_unit_name}
"""
    return {
        "apparmor_profile": profile,
        "host_unit_name": host_unit_name,
        "runner_unit_name": runner_unit_name,
        "host_unit": host_unit,
        "runner_unit": runner_unit,
    }


def prepare_storage() -> None:
    host = runner("resource_host")
    config = host.read_registration_file("host.json", host.HostConfiguration)
    reference = config.registrations[0].runner.storage
    maintenance = runner("development_storage_maintenance")
    # 重启服务时工作盘可能仍在使用。只有主机重启后挂载丢失，才需要重新挂载原盘。
    mounted = (maintenance.storage.storage_root() / reference.storage_id / "data").is_mount()
    registration = runner("resource_storage").observe_backing(reference, mounted=mounted)
    if not mounted:
        with allow_cold_remount_recovery(reference.storage_id):
            maintenance.change_fixture(reference.storage_id, "remount", expected=registration)


def wait_host() -> None:
    # 控制器先核对本地账本再监听。上次异常退出可能留下同名套接字。
    path = os.environ["CLOUDHELM_RESOURCE_CONTROL_SOCKET"]
    for _ in range(300):
        with socket.socket(socket.AF_UNIX) as probe:
            if probe.connect_ex(path) == 0:
                return
        time.sleep(0.1)
    raise SystemExit("独立节点资源控制器未开始监听。")


def install() -> None:
    config = resolve_service_config()
    rendered = render_units(config)
    subprocess.run(
        [
            "install",
            "-o", str(config.runtime_uid),
            "-g", str(config.runtime_gid),
            "-m", "0600",
            "-t", str(config.state_root),
            "credential", "agent.json",
        ],
        check=True,
    )
    (config.root / "ca.crt").chmod(0o644)
    profile = rendered["apparmor_profile"]
    rules = (config.root / "infra/runtime/buildkit.apparmor").read_text(encoding="utf-8")
    with (Path("/etc/apparmor.d") / profile).open("x", encoding="utf-8") as file:
        file.write(rules.replace("cloudhelm-buildkit", profile))

    units = Path("/etc/systemd/system")
    with (units / rendered["host_unit_name"]).open("x", encoding="utf-8") as file:
        file.write(rendered["host_unit"])
    with (units / rendered["runner_unit_name"]).open("x", encoding="utf-8") as file:
        file.write(rendered["runner_unit"])
    subprocess.run(
        ["systemctl", "enable", "--now", rendered["host_unit_name"], rendered["runner_unit_name"]],
        check=True,
    )


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("请以 root 运行独立节点服务安装和启动检查。")
    if sys.argv[1:] == ["prepare-storage"]:
        prepare_storage()
    elif sys.argv[1:] == ["wait-host"]:
        wait_host()
    elif len(sys.argv) == 1:
        install()
    else:
        raise SystemExit("不支持的独立节点服务操作。")
