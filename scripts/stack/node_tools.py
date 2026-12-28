"""从控制端核对并准备独立目标节点上的 Runner 工具。公开依赖只在目标机安装和缓存。"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import re
from shlex import quote
import shutil
import subprocess
import tomllib
from urllib.parse import urlsplit

DEFAULT_SSH_PORT = 22
DEFAULT_MIN_FREE_GIB = 18
MIN_SERVICE_ID = 1000
MAX_SERVICE_ID = 65534
MAX_PATH_BYTES = 512
SAFE_HOST_KEY_ALGORITHMS = (
    "ssh-ed25519,ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,"
    "ecdsa-sha2-nistp521,rsa-sha2-512,rsa-sha2-256"
)
CGROUP_V2_REQUIRED_ERROR = (
    "目标机未启用纯 cgroup v2（独立 Runner 需要纯 cgroup v2，请确认 /sys/fs/cgroup "
    "挂载类型为 cgroup2 并移除 systemd.unified_cgroup_hierarchy=0 等 cgroup v1/hybrid 配置）"
)

_SAFE_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
_RUNNER_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_SSH_TARGET_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9._:\[\]-]+$")
_ENGINE_BINS = (
    "docker",
    "dockerd",
    "docker-proxy",
    "containerd",
    "containerd-shim-runc-v2",
    "ctr",
    "runc",
)


@dataclass(frozen=True, slots=True)
class NodeToolsConfig:
    target: str
    identity_file: str
    port: int
    tools_dir: str
    ssh_client: str
    min_free_gib: int
    check_recovery: bool
    with_browser: bool
    prepare_python: bool
    known_hosts_file: str | None
    strict_host_key: str


def _has_unsafe_control_or_space(raw: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw)


def validate_safe_linux_path(raw: str, *, label: str = "路径") -> str:
    """校验非根绝对 Linux 路径，拦截相对穿越、/mnt/、空白、控制字符及注入符号。"""
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"{label}不能为空。")
    if _has_unsafe_control_or_space(raw):
        raise ValueError(f"{label}不能包含空白或控制字符。")
    if not raw.startswith("/"):
        raise ValueError(f"{label}必须是以 / 开头的绝对 Linux 路径。")
    if "//" in raw:
        raise ValueError(f"{label}不能包含连续斜杠。")
    normalized = raw[:-1] if len(raw) > 1 and raw.endswith("/") else raw
    if normalized == "/":
        raise ValueError(f"{label}不能使用根目录 /。")
    if not _SAFE_PATH_RE.fullmatch(normalized):
        raise ValueError(f"{label}只能包含字母、数字、点、下划线、连字符和斜杠。")
    if any(part in {"", ".", ".."} for part in normalized.split("/")[1:]):
        raise ValueError(f"{label}不能包含 . 或 .. 路径段。")
    if normalized == "/mnt" or normalized.startswith("/mnt/"):
        raise ValueError(f"{label}必须位于 Linux 原生文件系统，不能在 /mnt/ 下。")
    if len(normalized.encode("utf-8")) > MAX_PATH_BYTES:
        raise ValueError(f"{label}过长。")
    return normalized


def validate_runner_name(raw: str, *, label: str = "Runner 名称") -> str:
    if not isinstance(raw, str) or not _RUNNER_NAME_RE.fullmatch(raw):
        raise ValueError(f"{label}须以小写字母开头，仅含小写字母、数字和连字符，长度 2 到 32 位。")
    return raw


def parse_int_range(raw: str | int, *, label: str, low: int, high: int | None = None) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{label}必须是整数。")
    if isinstance(raw, str):
        text = raw.strip()
        if not text.isascii() or not text.isdigit():
            raise ValueError(f"{label}必须是正整数。")
        value = int(text)
    elif isinstance(raw, int):
        value = raw
    else:
        raise ValueError(f"{label}必须是整数。")
    if value < low or (high is not None and value > high):
        bound = f"{low} 到 {high}" if high is not None else f"不小于 {low}"
        raise ValueError(f"{label}必须在 {bound} 范围内。")
    return value


def validate_service_id(raw: int | str, *, label: str = "运行账号 ID") -> int:
    return parse_int_range(raw, label=label, low=MIN_SERVICE_ID, high=MAX_SERVICE_ID)


def validate_https_url(raw: str, *, label: str = "Hub 地址") -> str:
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"{label}不能为空。")
    if _has_unsafe_control_or_space(raw):
        raise ValueError(f"{label}不能包含空白或控制字符。")
    if not raw.startswith("https://"):
        raise ValueError(f"{label}必须以 https:// 开头。")
    parts = urlsplit(raw)
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{label}中的端口号不合法。") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(f"{label}中的端口号必须在 1 到 65535 之间。")
    if not parts.hostname:
        raise ValueError(f"{label}缺少主机名。")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}:
        raise ValueError(f"{label}只能包含协议、主机和端口，不能带凭据、路径或参数。")
    return raw.rstrip("/")


def validate_ssh_target(raw: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise ValueError("请通过 --target 或 CLOUDHELM_NODE_SSH_TARGET 指定目标节点地址（如 root@10.8.0.4）。")
    if _has_unsafe_control_or_space(raw) or raw.startswith("-") or not _SSH_TARGET_RE.fullmatch(raw):
        raise ValueError("SSH 目标地址格式不合法，应类似 root@10.8.0.4。")
    return raw


def _validate_local_file_path(raw: str, *, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"请指定{label}。")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError(f"{label}不能包含控制字符。")
    return raw


def _resolve_ssh_client(raw: str | None) -> str:
    choice = (raw or "auto").strip().lower()
    if choice in {"auto", "ssh"}:
        return "ssh"
    if choice == "windows":
        return "ssh.exe"
    raise ValueError("SSH 客户端只支持 auto、ssh 或 windows。")


def _resolve_strict_host_key(raw: str | None) -> str:
    choice = (raw or "yes").strip().lower()
    if choice not in {"yes", "accept-new"}:
        raise ValueError("--strict-host-key 只支持 yes 或 accept-new。")
    return choice


def _resolve_bool_env(raw: str | None, *, label: str) -> bool:
    if raw is None or not raw.strip():
        return False
    value = raw.strip()
    if value == "1":
        return True
    if value == "0":
        return False
    raise ValueError(f"{label} 只支持 0 或 1。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=None, help="目标节点 SSH 地址（优先于 CLOUDHELM_NODE_SSH_TARGET）")
    parser.add_argument("--identity-file", default=None, help="SSH 私钥路径（优先于 CLOUDHELM_NODE_SSH_IDENTITY_FILE）")
    parser.add_argument("--port", default=None, help="SSH 端口，默认 22（优先于 CLOUDHELM_NODE_SSH_PORT）")
    parser.add_argument("--tools-dir", default=None, help="目标机工具目录（优先于 CLOUDHELM_NODE_TOOLS_DIR）")
    parser.add_argument("--ssh-client", default=None, help="SSH 客户端类型：auto/ssh 或 windows")
    parser.add_argument("--min-free-gib", default=None, help="目标机最小剩余磁盘空间（GiB），默认 18")
    parser.add_argument("--check-recovery", action="store_true", help="同时检查本机和目标机上的 age 与 age-keygen")
    parser.add_argument("--with-browser", action="store_true", help="检查 microsoft-edge 并安装 Playwright（无头节点无需开启）")
    parser.add_argument("--prepare-python", action="store_true", help="导出仓库锁定依赖并用目标机 uv 安装到 runtime/ 与 deps/")
    parser.add_argument("--known-hosts-file", default=None, help="指定 SSH known_hosts 文件路径")
    parser.add_argument("--strict-host-key", default=None, help="主机密钥校验模式：yes（默认）或 accept-new")
    return parser


def parse_config(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> NodeToolsConfig:
    args = build_parser().parse_args(argv)
    env = os.environ if environ is None else environ
    target = validate_ssh_target(args.target if args.target is not None else env.get("CLOUDHELM_NODE_SSH_TARGET", ""))
    raw_identity = args.identity_file if args.identity_file is not None else env.get("CLOUDHELM_NODE_SSH_IDENTITY_FILE", "")
    identity_file = _validate_local_file_path(raw_identity, label="SSH 私钥路径（--identity-file 或 CLOUDHELM_NODE_SSH_IDENTITY_FILE）")
    raw_port = args.port if args.port is not None else (env.get("CLOUDHELM_NODE_SSH_PORT") or str(DEFAULT_SSH_PORT))
    port = parse_int_range(raw_port, label="SSH 端口", low=1, high=65535)
    raw_tools = args.tools_dir if args.tools_dir is not None else env.get("CLOUDHELM_NODE_TOOLS_DIR", "")
    tools_dir = validate_safe_linux_path(raw_tools, label="工具目录（--tools-dir 或 CLOUDHELM_NODE_TOOLS_DIR）")
    ssh_client = _resolve_ssh_client(args.ssh_client if args.ssh_client is not None else env.get("CLOUDHELM_NODE_SSH_CLIENT"))
    raw_min_free = (
        args.min_free_gib if args.min_free_gib is not None
        else (env.get("CLOUDHELM_NODE_MIN_FREE_GIB") or str(DEFAULT_MIN_FREE_GIB))
    )
    min_free_gib = parse_int_range(raw_min_free, label="最小可用磁盘空间（GiB）", low=1)
    check_recovery = args.check_recovery or _resolve_bool_env(
        env.get("CLOUDHELM_NODE_CHECK_RECOVERY"), label="CLOUDHELM_NODE_CHECK_RECOVERY"
    )
    raw_known = args.known_hosts_file if args.known_hosts_file is not None else env.get("CLOUDHELM_NODE_KNOWN_HOSTS_FILE")
    known_hosts_file = (
        _validate_local_file_path(raw_known, label="known_hosts 文件路径")
        if raw_known is not None and raw_known != ""
        else None
    )
    strict_host_key = _resolve_strict_host_key(
        args.strict_host_key if args.strict_host_key is not None else env.get("CLOUDHELM_NODE_STRICT_HOST_KEY")
    )
    return NodeToolsConfig(
        target=target,
        identity_file=identity_file,
        port=port,
        tools_dir=tools_dir,
        ssh_client=ssh_client,
        min_free_gib=min_free_gib,
        check_recovery=check_recovery,
        with_browser=bool(args.with_browser),
        prepare_python=bool(args.prepare_python),
        known_hosts_file=known_hosts_file,
        strict_host_key=strict_host_key,
    )


def ssh_args(config: NodeToolsConfig) -> list[str]:
    args = [
        config.ssh_client,
        "-p", str(config.port),
        "-oBatchMode=yes",
        f"-oStrictHostKeyChecking={config.strict_host_key}",
        "-oIdentitiesOnly=yes",
        f"-oHostKeyAlgorithms={SAFE_HOST_KEY_ALGORITHMS}",
        "-oConnectTimeout=10",
        "-oServerAliveInterval=5",
        "-oServerAliveCountMax=3",
    ]
    if config.known_hosts_file:
        args.append(f"-oUserKnownHostsFile={config.known_hosts_file}")
    args.extend(["-i", config.identity_file])
    return args


def ssh(config: NodeToolsConfig, command: str, *, data: bytes | None = None, timeout: int = 120) -> str:
    options: dict[str, object] = {"stdout": subprocess.PIPE, "timeout": timeout}
    if data is None:
        options["stdin"] = subprocess.DEVNULL
    else:
        options["input"] = data
    result = subprocess.run([*ssh_args(config), "--", config.target, command], **options)
    if result.returncode:
        raise RuntimeError(f"SSH 命令执行失败，退出码 {result.returncode}。")
    return result.stdout.decode("utf-8").strip()


def required_tools(config: NodeToolsConfig) -> list[str]:
    items = ["setfacl", "apparmor_parser", "runtime/bin/python3.12"]
    items.extend("bin/" + name for name in _ENGINE_BINS)
    if config.with_browser:
        items.insert(0, "microsoft-edge")
    if config.check_recovery:
        items.extend(("age", "age-keygen"))
    return items


def build_prepare_python_script(config: NodeToolsConfig) -> str:
    quoted_root = quote(config.tools_dir)
    lines = [
        "set -e",
        'export PATH="/usr/sbin:/sbin:$PATH"',
        f"cd {quoted_root}",
        "if ! test -d runtime; then",
        "    uv python find --no-python-downloads --managed-python 3.12 >/dev/null 2>&1 || uv python install 3.12",
        '    python=$(uv python find --managed-python 3.12)',
        '    cp -a "$(dirname "$(dirname "$(realpath "$python")")")" runtime',
        "fi",
        "uv pip install --no-build --require-hashes --python runtime/bin/python3.12 --target deps -r -",
    ]
    if config.with_browser:
        lines.append(
            "uv pip install --no-build --python runtime/bin/python3.12 "
            "--target runtime/lib/python3.12/site-packages playwright==1.59.0"
        )
    return "\n".join(lines) + "\n"


def prepare_python(config: NodeToolsConfig) -> None:
    """导出仓库锁定依赖，并在目标机用 uv 安装到私有 Python 环境。"""
    requirements = subprocess.check_output([
        "uv", "export", "--locked", "--offline", "--no-dev",
        "--no-emit-project", "--no-header", "--no-annotate", "--format", "requirements.txt",
    ])
    ssh(config, build_prepare_python_script(config), data=requirements, timeout=600)


def _project_dependency_versions() -> dict[str, str]:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    packages = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    return {spec.partition("==")[0].partition("[")[0]: spec.partition("==")[2] for spec in packages}


def build_cgroup_v2_check_snippet(
    *,
    controllers_path: str = "/sys/fs/cgroup/cgroup.controllers",
    mounts_path: str = "/proc/mounts",
) -> str:
    """生成目标机纯 cgroup v2 核验脚本片段，拒绝 cgroup v1 与 hybrid 模式。"""
    awk_program = (
        '$2 == "/sys/fs/cgroup" && $3 == "cgroup2" { v2 = 1 } '
        '($2 == "/sys/fs/cgroup" || index($2, "/sys/fs/cgroup/") == 1) && $3 == "cgroup" { v1 = 1 } '
        'END { exit !(v2 && !v1) }'
    )
    return (
        f"if ! (test -f {quote(controllers_path)} "
        f"&& awk {quote(awk_program)} {quote(mounts_path)} 2>/dev/null); then\n"
        f"    echo {quote(CGROUP_V2_REQUIRED_ERROR)}\n"
        "fi"
    )


def build_check_script(config: NodeToolsConfig, versions: dict[str, str]) -> str:
    quoted_root = quote(config.tools_dir)
    required = " ".join(quote(item) for item in required_tools(config))
    min_free_bytes = config.min_free_gib * 1024**3
    free_warning = quote(f"可用空间需超过{config.min_free_gib}GiB")
    probe = (
        "from importlib.metadata import distributions\n"
        "installed = {p.name.lower(): p.version for p in distributions(path=['deps'])}\n"
        f"for name, expected in {versions!r}.items():\n"
        "    if installed.get(name) != expected:\n"
        "        print(name + '==' + expected)\n"
    )
    lines = [
        f"cd {quoted_root} || exit 1",
        'export PATH="/usr/sbin:/sbin:$PATH"',
        f"export PATH={quoted_root}:$PATH",
        build_cgroup_v2_check_snippet(),
        f"for file in {required}; do",
        '    command -v "$file" >/dev/null || echo "$file"',
        "done",
        f'test "$(df --output=avail -B1 . | tail -1)" -gt {min_free_bytes} || echo {free_warning}',
        "if test -x runtime/bin/python3.12; then",
        f"    runtime/bin/python3.12 -I -B -c {quote(probe)} || exit 1",
    ]
    if config.with_browser:
        lines.append("    runtime/bin/python3.12 -I -B -c 'import playwright.sync_api' 2>/dev/null || echo playwright")
    lines.append("fi")
    return "\n".join(lines) + "\n"


def check_tools(config: NodeToolsConfig) -> None:
    if config.check_recovery:
        for name in ("age", "age-keygen"):
            if not shutil.which(name):
                raise SystemExit(f"控制端缺少 {name}，请先安装 age。")
    missing = ssh(config, build_check_script(config, _project_dependency_versions()))
    if missing:
        print("请检查目标机上的以下项目：" + "、".join(missing.splitlines()), flush=True)
        raise SystemExit(1)
    quoted_root = quote(config.tools_dir)
    summary = ssh(
        config,
        f"""set -e
export PATH="/usr/sbin:/sbin:$PATH"
cd {quoted_root}
bin/dockerd --version
bin/containerd --version
runtime/bin/python3.12 -V
for path in bases.tar seeds/engineering-seeds/npm seeds/python-dependency-seeds \
            seeds/engineering-seeds/frontend-images seeds/engineering-seeds/python-base-index; do
    if test -e "$path"; then echo "已有缓存 $path"; else echo "预热时由节点获取 $path"; fi
done
""",
    )
    print(summary, flush=True)
    print("节点工具检查通过", config.tools_dir, flush=True)


def main(argv: list[str] | None = None) -> int:
    config = parse_config(argv)
    if config.prepare_python:
        prepare_python(config)
    check_tools(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
