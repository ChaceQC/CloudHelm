"""独立节点运维脚本的参数化、路径安全与硬编码清理契约测试。"""

from __future__ import annotations

import inspect
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import SecretStr

from scripts.stack import node_builder, node_connect, node_services, node_tools

METHOD = "node-scripts-r1"
REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET_SCRIPTS = (
    REPO_ROOT / "scripts/stack/node_tools.py",
    REPO_ROOT / "scripts/stack/node_connect.py",
    REPO_ROOT / "scripts/stack/node_builder.py",
    REPO_ROOT / "scripts/stack/node_services.py",
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def expect_error(call, exc_type=ValueError, label: str = "") -> None:
    try:
        call()
    except exc_type:
        return
    raise AssertionError(f"预期抛出 {exc_type.__name__}，但未触发：{label}")


def test_safe_paths() -> None:
    valid_paths = {
        "/opt/cloudhelm-runner": "/opt/cloudhelm-runner",
        "/var/lib/cloudhelm-tools": "/var/lib/cloudhelm-tools",
        "/var/lib/cloudhelm-runner/runner-0123456789ab": "/var/lib/cloudhelm-runner/runner-0123456789ab",
        "/srv/cloudhelm/node_01/": "/srv/cloudhelm/node_01",
    }
    for raw, expected in valid_paths.items():
        require(node_tools.validate_safe_linux_path(raw) == expected, f"合法路径未通过：{raw}")

    invalid_paths = (
        "", "/", "///", "opt/cloudhelm-runner", "./tools",
        "/opt/../etc", "/..", "/opt/./tools", "/opt//tools",
        "/mnt", "/mnt/c", "/mnt/d/cloudhelm",
        "/opt/my tools", "/opt/tools\n", "/opt/tools\t", "/opt/tools\x00",
        "/opt/tools;rm", "/opt/tools$(id)", "/opt/tools|cat",
        "/opt/tools&echo", "/opt/tools`id`", "/opt/tools'a'", "/opt/tools:path",
    )
    for raw in invalid_paths:
        expect_error(lambda value=raw: node_tools.validate_safe_linux_path(value), ValueError, f"path={raw!r}")


def test_node_tools_config_and_ssh() -> None:
    env = {
        "CLOUDHELM_NODE_SSH_TARGET": "root@10.8.0.4",
        "CLOUDHELM_NODE_SSH_IDENTITY_FILE": "/home/ops/.ssh/id_ed25519",
        "CLOUDHELM_NODE_SSH_PORT": "2222",
        "CLOUDHELM_NODE_TOOLS_DIR": "/opt/cloudhelm-runner",
        "CLOUDHELM_NODE_SSH_CLIENT": "windows",
        "CLOUDHELM_NODE_MIN_FREE_GIB": "24",
        "CLOUDHELM_NODE_CHECK_RECOVERY": "1",
        "CLOUDHELM_NODE_KNOWN_HOSTS_FILE": "/home/ops/.ssh/known_hosts",
        "CLOUDHELM_NODE_STRICT_HOST_KEY": "accept-new",
    }
    from_env = node_tools.parse_config([], environ=env)
    require(from_env.target == "root@10.8.0.4" and from_env.port == 2222, "环境变量 target/port 未生效")
    require(from_env.tools_dir == "/opt/cloudhelm-runner" and from_env.ssh_client == "ssh.exe", "工具目录或客户端错误")
    require(from_env.min_free_gib == 24 and from_env.check_recovery is True, "空间下限或恢复工具检查开关未生效")
    require(from_env.with_browser is False and from_env.strict_host_key == "accept-new", "默认浏览器开关或主机校验错误")

    override = node_tools.parse_config([
        "--target", "ops@10.8.0.9", "--identity-file", "/tmp/id_override", "--port", "2200",
        "--tools-dir", "/var/lib/cloudhelm-tools", "--ssh-client", "auto",
        "--min-free-gib", "12", "--strict-host-key", "yes",
    ], environ=env)
    require(override.target == "ops@10.8.0.9" and override.identity_file == "/tmp/id_override", "CLI 应优先于环境变量")
    require(override.port == 2200 and override.tools_dir == "/var/lib/cloudhelm-tools", "CLI port/tools_dir 应优先")
    require(override.ssh_client == "ssh" and override.min_free_gib == 12 and override.strict_host_key == "yes", "CLI 覆盖异常")

    cmd = node_tools.ssh_args(from_env)
    require(cmd[0] == "ssh.exe" and cmd[cmd.index("-p") + 1] == "2222", "ssh_args 客户端或端口错误")
    require("-oStrictHostKeyChecking=accept-new" in cmd, "ssh_args 缺少主机校验策略")
    require("-oUserKnownHostsFile=/home/ops/.ssh/known_hosts" in cmd, "ssh_args 缺少 known_hosts 参数")
    require("-oHostKeyAlgorithms=ssh-ed25519" not in cmd, "不应写死单一 HostKeyAlgorithms")
    require(f"-oHostKeyAlgorithms={node_tools.SAFE_HOST_KEY_ALGORITHMS}" in cmd, "应配置多算法安全主机密钥列表")


def test_node_tools_browser_and_validation() -> None:
    base_argv = ["--target", "root@10.8.0.4", "--identity-file", "/tmp/key", "--tools-dir", "/opt/cloudhelm-runner"]
    headless = node_tools.parse_config(base_argv, environ={})
    require("microsoft-edge" not in node_tools.required_tools(headless), "默认无头节点不应要求 microsoft-edge")
    prepare_script = node_tools.build_prepare_python_script(headless)
    require("playwright" not in prepare_script, "默认不应安装 playwright")
    require('export PATH="/usr/sbin:/sbin:$PATH"' in prepare_script, "准备 Python 脚本应补充 sbin PATH")
    headless_script = node_tools.build_check_script(headless, {"pydantic": "2.11.0"})
    require("microsoft-edge" not in headless_script and "playwright" not in headless_script, "默认检查脚本不应含浏览器项")
    sbin_export = 'export PATH="/usr/sbin:/sbin:$PATH"'
    require(sbin_export in headless_script, "节点工具检查脚本应补充 sbin PATH")
    require(
        headless_script.index(sbin_export) < headless_script.index("command -v"),
        "sbin PATH 应在检查系统工具之前导出",
    )

    with_browser = node_tools.parse_config([*base_argv, "--with-browser"], environ={})
    require("microsoft-edge" in node_tools.required_tools(with_browser), "开启 --with-browser 应要求 microsoft-edge")
    require("playwright==1.59.0" in node_tools.build_prepare_python_script(with_browser), "开启 --with-browser 应安装 playwright")
    browser_script = node_tools.build_check_script(with_browser, {"pydantic": "2.11.0"})
    require("microsoft-edge" in browser_script and "playwright.sync_api" in browser_script, "开启 --with-browser 应检查浏览器")

    legacy_env = {
        "P4_" + "SFTP_TARGET": "root@10.8.0.4",
        "P4_" + "SFTP_IDENTITY_FILE": "/tmp/key",
        "P4_" + "NODE_TOOLS": "/opt/cloudhelm-runner",
    }
    expect_error(lambda: node_tools.parse_config([], environ=legacy_env), ValueError, "不应兼容旧环境变量")
    expect_error(
        lambda: node_tools.parse_config([], environ={
            "CLOUDHELM_NODE_SSH_TARGET": "-oProxyCommand=id",
            "CLOUDHELM_NODE_SSH_IDENTITY_FILE": "/k",
            "CLOUDHELM_NODE_TOOLS_DIR": "/opt/r",
        }),
        ValueError,
        "环境变量 target 以 - 开头应拒绝",
    )
    for bad_args in (
        ["--target=-oProxyCommand=id", "--identity-file", "/k", "--tools-dir", "/opt/r"],
        [*base_argv, "--port", "0"],
        [*base_argv, "--port", "70000"],
        [*base_argv, "--min-free-gib", "0"],
        [*base_argv, "--ssh-client", "putty"],
        [*base_argv, "--strict-host-key", "no"],
    ):
        expect_error(lambda argv=bad_args: node_tools.parse_config(argv, environ={}), ValueError, f"argv={bad_args}")


def test_node_connect_options() -> None:
    minimal = SimpleNamespace(
        project_id="proj-demo", target_id="node-01",
        identity_file=Path("/tmp/id_ed25519"), tools_dir="/opt/cloudhelm-runner",
    )
    opts = node_connect.resolve_connect_options(minimal)
    require(bool(re.fullmatch(r"runner-[0-9a-f]{12}", opts.runner_name)), f"默认 runner_name 异常：{opts.runner_name}")
    require(opts.state_root == f"/var/lib/cloudhelm-runner/{opts.runner_name}", "默认 state_root 异常")
    require(opts.runtime_uid is None and opts.runtime_gid is None and opts.storage_gib == 9, "默认参数异常")
    require(opts.hub_url is None and opts.with_browser is False, "默认 hub_url/with_browser 异常")
    require("microsoft-edge" not in node_connect.required_node_tools(False), "默认节点接入不应要求浏览器")
    require("microsoft-edge" in node_connect.required_node_tools(True), "开启浏览器时应检查 microsoft-edge")

    explicit = SimpleNamespace(
        project_id="proj-demo", target_id="node-01", identity_file="/tmp/id_ed25519",
        tools_dir="/var/lib/cloudhelm-tools", state_root="/var/lib/cloudhelm-runner/custom-a",
        runtime_uid=2001, runtime_gid=2002, storage_gib=16, runner_name="builder-prod-01",
        hub_url="https://10.8.0.88:19443/", session_file="/tmp/session.token", with_browser=True,
    )
    parsed = node_connect.resolve_connect_options(explicit)
    require(parsed.runtime_uid == 2001 and parsed.runtime_gid == 2002, "显式 UID/GID 解析错误")
    require(parsed.storage_gib == 16 and parsed.hub_url == "https://10.8.0.88:19443", "显式容量或 Hub 地址错误")
    remote_env = node_connect._remote_env(parsed, f"{parsed.tools_dir}/{parsed.runner_name}", 2001, 2002, parsed.hub_url)
    for token in (
        "CLOUDHELM_NODE_TOOLS_DIR=/var/lib/cloudhelm-tools",
        "CLOUDHELM_STATE_ROOT=/var/lib/cloudhelm-runner/custom-a",
        "CLOUDHELM_RUNTIME_UID=2001", "CLOUDHELM_RUNTIME_GID=2002",
        "CLOUDHELM_RUNNER_NAME=builder-prod-01", "CLOUDHELM_RUNNER_HUB_URL=https://10.8.0.88:19443",
    ):
        require(token in remote_env, f"目标机环境变量缺失：{token}")


def test_node_connect_runtime_ids_and_errors() -> None:
    class FakeSession:
        def __init__(self, stdout: str):
            self.stdout = stdout
            self.scripts: list[str] = []

        def run_bash(self, script: str, timeout: int = 120):
            self.scripts.append(script)
            return subprocess.CompletedProcess(args=["bash"], returncode=0, stdout=self.stdout, stderr="")

    session = FakeSession("58502\n")
    require(node_connect.resolve_runtime_ids(session, None, None) == (58502, 58502), "自动探测 UID/GID 失败")
    require('export PATH="/usr/sbin:/sbin:$PATH"' in session.scripts[0], "目标机 SSH 脚本应补充 sbin PATH")
    require("getent passwd" in session.scripts[0] and "getent group" in session.scripts[0], "探测脚本应检查 passwd 和 group")
    require(node_connect.resolve_runtime_ids(session, None, 2050) == (58502, 2050), "自动探测 UID + 显式 GID 失败")
    require(node_connect.resolve_runtime_ids(session, 2010, None) == (2010, 2010), "显式 UID 时 GID 应默认等于 UID")

    bad_cases = (
        dict(runtime_uid=999), dict(runtime_uid=65535), dict(runtime_uid=True), dict(runtime_gid=0),
        dict(storage_gib=3), dict(storage_gib=17), dict(storage_gib=False),
        dict(runner_name="Bad_Name"), dict(runner_name="1runner"), dict(runner_name="a"), dict(runner_name="a" * 33),
        dict(hub_url="http://10.8.0.88:19443"), dict(hub_url="https://10.8.0.88:19443/path"),
        dict(hub_url="https://10.8.0.88:19443 bad"), dict(hub_url="https://user:pass@10.8.0.88:19443"),
        dict(tools_dir="/mnt/c/tools"), dict(state_root="/"),
        dict(tools_dir="/" + "a" * 90, runner_name="runner-0123456789ab"),
    )
    for override in bad_cases:
        data = dict(project_id="proj-demo", target_id="node-01", identity_file=Path("/tmp/k"), tools_dir="/opt/runner")
        data.update(override)
        expect_error(lambda d=data: node_connect.resolve_connect_options(SimpleNamespace(**d)), ValueError, f"{override}")


def test_node_connect_package_cwd_independent() -> None:
    prev_cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="cloudhelm-node-pkg-") as tmp:
        tmp_dir = Path(tmp)
        ca_file = tmp_dir / "hub-ca.pem"
        ca_file.write_text("ca-cert-body\n", encoding="utf-8")
        try:
            os.chdir(tmp_dir)
            bundle = node_connect.package(ca_file, SecretStr("chru1_test_token_value"))
        finally:
            os.chdir(prev_cwd)
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as archive:
        names = set(archive.getnames())
    require("pyproject.toml" in names, "打包归档缺少 pyproject.toml")
    require("scripts/stack/node_services.py" in names, "打包归档缺少 scripts/stack/node_services.py")
    require("ca.crt" in names and "credential" in names, "打包归档缺少 ca.crt 或 credential")


