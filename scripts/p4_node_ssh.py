"""跨机演练的私有目录、临时 systemd 服务和到本轮 Hub 的 SSH 隧道。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
import json
import os
from pathlib import Path
from shlex import quote
import shutil
import subprocess
import sysconfig
import tarfile
from urllib.parse import urlsplit


def ssh_args():
    return ["ssh.exe" if os.environ.get("P4_SFTP_CLIENT") == "windows" else "ssh",
            "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oIdentitiesOnly=yes",
            "-oHostKeyAlgorithms=ssh-ed25519", "-i", os.environ["P4_SFTP_IDENTITY_FILE"]]


def ssh(command, *, data=None):
    result = subprocess.run([*ssh_args(), "--", os.environ["P4_SFTP_TARGET"], command],
                            input=data, stdout=subprocess.PIPE, check=True, timeout=120)
    return result.stdout.decode("utf-8").strip()


@contextmanager
def tunnel(url):
    port = urlsplit(url).port
    args = [*ssh_args(), "-oExitOnForwardFailure=yes", "-R", f"127.0.0.1:58089:127.0.0.1:{port}",
            "--", os.environ["P4_SFTP_TARGET"], "echo ready; cat >/dev/null"]
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        assert process.stdout.readline().strip() == b"ready"
        try:
            yield
        finally:
            process.stdin.close()
            assert process.wait(timeout=15) == 0


def bundle(directory, target, binding, ca):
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
        output.add(sysconfig.get_path("purelib"), arcname="deps",
                   filter=lambda item: None if item.name.endswith("__pycache__") else item)
    return archive


class Node:
    def __init__(self, target):
        self.unit = "ch-p414-" + target.installation_id
        self.root = "/var/tmp/" + self.unit
        python = ssh("uv python find --no-python-downloads 3.12")
        self.command = f"{quote(python)} -X utf8 -B -u -m scripts.p4_node"

    def run(self, action):
        result = ssh(f"cd {self.root} && PYTHONPATH=deps {self.command} {action}")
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
        ssh(f"tar -xf - -C {self.root} && systemctl restart {self.unit}", data=package.getvalue())
        return self.startup()

    @contextmanager
    def service(self, archive):
        root = self.root
        print("SSH 两端 UTC", datetime.now(UTC).isoformat(), ssh("date -u --iso-8601=ns"),
              datetime.now(UTC).isoformat(), self.unit, flush=True)
        ssh(f"mkdir -m 700 {root}")
        try:
            ssh(f"tar -xzf - -C {root} && chmod 600 {root}/credential", data=archive.read_bytes())
            ssh(f"systemd-run --unit={self.unit} --collect --working-directory={root} "
                f"-p UMask=0077 --setenv=PYTHONPATH={root}/deps {self.command} serve")
            yield
        finally:
            ssh(f"if systemctl is-active -q {self.unit}; then systemctl stop {self.unit}; fi")
            if ssh(f"test ! -e {root}/state/ledger.sqlite3 || echo present"):
                assert self.run("clean")["status"] == "cleaned"
            ssh(f"rm -r -- {root}")
