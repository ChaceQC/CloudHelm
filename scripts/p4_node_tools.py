"""为独立节点演练准备离线工具和公开依赖，不携带项目制品或 Hub 数据。"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sysconfig
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.p4_node_ssh import ssh, ssh_args
from scripts.p4_offsite import prefix_digest, RECONNECTS


def upload(root, file):
    size = file.stat().st_size
    with file.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        for attempt in range(RECONNECTS + 1):
            remote = root + "/" + file.name
            current = ssh(f"if test -f {remote}; then stat -c %s {remote}; sha256sum {remote}; fi").split()
            offset = int(current[0]) if current else 0
            if offset > size or offset and prefix_digest(file, offset) != current[1]:
                raise ValueError("公开依赖与原文件不符，请核对工具来源。")
            print("已核对公开依赖", file.name, offset, "/", size, flush=True)
            if offset == size:
                return
            stream.seek(offset)
            command = f"umask 077 && cat >>{remote} && sha256sum {remote}"
            process = subprocess.run([*ssh_args(), "--", os.environ["P4_SFTP_TARGET"], command],
                                     stdin=stream, stdout=subprocess.PIPE)
            if process.returncode == 0 and process.stdout.split()[0].decode() == digest:
                return
            if attempt == RECONNECTS or process.returncode != 255:
                raise RuntimeError("公开依赖传输失败")


def stage(resume):
    root = resume or "/var/lib/chp4-" + uuid4().hex[:12]
    if not re.fullmatch(r"/var/lib/chp4-[0-9a-f]{12}", root):
        raise ValueError("node_tools_directory_invalid")
    if not resume:
        ssh(f"test $(df --output=avail -B1 /var/lib | tail -1) -gt {18 * 1024**3} && mkdir -m 700 {root}")
    print("本轮节点工具目录", root, flush=True)
    with TemporaryDirectory() as temp:
        directory = Path(temp)
        refs = ("docker.io/library/python:3.12.13-slim-bookworm", "docker.io/library/postgres:16.13",
                "docker.io/moby/buildkit@sha256:f9fad9251904053271e79f96b918e67f0750f34cd621f439b0c341b66ca31359")
        subprocess.run(["ctr", "-n", "moby", "images", "export", directory / "bases.tar", *refs], check=True)
        if not resume:
            if os.environ.get("P4_NODE_RECOVERY") == "1":
                upload(root, Path("/usr/bin/age"))
                ssh(f"chmod 755 {root}/age && {root}/age --version")
            with tarfile.open(directory / "tools.tar.gz", "w:gz", compresslevel=1) as archive:
                for name in ("containerd", "containerd-shim-runc-v2", "ctr", "docker", "dockerd", "docker-proxy", "runc"):
                    archive.add(Path("/usr/bin") / name, arcname="bin/" + name)
                archive.add(sysconfig.get_path("purelib"), arcname="deps",
                            filter=lambda item: None if item.name.endswith("__pycache__") else item)
                for name in ("engineering-seeds", "python-dependency-seeds"):
                    archive.add(Path("/home/cloudhelm/.local/state/cloudhelm") / name, arcname="seeds/" + name)
            upload(root, directory / "tools.tar.gz")
        print(ssh(f"cd {root} && if test -f tools.tar.gz; then tar --no-same-owner -xzf tools.tar.gz && rm tools.tar.gz; fi && "
                  'if ! test -d runtime; then cp -a "$(dirname $(dirname $(realpath $(uv python find --no-python-downloads 3.12))))" runtime; fi && '
                  "bin/dockerd --version && bin/containerd --version && microsoft-edge --version"))
        upload(root, directory / "bases.tar")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-bases", help="已传完工具包的节点目录，核对后续传公开基础镜像。")
    stage(parser.parse_args().resume_bases)
