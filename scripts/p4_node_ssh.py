"""跨机演练的私有目录、临时 systemd 服务和到本轮 Hub 的 SSH 隧道。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from ipaddress import IPv4Network
import json
import os
from shlex import quote
import shutil
import subprocess
import tarfile
from threading import Event
from urllib.parse import urlsplit

from scripts.p4_offsite import RECONNECTS


def ssh_args():
    return ["ssh.exe" if os.environ.get("P4_SFTP_CLIENT") == "windows" else "ssh",
            "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes",
            "-oHostKeyAlgorithms=ssh-ed25519", "-oConnectTimeout=10", "-oServerAliveInterval=5",
            "-oServerAliveCountMax=3", "-i", os.environ["P4_SFTP_IDENTITY_FILE"]]


def ssh(command, *, data=None, timeout=120):
    options = {"stdout": subprocess.PIPE, "timeout": timeout}
    if data is None:
        options["stdin"] = subprocess.DEVNULL
    else:
        options["input"] = data
    result = subprocess.run([*ssh_args(), "--", os.environ["P4_SFTP_TARGET"], command], **options)
    if result.returncode:
        # 仅演练脚本输出的类别和调用位置可以显示，配置、命令与通道正文不进入记录。
        if "scripts.p4_build_node " in command:
            for line in result.stdout.decode("utf-8").splitlines():
                if line.startswith(("失败 ", "节点下载", "构建失败分类 ", "节点资源异常 ")) or ".py " in line:
                    print(line, flush=True)
        if "scripts.p4_node " in command and result.stdout.startswith(b'{"at":'):
            failure = json.loads(result.stdout)
            if failure.get("status") == "failed":
                print("节点执行失败", failure["code"], flush=True)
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


def bundle(directory, target, binding, ca):
    """仅打包本轮接入文件和仓库源码，第三方依赖由节点准备。"""
    for name, value in (("target", target), ("binding", binding)):
        (directory / f"{name}.json").write_text(value.model_dump_json(), encoding="utf-8")
    shutil.copyfile(ca, directory / "ca.crt")
    archive = directory / "node.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=1) as output:
        for name in ("credential", "ca.crt", "target.json", "binding.json"):
            output.add(directory / name, arcname=name)
        files = subprocess.check_output(["git", "ls-files", "-z", "--",
            "database/*.py", "modules/*.py", "packages/contracts/*.py", "services/remote-agent/*.py",
            "services/dev-runner/*.py", "scripts/*.py", "packages/contracts/p0/official-model-prices-*.json",
            "pyproject.toml"], encoding="utf-8")
        for name in files.rstrip("\0").split("\0"):
            output.add(name, recursive=False)
    return archive


class Node:
    def __init__(self, target, *, tools):
        self.unit = "ch-p414-" + target.installation_id
        self.slice = "p4" + target.installation_id + ".slice"
        self.root = "/var/tmp/" + self.unit
        self.tools = tools
        self.dependencies = tools + "/deps"
        self.port = int(os.environ.get("P4_NODE_PORT", "58089"))
        self.command = f"{tools}/runtime/bin/python3.12 -X utf8 -B -u -m scripts.p4_node"

    def run(self, action, *, data=None):
        result = ssh(f"cd {self.root} && PYTHONPATH={self.dependencies} {self.command} {action}", data=data)
        print(action, result, flush=True)
        return json.loads(result)

    def startup(self):
        row = self.run("startup")
        return {key: row[key] for key in (
            "target_id", "installation_id", "physical_host_id", "executor_instance", "generation")}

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
    def service(self, archive, *, artifacts=None, archive_store_id=None, restore=None):
        root = self.root
        print("SSH 两端 UTC", datetime.now(UTC).isoformat(), ssh("date -u --iso-8601=ns"),
              datetime.now(UTC).isoformat(), self.unit, flush=True)
        ssh(f"mkdir -m 700 {root}")
        try:
            ssh(f"tar --no-same-owner -xzf - -C {root} && chmod 600 {root}/credential", data=archive.read_bytes())
            if restore:
                artifacts = restore(self)
            mount = ""
            if artifacts:
                mount = (f"-p BindReadOnlyPaths={quote(artifacts)} --setenv=CLOUDHELM_NODE_ARTIFACT_ROOT={quote(artifacts)} "
                         f"--setenv=CLOUDHELM_ARCHIVE_STORE_ID={quote(archive_store_id)} ")
            network = f"--setenv=P4_NODE_PORT={self.port} "
            if os.environ.get("SITE_DESKTOP") == "1":
                network += "--setenv=SITE_DESKTOP=1 "
            if os.environ.get("DELIVERY_SCENARIO") in ("pair", "shared", "renamed", "notes"):
                network += "--setenv=DELIVERY_SCENARIO=" + os.environ["DELIVERY_SCENARIO"] + " "
            if subnet := os.environ.get("P4_NODE_SUBNET"):
                network += f"--setenv=P4_NODE_SUBNET={IPv4Network(subnet)} "
            ssh(f"systemd-run --unit={self.unit} --collect --working-directory={root} {mount}"
                f"{network}-p UMask=0077 --setenv=PYTHONPATH={self.dependencies} {self.command} serve")
            yield
        finally:
            ssh(f"if systemctl is-active -q {self.unit}; then systemctl stop {self.unit}; fi")
            if ssh(f"test ! -e {root}/state/ledger.sqlite3 || echo present"):
                assert self.run("clean")["status"] == "cleaned"
                # 演练中断也会走到这里。仅在本次安装的容器已移除且资源组为空时停止它。
                ssh(f"if systemctl is-active -q {self.slice}; then "
                    f"grep -qx 'populated 0' /sys/fs/cgroup/{self.slice}/cgroup.events && systemctl stop {self.slice}; fi")
            ssh(f"rm -r -- {root}")
