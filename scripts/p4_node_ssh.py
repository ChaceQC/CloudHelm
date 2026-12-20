"""跨机演练的私有目录、临时 systemd 服务和到本轮 Hub 的 SSH 隧道。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from ipaddress import IPv4Network
import json
import os
from pathlib import Path
from shlex import quote
import shutil
import subprocess
import sysconfig
import tarfile
from threading import Event
from urllib.parse import urlsplit

from scripts.p4_offsite import RECONNECTS


def ssh_args():
    return ["ssh.exe" if os.environ.get("P4_SFTP_CLIENT") == "windows" else "ssh",
            "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes",
            "-oHostKeyAlgorithms=ssh-ed25519", "-oConnectTimeout=10", "-oServerAliveInterval=5",
            "-oServerAliveCountMax=3", "-i", os.environ["P4_SFTP_IDENTITY_FILE"]]


def ssh(command, *, data=None):
    result = subprocess.run([*ssh_args(), "--", os.environ["P4_SFTP_TARGET"], command],
                            input=data, stdout=subprocess.PIPE, timeout=120)
    if result.returncode:
        # 仅演练脚本输出的类别和调用位置可以显示，配置、命令与通道正文不进入记录。
        if "scripts.p4_build_node " in command:
            for line in result.stdout.decode("utf-8").splitlines():
                if line.startswith("失败 ") or ".py " in line:
                    print(line, flush=True)
        raise RuntimeError(f"SSH 命令退出 {result.returncode}")
    return result.stdout.decode("utf-8").strip()


@contextmanager
def tunnel(url, remote_port=58089):
    port = urlsplit(url).port
    args = [*ssh_args(), "-oExitOnForwardFailure=yes", "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{port}",
            "--", os.environ["P4_SFTP_TARGET"], "echo ready; cat >/dev/null"]
    ready, stop = Event(), Event()

    def forward():
        for attempt in range(RECONNECTS + 1):
            if attempt:
                print("SSH 隧道中断，重新连接", attempt, "/", RECONNECTS, datetime.now(UTC), flush=True)
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
                if process.stdout.readline().strip() == b"ready":
                    ready.set()
                    while process.poll() is None:
                        if stop.wait(.2):
                            process.stdin.close()
                            process.wait(timeout=15)
                            return
                if stop.is_set():
                    return
        raise ConnectionError("SSH 隧道重连三次仍不可用，停止演练。")

    with ThreadPoolExecutor(max_workers=1) as pool:
        link = pool.submit(forward)
        link.add_done_callback(lambda _: ready.set())
        try:
            ready.wait()
            if link.done():
                link.result()
            yield link
        finally:
            stop.set()
            link.result()


def bundle(directory, target, binding, ca, *, dependencies=True):
    """传送本次临时凭据、公开 CA、Python 源码及对应的 Linux 依赖。"""
    for name, value in (("target", target), ("binding", binding)):
        (directory / f"{name}.json").write_text(value.model_dump_json(), encoding="utf-8")
    shutil.copyfile(ca, directory / "ca.crt")
    archive = directory / "node.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=1) as output:
        for name in ("credential", "ca.crt", "target.json", "binding.json"):
            output.add(directory / name, arcname=name)
        for path in ("database", "modules", "packages/contracts", "services/remote-agent", "services/dev-runner", "scripts"):
            for entry in Path(path).rglob("*.py"):
                output.add(entry)
        output.add("pyproject.toml")
        if dependencies:
            output.add(sysconfig.get_path("purelib"), arcname="deps",
                       filter=lambda item: None if item.name.endswith("__pycache__") else item)
    return archive


class Node:
    def __init__(self, target, *, dependencies=None):
        self.unit = "ch-p414-" + target.installation_id
        self.root = "/var/tmp/" + self.unit
        self.dependencies = dependencies or self.root + "/deps"
        self.port = int(os.environ.get("P4_NODE_PORT", "58089"))
        python = ssh("uv python find --no-python-downloads 3.12")
        self.command = f"{quote(python)} -X utf8 -B -u -m scripts.p4_node"

    def run(self, action):
        result = ssh(f"cd {self.root} && PYTHONPATH={self.dependencies} {self.command} {action}")
        print(action, result, flush=True)
        return json.loads(result)

    def startup(self):
        row = self.run("startup")
        return {key: row[key] for key in ("target_id", "installation_id", "executor_instance", "generation")}

    def restart(self, updated):
        assert self.run("idle")["status"] == "idle"
        data = updated.model_dump_json().encode("utf-8")
        package = BytesIO()
        with tarfile.open(fileobj=package, mode="w") as archive:
            member = tarfile.TarInfo("target.json")
            member.size, member.mode = len(data), 0o600
            archive.addfile(member, BytesIO(data))
        ssh(f"tar --no-same-owner -xf - -C {self.root} && systemctl restart {self.unit}", data=package.getvalue())
        return self.startup()

    @contextmanager
    def service(self, archive, *, artifacts=None):
        root = self.root
        print("SSH 两端 UTC", datetime.now(UTC).isoformat(), ssh("date -u --iso-8601=ns"),
              datetime.now(UTC).isoformat(), self.unit, flush=True)
        ssh(f"mkdir -m 700 {root}")
        try:
            ssh(f"tar --no-same-owner -xzf - -C {root} && chmod 600 {root}/credential", data=archive.read_bytes())
            mount = (f"-p BindReadOnlyPaths={quote(artifacts)} --setenv=CLOUDHELM_NODE_ARTIFACT_ROOT={quote(artifacts)} "
                     if artifacts else "")
            network = f"--setenv=P4_NODE_PORT={self.port} "
            if subnet := os.environ.get("P4_NODE_SUBNET"):
                network += f"--setenv=P4_NODE_SUBNET={IPv4Network(subnet)} "
            ssh(f"systemd-run --unit={self.unit} --collect --working-directory={root} {mount}"
                f"{network}-p UMask=0077 --setenv=PYTHONPATH={self.dependencies} {self.command} serve")
            yield
        finally:
            ssh(f"if systemctl is-active -q {self.unit}; then systemctl stop {self.unit}; fi")
            if ssh(f"test ! -e {root}/state/ledger.sqlite3 || echo present"):
                assert self.run("clean")["status"] == "cleaned"
            ssh(f"rm -r -- {root}")
