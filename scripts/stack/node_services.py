"""预热完成后，在目标机安装 L3 资源控制器和独立 Runner。"""

import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from modules.platform_paths import runtime_gid, runtime_uid
from scripts.stack.runtime_io import runner


def prepare_storage():
    host = runner("resource_host")
    config = host.read_registration_file("host.json", host.HostConfiguration)
    reference = config.registrations[0].runner.storage
    maintenance = runner("development_storage_maintenance")
    # 重启服务时工作盘可能仍在使用。只有主机重启后挂载丢失，才需要重新挂载原盘。
    mounted = (maintenance.storage.ROOT / reference.storage_id / "data").is_mount()
    registration = runner("resource_storage").observe_backing(reference, mounted=mounted)
    if not mounted:
        maintenance.change_fixture(reference.storage_id, "remount", expected=registration)


def wait_host():
    # 控制器先核对本地账本再监听。上次异常退出可能留下同名套接字。
    path = os.environ["CLOUDHELM_RESOURCE_CONTROL_SOCKET"]
    for _ in range(300):
        with socket.socket(socket.AF_UNIX) as probe:
            if probe.connect_ex(path) == 0:
                return
        time.sleep(0.1)
    raise SystemExit("L3 资源控制器未开始监听")


def install():
    root = Path.cwd()
    if not re.fullmatch(r"/var/lib/chp4-[0-9a-f]{12}/l3-[0-9a-f]{12}", str(root)):
        raise SystemExit("请在 L3 节点源码目录执行安装")
    state = Path("/var/lib") / root.name
    uid, gid = runtime_uid(), runtime_gid()
    subprocess.run(["install", "-o", str(uid), "-g", str(gid), "-m", "0600", "-t", state,
                    "credential", "agent.json"], check=True)
    Path("ca.crt").chmod(0o644)
    profile = "cloudhelm-p4-buildkit-" + root.name
    rules = Path("infra/p1/p4-buildkit.apparmor").read_text(encoding="utf-8")
    with (Path("/etc/apparmor.d") / profile).open("x", encoding="utf-8") as file:
        file.write(rules.replace("cloudhelm-p4-buildkit", profile))

    host = f"cloudhelm-{root.name}-host.service"
    agent = f"cloudhelm-{root.name}-runner.service"
    python = f"{sys.executable} -X utf8 -B -u -m"
    service = f"""[Service]
Type=exec
WorkingDirectory={root}
UMask=0077
Environment=PYTHONPATH={root.parent}/deps
Environment=CLOUDHELM_STATE_ROOT={state}
Environment=CLOUDHELM_ENGINE_BIN_DIR={root.parent}/bin
Environment=CLOUDHELM_RUNTIME_UID={uid} CLOUDHELM_RUNTIME_GID={gid}
Environment=CLOUDHELM_RESOURCE_CONTROL_SOCKET={root}/host.sock
Restart=on-failure
RestartSec=5
"""
    units = Path("/etc/systemd/system")
    with (units / host).open("x", encoding="utf-8") as file:
        file.write(f"""[Unit]
Description=CloudHelm L3 资源控制器
After=docker.service apparmor.service

{service}ExecStartPre=/usr/sbin/apparmor_parser -r /etc/apparmor.d/{profile}
ExecStartPre={python} scripts.stack.node_services prepare-storage
ExecStart={python} services.dev-runner.resource_host serve-independent --registration-file host.json
ExecStartPost={python} scripts.stack.node_services wait-host

[Install]
WantedBy=multi-user.target
""")
    with (units / agent).open("x", encoding="utf-8") as file:
        file.write(f"""[Unit]
Description=CloudHelm L3 独立 Runner
Requires={host}
After={host} network-online.target

{service}Environment=CLOUDHELM_BUILDKIT_APPARMOR_PROFILE={profile}
ExecStart=/usr/bin/setpriv --reuid={uid} --regid={gid} --clear-groups {python} services.dev-runner.runner_agent --config {state}/agent.json

[Install]
WantedBy={host}
""")
    subprocess.run(["systemctl", "enable", "--now", host, agent], check=True)


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("请以 root 运行 L3 节点服务安装和启动检查")
    if sys.argv[1:] == ["prepare-storage"]:
        prepare_storage()
    elif sys.argv[1:] == ["wait-host"]:
        wait_host()
    elif len(sys.argv) == 1:
        install()
    else:
        raise SystemExit("不支持的 L3 节点服务操作")