def test_node_builder() -> None:
    sig = inspect.signature(node_builder.registration)
    require(sig.parameters["prefix"].default == "runner", "registration 默认 prefix 应为 runner")

    require(node_builder.parse_storage_bytes() == 9 * 1024**3, "默认构建盘大小应为 9 GiB")
    require(node_builder.parse_storage_bytes("4294967296") == 4 * 1024**3, "字符串字节数解析失败")
    require(node_builder.parse_storage_bytes(16 * 1024**3) == 16 * 1024**3, "16 GiB 上限应允许")
    for bad_size in (0, 16 * 1024**2, 9 * 1024**3 + 512, 17 * 1024**3, True, "abc", "-1048576"):
        expect_error(lambda value=bad_size: node_builder.parse_storage_bytes(value), ValueError, f"size={bad_size!r}")

    require(node_builder.detect_build_platform("x86_64") == "linux/amd64", "x86_64 应映射为 linux/amd64")
    require(node_builder.detect_build_platform("amd64") == "linux/amd64", "amd64 应映射为 linux/amd64")
    require(node_builder.detect_build_platform("aarch64") == "linux/arm64", "aarch64 应映射为 linux/arm64")
    require(node_builder.detect_build_platform("arm64") == "linux/arm64", "arm64 应映射为 linux/arm64")
    with patch("scripts.stack.node_builder.platform.machine", return_value="aarch64"):
        require(node_builder.detect_build_platform() == "linux/arm64", "platform.machine()=aarch64 检测失败")
    with patch("scripts.stack.node_builder.platform.machine", return_value="x86_64"):
        require(node_builder.detect_build_platform() == "linux/amd64", "platform.machine()=x86_64 检测失败")
    for bad_arch in ("", "riscv64", "armv7l", "i686"):
        expect_error(lambda value=bad_arch: node_builder.detect_build_platform(value), ValueError, f"arch={bad_arch!r}")

    # 验证 warm_images 使用动态检测平台而非硬编码架构
    with tempfile.TemporaryDirectory(prefix="cloudhelm-node-warm-") as tmp:
        tmp_path = Path(tmp)
        tools_dir = tmp_path / "tools"
        state_dir = tmp_path / "state"
        tools_dir.mkdir()
        state_dir.mkdir()
        pull_calls: list[tuple[str, ...]] = []
        export_calls: list[list[object]] = []

        class FakeDockerClient:
            @classmethod
            def create(cls, _work):
                return cls()

            def run(self, *args, **_kwargs):
                pull_calls.append(args)
                if args and args[0] == "image":
                    return subprocess.CompletedProcess(args=args, returncode=0, stdout="sha256:testdigest\n", stderr="")
                return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

        fake_tool = SimpleNamespace(
            TOOLCHAIN_TAG="moby/buildkit:test",
            TOOLCHAIN_DIGEST="sha256:testdigest",
            DockerClient=FakeDockerClient,
        )

        def fake_subproc_run(cmd, **_kwargs):
            export_calls.append(list(cmd))
            Path(cmd[-2]).write_bytes(b"archive")
            return subprocess.CompletedProcess(args=cmd, returncode=0)

        with (
            patch("scripts.stack.node_builder.runner", return_value=fake_tool),
            patch("scripts.stack.node_builder.resolve_tools_dir", return_value=tools_dir),
            patch("scripts.stack.node_builder.resolve_state_root", return_value=state_dir),
            patch("scripts.stack.node_builder.use_socket", return_value=nullcontext()),
            patch("scripts.stack.node_builder.platform.machine", return_value="aarch64"),
            patch("scripts.stack.node_builder.subprocess.run", side_effect=fake_subproc_run),
            redirect_stdout(io.StringIO()),
        ):
            node_builder.warm_images(tmp_path / "docker.sock")

        require(any("--platform=linux/arm64" in call for call in pull_calls), "warm_images pull 未使用动态检测平台")
        require(
            bool(export_calls) and "--platform" in export_calls[0]
            and export_calls[0][export_calls[0].index("--platform") + 1] == "linux/arm64",
            "warm_images ctr export 未使用动态检测平台",
        )
        require((tools_dir / "bases.tar").is_file(), "warm_images 未落盘 bases.tar")

    owner = node_builder.resolve_runtime_owner({"CLOUDHELM_RUNTIME_UID": "2100", "CLOUDHELM_RUNTIME_GID": "2200"})
    require(owner == (2100, 2200), "resolve_runtime_owner 未分别读取 UID/GID")
    expect_error(lambda: node_builder.resolve_runtime_owner({"CLOUDHELM_RUNTIME_UID": "2100"}), ValueError, "缺 GID")
    expect_error(lambda: node_builder.resolve_runtime_owner({"CLOUDHELM_RUNTIME_GID": "2200"}), ValueError, "缺 UID")

    require(
        node_builder.resolve_hub_url({"CLOUDHELM_RUNNER_HUB_URL": "https://10.8.0.88:19443/"}) == "https://10.8.0.88:19443",
        "resolve_hub_url 合法地址失败",
    )
    expect_error(lambda: node_builder.resolve_hub_url({}), ValueError, "缺少 CLOUDHELM_RUNNER_HUB_URL 必须报错")
    expect_error(
        lambda: node_builder.resolve_hub_url({"CLOUDHELM_RUNNER_HUB_URL": "http://127.0.0.1:19443"}),
        ValueError,
        "非 HTTPS 地址应被拒绝",
    )
    expect_error(
        lambda: node_builder.resolve_state_root({"CLOUDHELM_STATE_ROOT": "/mnt/c/state"}),
        ValueError,
        "禁止 /mnt/ 状态目录",
    )
    with tempfile.TemporaryDirectory(prefix="cloudhelm-node-builder-") as tmp:
        require(node_builder._measure_available_disk(Path(tmp) / "not-yet-created") > 0, "测量可用磁盘应返回正整数")


