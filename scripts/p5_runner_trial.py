"""在 WSL 用 root 运行。先在独立节点核对并交还工作区，再在本机按原提交重建。"""

import argparse
import os
import subprocess
import sys
import tarfile
from io import BytesIO
from shlex import quote
from uuid import uuid4

from scripts.p4_node_ssh import ssh
from scripts.p4_node_tools import tools_directory


def run(source_image, destination_image):
    tools = tools_directory()
    # 只发送项目源码。SSH 使用 Windows 已登记的主机身份，第三方依赖沿用节点上的 P4 工具目录。
    paths = subprocess.check_output([
        "git", "-c", f"safe.directory={os.getcwd()}", "ls-files", "-z", "--", "database/*.py",
        "modules/*.py", "services/dev-runner/*.py", "packages/contracts/*.py",
        "packages/contracts/p0/official-model-prices-*.json", "pyproject.toml",
    ], encoding="utf-8").rstrip("\0").split("\0")
    paths.extend(("scripts/p1/check_workspace_git.py", "scripts/p4_runner_live.py",
                  "scripts/p5_runner.py", "scripts/p5_runner_workspace.py"))
    package = BytesIO()
    with tarfile.open(fileobj=package, mode="w:gz", compresslevel=1) as archive:
        for path in paths:
            archive.add(path, recursive=False)
    root = "/root/p5-runner-code-" + uuid4().hex
    output = ssh(f"""set -eu
        umask 077
        mkdir {root}
        trap 'rm -r -- {root}' EXIT
        cd {root}
        tar --no-same-owner -xzf -
        PYTHONPATH={tools}/deps {tools}/runtime/bin/python3.12 -B -X utf8 -u -m scripts.p5_runner \
            source --image {quote(source_image)}
    """, data=package.getvalue())
    log, separator, payload = output.rpartition("\nTRANSFER ")
    if not separator:
        raise RuntimeError("独立节点未完成交接")
    print(log, flush=True)
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-u", "-m", "scripts.p5_runner", "destination",
                    "--image", destination_image], input=payload, encoding="utf-8", check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-image", required=True, help="独立节点已安装的 Python 镜像 ID")
    parser.add_argument("--destination-image", required=True, help="WSL 已安装的 Python 镜像 ID")
    args = parser.parse_args()
    run(args.source_image, args.destination_image)
