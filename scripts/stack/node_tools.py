"""从 WSL 核对目标节点工具。公开依赖只在目标机安装和缓存。"""

import argparse
import os
from pathlib import Path
import re
from shlex import quote
import shutil
import subprocess
import tomllib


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
        raise RuntimeError(f"SSH 命令退出 {result.returncode}")
    return result.stdout.decode("utf-8").strip()


def tools_directory():
    root = os.environ.get("P4_NODE_TOOLS", "")
    if not re.fullmatch(r"/var/lib/chp4-[0-9a-f]{12}", root):
        raise ValueError("请将 P4_NODE_TOOLS 设为目标机的 /var/lib/chp4- 加 12 位小写十六进制编号。")
    return root


def prepare_python(root):
    """在节点上用 uv 安装私有 Python。只发送仓库锁定的版本和哈希。"""
    requirements = subprocess.check_output(["uv", "export", "--locked", "--offline", "--no-dev",
        "--no-emit-project", "--no-header", "--no-annotate", "--format", "requirements.txt"])
    ssh(f"""set -e
        cd {root}
        if ! test -d runtime; then
            uv python find --no-python-downloads --managed-python 3.12 >/dev/null 2>&1 || uv python install 3.12
            python=$(uv python find --managed-python 3.12)
            cp -a "$(dirname "$(dirname "$(realpath "$python")")")" runtime
        fi
        uv pip install --no-build --require-hashes --python runtime/bin/python3.12 --target deps -r -
        uv pip install --no-build --python runtime/bin/python3.12 --target runtime/lib/python3.12/site-packages playwright==1.59.0
    """, data=requirements, timeout=600)


def check_tools(root):
    required = ["microsoft-edge", "setfacl", "apparmor_parser", "runtime/bin/python3.12"]
    required.extend("bin/" + name for name in (
        "docker", "dockerd", "docker-proxy", "containerd", "containerd-shim-runc-v2", "ctr", "runc"))
    if os.environ.get("P4_NODE_RECOVERY") == "1":
        for name in ("age", "age-keygen"):
            if not shutil.which(name):
                raise SystemExit(f"WSL 缺少 {name}，请先安装 age。")
            required.append(name)
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    packages = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    versions = {spec.partition("==")[0].partition("[")[0]: spec.partition("==")[2] for spec in packages}
    probe = f"""from importlib.metadata import distributions
installed = {{p.name.lower(): p.version for p in distributions(path=['deps'])}}
for name, expected in {versions!r}.items():
    if installed.get(name) != expected:
        print(name + '==' + expected)
"""
    missing = ssh(f"""cd {root} || exit 1
        export PATH={root}:$PATH
        for file in {' '.join(required)}; do
            command -v "$file" >/dev/null || echo "$file"
        done
        test "$(df --output=avail -B1 . | tail -1)" -gt {18 * 1024**3} || echo "可用空间需超过18GiB"
        if test -x runtime/bin/python3.12; then
            runtime/bin/python3.12 -I -B -c {quote(probe)} || exit 1
            runtime/bin/python3.12 -I -B -c 'import playwright.sync_api' 2>/dev/null || echo playwright
        fi
    """)
    if missing:
        print("请检查目标机上的以下项目：" + "、".join(missing.splitlines()), flush=True)
        raise SystemExit(1)
    print(ssh(f"""set -e
        cd {root}
        bin/dockerd --version
        bin/containerd --version
        runtime/bin/python3.12 -V
        for path in bases.tar seeds/engineering-seeds/npm seeds/python-dependency-seeds \
                    seeds/engineering-seeds/frontend-images seeds/engineering-seeds/python-base-index; do
            if test -e "$path"; then echo "已有缓存 $path"; else echo "预热时由节点获取 $path"; fi
        done"""), flush=True)
    print("节点工具检查通过", root, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-python", action="store_true", help="用节点的 uv 安装仓库依赖和 Playwright。")
    args = parser.parse_args()
    root = tools_directory()
    if args.prepare_python:
        prepare_python(root)
    check_tools(root)