def _prepare_service_workdir(base: Path) -> tuple[Path, Path, dict[str, str]]:
    tools_dir = base / "tools"
    workdir = tools_dir / "runner-alpha"
    workdir.mkdir(parents=True)
    for name in node_services.REQUIRED_WORKDIR_FILES:
        (workdir / name).write_text("placeholder", encoding="utf-8")
    env = {
        "CLOUDHELM_STATE_ROOT": "/var/lib/cloudhelm-runner/runner-alpha",
        "CLOUDHELM_RUNTIME_UID": "2300",
        "CLOUDHELM_RUNTIME_GID": "2301",
    }
    return tools_dir, workdir, env


def test_node_services_render() -> None:
    with tempfile.TemporaryDirectory(prefix="cloudhelm-node-services-") as tmp:
        tools_dir, workdir, base_env = _prepare_service_workdir(Path(tmp))
        cfg = node_services.resolve_service_config(cwd=workdir, environ=base_env)
        require(cfg.tools_dir == tools_dir and cfg.runner_name == "runner-alpha", "默认工具目录或实例名错误")
        require(cfg.runtime_uid == 2300 and cfg.runtime_gid == 2301, "运行账号解析错误")

        rendered = node_services.render_units(cfg, python_executable="/opt/runner/runtime/bin/python3.12")
        require(rendered["host_unit_name"] == "cloudhelm-runner-alpha-host.service", "host unit 名称不符")
        require(rendered["runner_unit_name"] == "cloudhelm-runner-alpha-runner.service", "runner unit 名称不符")
        require(rendered["apparmor_profile"] == "cloudhelm-buildkit-runner-alpha", "AppArmor profile 名称不符")
        require(f"Environment=CLOUDHELM_STATE_ROOT={cfg.state_root}" in rendered["host_unit"], "host unit 缺状态目录")
        require(f"Environment=CLOUDHELM_NODE_TOOLS_DIR={cfg.tools_dir}" in rendered["host_unit"], "host unit 缺工具目录")
        require("--reuid=2300 --regid=2301" in rendered["runner_unit"], "runner unit 缺 UID/GID")
        require(f"--config {cfg.state_root}/agent.json" in rendered["runner_unit"], "runner unit 缺 agent.json 路径")

        renamed = node_services.resolve_service_config(
            cwd=workdir, environ={**base_env, "CLOUDHELM_RUNNER_NAME": "node-prod-02"}
        )
        require(renamed.runner_name == "node-prod-02", "显式 CLOUDHELM_RUNNER_NAME 应生效")


def test_node_services_errors() -> None:
    with tempfile.TemporaryDirectory(prefix="cloudhelm-node-services-") as tmp:
        tools_dir, workdir, base_env = _prepare_service_workdir(Path(tmp))
        expect_error(
            lambda: node_services.resolve_service_config(
                cwd=workdir, environ={"CLOUDHELM_RUNTIME_UID": "2300", "CLOUDHELM_RUNTIME_GID": "2301"}
            ),
            ValueError,
            "缺少 CLOUDHELM_STATE_ROOT 必须报错",
        )
        expect_error(
            lambda: node_services.resolve_service_config(
                cwd=tools_dir, environ={**base_env, "CLOUDHELM_NODE_TOOLS_DIR": str(tools_dir)}
            ),
            ValueError,
            "工作目录不能等于工具目录",
        )
        nested = workdir / "nested"
        nested.mkdir()
        expect_error(
            lambda: node_services.resolve_service_config(
                cwd=nested, environ={**base_env, "CLOUDHELM_NODE_TOOLS_DIR": str(tools_dir)}
            ),
            ValueError,
            "工作目录必须是工具目录的直接子目录",
        )
        expect_error(
            lambda: node_services.resolve_service_config(cwd=workdir, environ={**base_env, "CLOUDHELM_RUNNER_NAME": "Bad_Name"}),
            ValueError,
            "非法 Runner 名称必须拒绝",
        )
        (workdir / "ca.crt").unlink()
        expect_error(
            lambda: node_services.resolve_service_config(cwd=workdir, environ=base_env),
            ValueError,
            "缺少必需文件 ca.crt 必须报错",
        )


def test_static_hygiene() -> None:
    forbidden_literals = (
        "ch" + "p4",
        "P4_" + "SFTP",
        "P4_" + "NODE_",
        "58537",
        'prefix="' + 'p4"',
        "/mnt/" + "c",
        "58088",
    )
    marker_re = re.compile(
        r"(?<![A-Za-z0-9])(" + "p" + r"[0124]|" + "ph" + r"ase[0-9]*|" + "st" + r"age[0-9]*)(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    for path in TARGET_SCRIPTS:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_literals:
            require(token not in text, f"{path.name} 仍包含禁用硬编码：{token}")
        match = marker_re.search(text)
        require(match is None, f"{path.name} 仍包含阶段化标记：{match.group(0) if match else ''}")


def main() -> int:
    checks = (
        ("safe_paths", test_safe_paths),
        ("node_tools_config_and_ssh", test_node_tools_config_and_ssh),
        ("node_tools_browser_and_validation", test_node_tools_browser_and_validation),
        ("node_connect_options", test_node_connect_options),
        ("node_connect_runtime_ids_and_errors", test_node_connect_runtime_ids_and_errors),
        ("node_connect_package_cwd_independent", test_node_connect_package_cwd_independent),
        ("node_builder", test_node_builder),
        ("node_services_render", test_node_services_render),
        ("node_services_errors", test_node_services_errors),
        ("static_hygiene", test_static_hygiene),
    )
    try:
        for _, check in checks:
            check()
        print(json.dumps({"status": "passed", "method": METHOD, "checks": [name for name, _ in checks]}, ensure_ascii=False))
        return 0
    except Exception as error:
        print(json.dumps({
            "status": "failed",
            "method": METHOD,
            "error": f"{type(error).__name__}: {error}",
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
