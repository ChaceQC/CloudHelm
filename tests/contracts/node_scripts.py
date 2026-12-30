"""独立节点运维脚本的参数化、路径安全与硬编码清理契约测试。"""

from __future__ import annotations

from datetime import UTC, datetime
import inspect
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from pydantic import SecretStr

from modules.execution import development_storage as dev_storage
from modules.execution import development_storage_pin as dev_storage_pin
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    ExecutorReceipt,
    PoolRegistration,
    RunnerRegistration,
    canonical_digest,
    resource_request_digest,
)
from packages.contracts.execution.resources import (
    AllocationIdentity,
    HostResourcePool,
    ResourceRequest,
    ResourceVector,
)
from packages.contracts.execution.storage import DevelopmentStorageRef, DevelopmentStorageRegistration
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
    require(opts.hub_url is None and opts.user_id is None and opts.with_browser is False, "默认 hub_url/user_id/with_browser 异常")
    require("microsoft-edge" not in node_connect.required_node_tools(False), "默认节点接入不应要求浏览器")
    require("microsoft-edge" in node_connect.required_node_tools(True), "开启浏览器时应检查 microsoft-edge")

    explicit = SimpleNamespace(
        project_id="proj-demo", target_id="node-01", identity_file="/tmp/id_ed25519",
        tools_dir="/var/lib/cloudhelm-tools", state_root="/var/lib/cloudhelm-runner/custom-a",
        runtime_uid=2001, runtime_gid=2002, storage_gib=16, runner_name="builder-prod-01",
        hub_url="https://10.8.0.88:19443/", user_id="ops-admin", with_browser=True,
    )
    parsed = node_connect.resolve_connect_options(explicit)
    require(parsed.runtime_uid == 2001 and parsed.runtime_gid == 2002, "显式 UID/GID 解析错误")
    require(parsed.storage_gib == 16 and parsed.hub_url == "https://10.8.0.88:19443", "显式容量或 Hub 地址错误")
    require(parsed.user_id == "ops-admin", "显式管理用户 ID 解析错误")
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
        dict(user_id="   "), dict(user_id="ops admin"), dict(user_id="ops\nadmin"),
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
            patch("scripts.stack.node_builder.toolchain_mod", fake_tool),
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


def test_node_tools_cgroup_v2_precheck() -> None:
    base_argv = ["--target", "root@10.8.0.4", "--identity-file", "/tmp/key", "--tools-dir", "/opt/cloudhelm-runner"]
    cfg = node_tools.parse_config(base_argv, environ={})
    check_script = node_tools.build_check_script(cfg, {"pydantic": "2.11.0"})
    require("/sys/fs/cgroup/cgroup.controllers" in check_script, "检查脚本缺少 cgroup.controllers 校验")
    require("cgroup2" in check_script, "检查脚本缺少 cgroup2 挂载类型校验")
    require(node_tools.CGROUP_V2_REQUIRED_ERROR in check_script, "检查脚本缺少纯 cgroup v2 中文错误提示")
    require("systemd.unified_cgroup_hierarchy=0" in node_tools.CGROUP_V2_REQUIRED_ERROR, "提示应说明移除 cgroup v1 配置")

    def _run_cgroup_snippet(controllers_exists: bool, mounts_content: str) -> str:
        with tempfile.TemporaryDirectory(prefix="cloudhelm-cgv2-") as tmp:
            tmp_dir = Path(tmp)
            controllers = tmp_dir / "cgroup.controllers"
            if controllers_exists:
                controllers.write_text("cpuset cpu io memory hugetlb pids rdma misc\n", encoding="utf-8")
            mounts = tmp_dir / "mounts"
            mounts.write_text(mounts_content, encoding="utf-8")
            snippet = node_tools.build_cgroup_v2_check_snippet(
                controllers_path=str(controllers),
                mounts_path=str(mounts),
            )
            result = subprocess.run(
                ["bash", "-lc", snippet],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            return result.stdout.strip()

    pure_v2 = _run_cgroup_snippet(
        True,
        "sysfs /sys sysfs rw 0 0\n"
        "cgroup2 /sys/fs/cgroup cgroup2 rw,nosuid,nodev,noexec,relatime,nsdelegate 0 0\n",
    )
    require(pure_v2 == "", f"纯 cgroup v2 场景应通过，实际输出：{pure_v2!r}")

    v1_only = _run_cgroup_snippet(
        False,
        "tmpfs /sys/fs/cgroup tmpfs ro,nosuid,nodev,noexec,mode=755 0 0\n"
        "cgroup /sys/fs/cgroup/memory cgroup rw,nosuid,nodev,noexec,memory 0 0\n",
    )
    require(v1_only == node_tools.CGROUP_V2_REQUIRED_ERROR, f"cgroup v1 场景应失败，实际输出：{v1_only!r}")

    hybrid_mode = _run_cgroup_snippet(
        False,
        "tmpfs /sys/fs/cgroup tmpfs ro,nosuid,nodev,noexec,mode=755 0 0\n"
        "cgroup2 /sys/fs/cgroup/unified cgroup2 rw,nosuid,nodev,noexec 0 0\n"
        "cgroup /sys/fs/cgroup/cpu,cpuacct cgroup rw,nosuid,nodev,noexec,cpu,cpuacct 0 0\n",
    )
    require(hybrid_mode == node_tools.CGROUP_V2_REQUIRED_ERROR, f"hybrid 场景应失败，实际输出：{hybrid_mode!r}")

    mixed_v1_under_v2 = _run_cgroup_snippet(
        True,
        "cgroup2 /sys/fs/cgroup cgroup2 rw,nosuid,nodev,noexec 0 0\n"
        "cgroup /sys/fs/cgroup/memory cgroup rw,memory 0 0\n",
    )
    require(mixed_v1_under_v2 == node_tools.CGROUP_V2_REQUIRED_ERROR, f"混挂 cgroup v1 应失败，实际输出：{mixed_v1_under_v2!r}")


def test_node_connect_package_untracked_and_filtering() -> None:
    with tempfile.TemporaryDirectory(prefix="cloudhelm-pkg-filter-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        outside = Path(tmp) / "outside.py"
        outside.write_text("SECRET = 'outside'\n", encoding="utf-8")
        ca_file = Path(tmp) / "hub-ca.pem"
        ca_file.write_text("ca-cert-body\n", encoding="utf-8")

        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)

        def write_file(rel: str, text: str = "x = 1\n") -> Path:
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            return target

        write_file(".gitignore", "*.ignored\n")
        write_file("pyproject.toml", "[project]\nname = 'demo'\n")
        write_file("scripts/stack/node_services.py", "def ok(): pass\n")
        write_file("modules/common/tracked.py", "TRACKED = True\n")
        write_file("infra/runtime/buildkit.apparmor", "profile test {}\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

        # 未暂存的新增有效源码和合法资产
        write_file("modules/common/untracked_module.py", "NEW = True\n")
        write_file("services/dev-runner/new_helper.py", "HELPER = True\n")
        write_file("examples/standalone-project/.env.example", "FOO=bar\n")
        write_file("examples/standalone-project/compose.yaml", "services: {}\n")

        # 各类敏感文件、缓存、依赖目录、忽略项与符号链接（均须排除）
        write_file("modules/.env", "SECRET=1\n")
        write_file("modules/.env.production", "SECRET=2\n")
        write_file("modules/common/private.key", "PRIVATE\n")
        write_file("modules/common/cert.pem", "CERT\n")
        write_file("modules/common/__pycache__/untracked_module.cpython-312.pyc", "pyc")
        write_file("modules/.venv/lib/site.py", "VENV = True\n")
        write_file("examples/standalone-project/node_modules/pkg/index.js", "module.exports = 1;\n")
        write_file("examples/standalone-project/.env", "API_KEY=bad\n")
        write_file("examples/standalone-project/dev.sqlite3", "sqlite")
        write_file("modules/common/notes.ignored", "ignored")
        (repo / "modules/common/symlink_leak.py").symlink_to(outside)

        collected = node_connect.collect_package_files(repo)
        require("modules/common/tracked.py" in collected, "已跟踪源码未进入清单")
        require("modules/common/untracked_module.py" in collected, "未暂存新增源码未进入清单")
        require("services/dev-runner/new_helper.py" in collected, "未暂存 Runner 源码未进入清单")
        require("examples/standalone-project/.env.example" in collected, "合法示例 .env.example 不应被误杀")
        require("examples/standalone-project/compose.yaml" in collected, "合法示例 compose.yaml 未进入清单")

        forbidden_expected = (
            "modules/.env",
            "modules/.env.production",
            "modules/common/private.key",
            "modules/common/cert.pem",
            "modules/common/__pycache__/untracked_module.cpython-312.pyc",
            "modules/.venv/lib/site.py",
            "examples/standalone-project/node_modules/pkg/index.js",
            "examples/standalone-project/.env",
            "examples/standalone-project/dev.sqlite3",
            "modules/common/notes.ignored",
            "modules/common/symlink_leak.py",
        )
        for item in forbidden_expected:
            require(item not in collected, f"敏感或非源码文件被误纳入打包清单：{item}")

        bundle = node_connect.package(ca_file, SecretStr("chru1_test_token_value"), repo_root=repo)
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as archive:
            names = set(archive.getnames())
        require("modules/common/untracked_module.py" in names, "tar.gz 归档缺少未暂存源码")
        require("ca.crt" in names and "credential" in names, "tar.gz 归档缺少 ca.crt 或 credential")
        for item in forbidden_expected:
            require(item not in names, f"tar.gz 归档泄露禁用文件：{item}")


def _make_ext4_fixture_dir(state_root: Path, storage_id: str, *, uid: int, gid: int) -> tuple[DevelopmentStorageRef, DevelopmentStorageRegistration]:
    dev_root = state_root / "development-storage"
    dev_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(dev_root, 0o700)
    inst_dir = dev_root / storage_id
    inst_dir.mkdir(mode=0o700)
    os.chmod(inst_dir, 0o700)
    data_dir = inst_dir / "data"
    data_dir.mkdir(mode=0o700)
    os.chmod(data_dir, 0o700)
    lock_file = inst_dir / "admission.lock"
    lock_file.write_bytes(b"")
    os.chmod(lock_file, 0o600)

    fs_uuid = str(uuid.uuid4())
    vol_file = inst_dir / "volume.ext4"
    superblock = bytearray(120)
    superblock[56:58] = b"\x53\xef"
    superblock[104:120] = uuid.UUID(fs_uuid).bytes
    vol_bytes = bytes(1024) + bytes(superblock) + bytes(32 * 1024**2 - 1024 - len(superblock))
    vol_file.write_bytes(vol_bytes)
    os.chmod(vol_file, 0o600)
    st = vol_file.stat()

    reg = DevelopmentStorageRegistration(
        storage_id=storage_id,
        method_revision="development-storage-r3",
        managed_docker=True,
        instance_revision="a" * 32,
        filesystem_uuid=fs_uuid,
        owner_uid=uid,
        backing_file_bytes=st.st_size,
        backing_device=st.st_dev,
        backing_inode=st.st_ino,
        created_at=datetime.now(UTC),
        scope="local_controlled_development",
        allowed_purposes=("git", "workspace", "candidate", "cache", "archive"),
    )
    reg_file = inst_dir / "registration.json"
    reg_file.write_text(reg.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.chmod(reg_file, 0o600)
    ref = DevelopmentStorageRef(storage_id=storage_id, instance_revision=reg.instance_revision, purpose="workspace")
    return ref, reg


def _write_running_managed_ledger(state_root: Path, ref: DevelopmentStorageRef, *, binding: str) -> None:
    host_id = "linux-host-" + "1" * 64
    pool_id = f"pool-{host_id}"
    runner_id = "runner-alpha-builder"
    owner_id = "runner-alpha-volume"
    recipe = canonical_digest({"test": "development", "storage": ref.storage_id})
    dev_limits = ResourceVector(memory_mib=4096, cpu_millicores=3000, pids=512, disk_bytes=4 * 1024**3, heavy_slots=1)
    runner_reg = RunnerRegistration(
        protocol_revision=LIFECYCLE_PROTOCOL,
        executor_instance_id=runner_id,
        host_resource_pool_id=pool_id,
        physical_host_id=host_id,
        hub_incarnation="hub-inst-01",
        resource_generation=1,
        backend=DEVELOPMENT_BACKEND,
        maximum=dev_limits,
        cpu_period_us=100000,
        capability_evidence_ref="runner-alpha-measurement",
        recipe_digest=recipe,
        storage=ref,
        storage_owner_reservation_id=owner_id,
    )
    identity = AllocationIdentity(
        reservation_id="res-running-01",
        operation_id="op-build-01",
        resource_group_id="grp-build-01",
        resource_group_digest=recipe,
        host_resource_pool_id=pool_id,
        executor_instance_id=runner_id,
        hub_incarnation="hub-inst-01",
        resource_generation=1,
        cpu_period_us=100000,
    )
    req_stub = ResourceRequest(
        identity=identity,
        request_digest="sha256:" + "0" * 64,
        request_vector=dev_limits,
        accounted_vector=dev_limits,
        hard_limits=dev_limits,
    )
    req = req_stub.model_copy(update={"request_digest": resource_request_digest(req_stub)})
    receipt = ExecutorReceipt(
        protocol_revision=LIFECYCLE_PROTOCOL,
        identity=identity,
        request_digest=req.request_digest,
        sequence=3,
        state="running",
        process_binding=binding,
        disk_reclaimed=False,
    )
    ledger_dir = state_root / "resources" / host_id
    ledger_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sqlite3.connect(ledger_dir / "ledger.sqlite3") as db:
        db.executescript(
            "CREATE TABLE configuration (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE TABLE allocations (reservation_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,"
            " request_json TEXT NOT NULL, receipt_json TEXT NOT NULL);"
        )
        db.execute("INSERT INTO configuration VALUES (?, ?)", ("runner:" + runner_id, runner_reg.model_dump_json()))
        db.execute(
            "INSERT INTO allocations VALUES (?, ?, ?, ?)",
            (identity.reservation_id, identity.operation_id, req.model_dump_json(), receipt.model_dump_json()),
        )
        db.commit()


def test_cold_remount_storage_recovery() -> None:
    uid, gid = os.getuid(), os.getgid()
    storage_id = "dev-storage-" + "a" * 32
    other_storage_id = "dev-storage-" + "b" * 32
    binding = "resource-" + "f" * 40
    # development_storage.root_descriptor 要求所有祖先目录不得有 group/other 写权限（不能放在 /tmp 下）
    temp_parent = Path.home()
    with tempfile.TemporaryDirectory(prefix=".cloudhelm-cold-remount-", dir=temp_parent) as tmp:
        base = Path(tmp)
        os.chmod(base, 0o700)
        state_root = base / "state"
        state_root.mkdir(mode=0o700)
        os.chmod(state_root, 0o700)
        ref, reg = _make_ext4_fixture_dir(state_root, storage_id, uid=uid, gid=gid)
        _write_running_managed_ledger(state_root, ref, binding=binding)

        empty_mountinfo = base / "mountinfo.empty"
        empty_mountinfo.write_text("1 0 8:1 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
        mounted_mountinfo = base / "mountinfo.mounted"
        data_path = state_root / "development-storage" / storage_id / "data"
        mounted_mountinfo.write_text(
            f"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
            f"99 1 7:0 / {data_path} rw,nosuid,nodev,noexec - ext4 /dev/loop0 rw\n",
            encoding="utf-8",
        )
        sys_block = base / "sys-block"
        sys_block.mkdir()
        cgroup_root = base / "cgroup"
        cgroup_root.mkdir()
        runtime_root = base / "run"
        runtime_root.mkdir()

        env_patch = {
            "CLOUDHELM_STATE_ROOT": str(state_root),
            "CLOUDHELM_RUNTIME_UID": str(uid),
            "CLOUDHELM_RUNTIME_GID": str(gid),
        }
        with (
            patch.dict(os.environ, env_patch),
            patch.object(dev_storage, "MOUNTINFO_PATH", empty_mountinfo),
            patch.object(dev_storage, "SYS_BLOCK_ROOT", sys_block),
            patch.object(dev_storage_pin, "CGROUP_ROOT", cgroup_root),
            patch.object(dev_storage_pin, "RUNTIME_ROOT", runtime_root),
            patch("modules.execution.process_inventory.collect_process_inventory", return_value=()),
        ):
            # 1. 冷重启后未挂载 + 无存活托管进程 + 无容器挂载 -> 允许冷重挂恢复
            with dev_storage_pin.allow_cold_remount_recovery(storage_id):
                dev_storage_pin.assert_no_container_mounts(storage_id)

            # 2. 非冷重挂操作（remove / unmount / stop 等）依然严格拒绝
            expect_error(
                lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                dev_storage.DevelopmentStorageError,
                "非冷重挂操作应拒绝未回收托管执行",
            )
            expect_error(
                lambda: dev_storage_pin.assert_no_managed_execution(storage_id),
                dev_storage.DevelopmentStorageError,
                "默认 assert_no_managed_execution 应拒绝未回收托管执行",
            )

            # 3. 跨 storage_id 的冷重挂上下文不能放行当前盘
            with dev_storage_pin.allow_cold_remount_recovery(other_storage_id):
                expect_error(
                    lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                    dev_storage.DevelopmentStorageError,
                    "跨 storage_id 上下文不得放行",
                )

            # 4. 已挂载（mountinfo 含该 data 挂载点）时即使声明冷重挂也必须拒绝
            with patch.object(dev_storage, "MOUNTINFO_PATH", mounted_mountinfo):
                with dev_storage_pin.allow_cold_remount_recovery(storage_id):
                    expect_error(
                        lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                        dev_storage.DevelopmentStorageError,
                        "工作盘已挂载时不得放行冷重挂",
                    )

            # 5. 本机仍有存活托管 cgroup 切片或运行时目录时必须拒绝
            live_slice = cgroup_root / ("cloudhelmresource" + binding[9:] + ".slice")
            live_slice.mkdir()
            try:
                with dev_storage_pin.allow_cold_remount_recovery(storage_id):
                    expect_error(
                        lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                        dev_storage.DevelopmentStorageError,
                        "存在存活托管 cgroup 切片时不得放行冷重挂",
                    )
            finally:
                live_slice.rmdir()

            live_runtime = runtime_root / ("cloudhelm-engine-" + binding[9:41])
            live_runtime.mkdir()
            try:
                with dev_storage_pin.allow_cold_remount_recovery(storage_id):
                    expect_error(
                        lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                        dev_storage.DevelopmentStorageError,
                        "存在存活托管引擎运行时目录时不得放行冷重挂",
                    )
            finally:
                live_runtime.rmdir()

            # 6. 本机 Docker 容器挂载了工作盘目录时仍严格拒绝
            with patch(
                "modules.execution.process_inventory.collect_process_inventory",
                return_value=({"mounts": [{"Source": str(data_path)}]},),
            ):
                with dev_storage_pin.allow_cold_remount_recovery(storage_id):
                    try:
                        dev_storage_pin.assert_no_container_mounts(storage_id)
                    except dev_storage.DevelopmentStorageError as exc:
                        require(
                            str(exc) == "storage_container_mounts_require_reconciliation",
                            f"容器挂载冲突错误码异常：{exc}",
                        )
                    else:
                        raise AssertionError("存在容器挂载时应抛出 storage_container_mounts_require_reconciliation")

            # 7. 验证 node_services.prepare_storage() 在未挂载时启用冷重挂上下文并触发 remount
            remount_calls: list[tuple[str, str, bool]] = []

            def fake_change_fixture(sid: str, action: str, *, expected=None):
                dev_storage_pin.assert_no_container_mounts(sid)
                remount_calls.append((sid, action, expected == reg))
                return {"phase": action}

            fake_host_mod = SimpleNamespace(
                HostConfiguration=object,
                read_registration_file=lambda _p, _t: SimpleNamespace(
                    registrations=(SimpleNamespace(runner=SimpleNamespace(storage=ref)),)
                ),
            )
            fake_maint_mod = SimpleNamespace(storage=dev_storage, change_fixture=fake_change_fixture)
            fake_storage_mod = SimpleNamespace(observe_backing=lambda _ref, *, mounted=False: reg)

            def fake_runner(name: str):
                return {
                    "resource_host": fake_host_mod,
                    "development_storage_maintenance": fake_maint_mod,
                    "resource_storage": fake_storage_mod,
                }[name]

            with patch.object(node_services, "runner", side_effect=fake_runner):
                node_services.prepare_storage()
            require(remount_calls == [(storage_id, "remount", True)], f"prepare_storage 未执行冷重挂：{remount_calls}")
            # prepare_storage 返回后上下文必须已清理，不能泄漏冷重挂权限
            expect_error(
                lambda: dev_storage_pin.assert_no_container_mounts(storage_id),
                dev_storage.DevelopmentStorageError,
                "prepare_storage 结束后冷重挂上下文不得残留",
            )


def test_same_host_deployment_pool_reuse_and_upgrade() -> None:
    host_id = "linux-host-" + "2" * 64
    other_host_id = "linux-host-" + "3" * 64
    incarnation = "hub-install-2026"
    pool_id = f"pool-{host_id}"
    deploy_cap = ResourceVector(
        memory_mib=2048,
        cpu_millicores=2000,
        disk_bytes=8 * 1024**3,
        pids=512,
        heavy_slots=0,
        preview_slots=0,
    )
    deploy_pool = PoolRegistration(
        hub_incarnation=incarnation,
        resource_generation=1,
        pool=HostResourcePool(
            host_resource_pool_id=pool_id,
            physical_host_id=host_id,
            executor_instance_ids=("remote-exec-01",),
            capacity_revision=1,
            configured_budget=deploy_cap,
            measured_allocatable_capacity=deploy_cap,
            unknown_occupancy_upper_bound=ResourceVector(),
            host_identity_evidence_ref="ssh-host-inst-001",
            capacity_evidence_ref="ssh-capacity-inst-001",
            group_limits_evidence_ref="ssh-limits-inst-001",
        ),
    )

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def mappings(self):
            return self

        def all(self):
            return list(self._rows)

    class FakeConn:
        def __init__(self, *, pool_rows, has_runner=None, has_res=None, has_cred=None):
            self.pool_rows = pool_rows
            self.scalars = [has_runner, has_res, has_cred]
            self.scalar_idx = 0
            self.locks: list[str] = []

        def scalar(self, _stmt):
            val = self.scalars[self.scalar_idx]
            self.scalar_idx += 1
            return val

        def execute(self, stmt):
            text_sql = str(stmt)
            if "pg_advisory_xact_lock" in text_sql:
                self.locks.append(text_sql)
                return None
            return FakeResult(self.pool_rows)

    existing_row = {
        "host_resource_pool_id": pool_id,
        "physical_host_id": host_id,
        "registration_json": deploy_pool.model_dump(mode="json"),
    }

    # 1. 空部署池允许复用；已有 Runner/预留/凭据或不同物理机/不同控制面必须拒绝
    reusable = node_connect.is_reusable_deployment_pool(
        FakeConn(pool_rows=[existing_row]),
        existing_row,
        physical_host_id=host_id,
        incarnation=incarnation,
    )
    require(reusable == deploy_pool, "同物理机无 Runner 的 SSH 部署池应判定为可复用")
    require(
        node_connect.is_reusable_deployment_pool(
            FakeConn(pool_rows=[existing_row], has_runner="existing-runner"),
            existing_row,
            physical_host_id=host_id,
            incarnation=incarnation,
        ) is None,
        "已登记 Runner 的池不应允许作为部署池重复升级",
    )
    require(
        node_connect.is_reusable_deployment_pool(
            FakeConn(pool_rows=[existing_row], has_res="res-1"),
            existing_row,
            physical_host_id=host_id,
            incarnation=incarnation,
        ) is None,
        "已有预留的池不应允许升级",
    )
    require(
        node_connect.is_reusable_deployment_pool(
            FakeConn(pool_rows=[existing_row], has_cred="cred-1"),
            existing_row,
            physical_host_id=host_id,
            incarnation=incarnation,
        ) is None,
        "已有 Runner 凭据的池不应允许升级",
    )
    require(
        node_connect.is_reusable_deployment_pool(
            FakeConn(pool_rows=[existing_row]),
            existing_row,
            physical_host_id=other_host_id,
            incarnation=incarnation,
        ) is None,
        "跨物理机不得复用资源池",
    )
    require(
        node_connect.is_reusable_deployment_pool(
            FakeConn(pool_rows=[existing_row]),
            existing_row,
            physical_host_id=host_id,
            incarnation="other-hub-install",
        ) is None,
        "跨 Hub 安装标识不得复用资源池",
    )

    # 2. node_builder.registration 复用已有部署池并补齐 heavy_slots 与容量
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + "c" * 32,
        instance_revision="d" * 32,
        purpose="workspace",
    )
    backing_bytes = 9 * 1024**3
    ample_measured = ResourceVector(
        memory_mib=12288,
        cpu_millicores=8000,
        pids=32768,
        disk_bytes=40 * 1024**3,
        heavy_slots=1,
        preview_slots=0,
    )
    with (
        patch.object(node_builder, "_measure_host_capacity", return_value=ample_measured),
        patch.object(node_builder, "detect_build_platform", return_value="linux/amd64"),
        patch.object(
            node_builder,
            "runner",
            side_effect=lambda name: SimpleNamespace(
                observed_host_id=lambda: host_id,
            ) if name == "resource_ledger" else node_builder.runner.__wrapped__(name)
            if hasattr(node_builder.runner, "__wrapped__") else __import__("scripts.stack.runtime_io", fromlist=["runner"]).runner(name),
        ),
    ):
        upgraded_host, _ = node_builder.registration(
            incarnation,
            storage_ref,
            backing_bytes,
            prefix="node-shared",
            capacity_before=41 * 1024**3,
            archive_store_id="archive-" + "e" * 32,
            target_capacity=deploy_cap,
            existing_pool=deploy_pool,
        )

    upgraded_pool = upgraded_host.registrations[0].pool
    require(upgraded_pool.pool.host_resource_pool_id == pool_id, "升级后必须复用原 pool_id")
    require(upgraded_pool.pool.capacity_revision == 2, "升级后 capacity_revision 应递增为 2")
    require(upgraded_pool.pool.configured_budget.heavy_slots == 1, "升级后应补齐 heavy_slots=1")
    require(
        all(
            getattr(upgraded_pool.pool.configured_budget, k) >= getattr(deploy_cap, k)
            for k in ResourceVector.model_fields
        ),
        "升级后配置预算不得低于原有部署池",
    )
    require(
        all(entry.runner.host_resource_pool_id == pool_id for entry in upgraded_host.registrations),
        "所有 Runner 必须绑定到复用后的原资源池 ID",
    )

    # 实测磁盘低于已有部署池容量时不得静默调低，应拒绝升级
    tight_measured = ResourceVector(
        memory_mib=6144,
        cpu_millicores=4000,
        pids=32768,
        disk_bytes=14 * 1024**3,
        heavy_slots=1,
        preview_slots=0,
    )
    huge_deploy_pool = deploy_pool.model_copy(
        update={
            "pool": deploy_pool.pool.model_copy(
                update={
                    "configured_budget": deploy_cap.model_copy(update={"disk_bytes": 20 * 1024**3}),
                    "measured_allocatable_capacity": deploy_cap.model_copy(update={"disk_bytes": 20 * 1024**3}),
                }
            )
        }
    )
    with (
        patch.object(node_builder, "_measure_host_capacity", return_value=tight_measured),
        patch.object(node_builder, "detect_build_platform", return_value="linux/amd64"),
        patch.object(
            node_builder,
            "runner",
            side_effect=lambda name: SimpleNamespace(observed_host_id=lambda: host_id)
            if name == "resource_ledger"
            else __import__("scripts.stack.runtime_io", fromlist=["runner"]).runner(name),
        ),
    ):
        expect_error(
            lambda: node_builder.registration(
                incarnation,
                storage_ref,
                backing_bytes,
                prefix="node-shared",
                capacity_before=15 * 1024**3,
                target_capacity=deploy_cap,
                existing_pool=huge_deploy_pool,
            ),
            ValueError,
            "宿主机实测容量低于已有部署池有效容量时应拒绝静默调低",
        )

    # 3. Hub 事务内升级：成功更新、幂等重放、跨物理机冲突拦截与降配拦截
    updated_calls: list[tuple[str, dict]] = []
    conn_ok = FakeConn(pool_rows=[existing_row])
    with (
        patch.object(node_connect, "require_maintenance_role"),
        patch.object(
            node_connect,
            "update_pool_registration_in_uow",
            side_effect=lambda _conn, *, host_resource_pool_id, registration_json: updated_calls.append(
                (host_resource_pool_id, registration_json)
            ),
        ),
    ):
        status = node_connect.register_or_upgrade_pool_in_uow(
            SimpleNamespace(connection=conn_ok),
            upgraded_pool,
            expected_existing_pool=deploy_pool,
        )
        require(status == "upgraded", f"预期返回 upgraded，实际：{status}")
        require(len(updated_calls) == 1 and updated_calls[0][0] == pool_id, "未调用 update_pool_registration_in_uow 更新原池")
        require(len(conn_ok.locks) == 1, "更新资源池前应加事务咨询锁")

        # 幂等重放
        upgraded_row = {
            "host_resource_pool_id": pool_id,
            "physical_host_id": host_id,
            "registration_json": upgraded_pool.model_dump(mode="json"),
        }
        status_idem = node_connect.register_or_upgrade_pool_in_uow(
            SimpleNamespace(connection=FakeConn(pool_rows=[upgraded_row])),
            upgraded_pool,
            expected_existing_pool=deploy_pool,
        )
        require(status_idem == "already_upgraded", f"幂等重放应返回 already_upgraded，实际：{status_idem}")

        # 跨物理机冲突必须严格拦截
        cross_host_row = {**existing_row, "physical_host_id": other_host_id}
        expect_error(
            lambda: node_connect.register_or_upgrade_pool_in_uow(
                SimpleNamespace(connection=FakeConn(pool_rows=[cross_host_row])),
                upgraded_pool,
                expected_existing_pool=deploy_pool,
            ),
            ValueError,
            "跨物理机资源池冲突必须报错",
        )

        # 试图静默调低配置预算必须严格拦截
        downgraded_pool = upgraded_pool.model_copy(
            update={
                "pool": upgraded_pool.pool.model_copy(
                    update={
                        "configured_budget": upgraded_pool.pool.configured_budget.model_copy(update={"memory_mib": 1024})
                    }
                )
            }
        )
        expect_error(
            lambda: node_connect.register_or_upgrade_pool_in_uow(
                SimpleNamespace(connection=FakeConn(pool_rows=[existing_row])),
                downgraded_pool,
                expected_existing_pool=deploy_pool,
            ),
            ValueError,
            "静默调低配置预算必须拒绝升级",
        )

    # 4. 校验 _install 携带 existing_pool 走完目标机初始化参数传递、池升级、Runner 与凭据登记
    ssh_scripts: list[str] = []
    upgrade_calls: list[tuple[str, PoolRegistration | None]] = []
    registered_runners: list[str] = []
    enrolled_pools: list[str] = []

    class FakeSsh:
        def run_bash(self, script: str, timeout: int = 120):
            ssh_scripts.append(script)
            if "scripts.stack.node_builder init" in script:
                return subprocess.CompletedProcess(
                    args=["bash"], returncode=0, stdout=upgraded_host.model_dump_json() + "\n", stderr=""
                )
            return subprocess.CompletedProcess(args=["bash"], returncode=0, stdout="", stderr="")

    class FakeUow:
        def __init__(self, _engine):
            self.connection = SimpleNamespace()

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    opts = node_connect.resolve_connect_options(SimpleNamespace(
        project_id="proj-demo",
        target_id="node-01",
        identity_file=Path("/tmp/id_ed25519"),
        tools_dir="/opt/cloudhelm-runner",
        state_root="/var/lib/cloudhelm-runner/node-shared",
        runtime_uid=2050,
        runtime_gid=2050,
        storage_gib=9,
        runner_name="node-shared",
        hub_url="https://10.8.0.88:19443",
    ))
    fake_target = SimpleNamespace(physical_host_id=host_id, platform="linux/amd64", capacity=deploy_cap)
    fake_cfg = SimpleNamespace(tls_dir=Path("/tmp"))
    with (
        patch.object(node_connect, "package", return_value=b"fake-tar-gz"),
        patch.object(node_connect, "UnitOfWork", FakeUow),
        patch.object(
            node_connect,
            "register_or_upgrade_pool_in_uow",
            side_effect=lambda _uow, pool_reg, *, expected_existing_pool=None: upgrade_calls.append(
                (pool_reg.pool.host_resource_pool_id, expected_existing_pool)
            ) or "upgraded",
        ),
        patch.object(
            node_connect,
            "register_runner_in_uow",
            side_effect=lambda _uow, runner_reg: registered_runners.append(runner_reg.executor_instance_id),
        ),
        patch.object(
            node_connect,
            "enroll_runner",
            side_effect=lambda _uow, **kw: enrolled_pools.append(kw["host_resource_pool_id"]),
        ),
        patch.object(node_connect, "_reserve_warmup", return_value="[]"),
    ):
        builder_out, _, _, uid_out, gid_out = node_connect._install(
            FakeSsh(),
            fake_cfg,
            actor=SimpleNamespace(),
            api=SimpleNamespace(),
            maintenance=SimpleNamespace(),
            incarnation=incarnation,
            options=opts,
            hub_url="https://10.8.0.88:19443",
            target=fake_target,
            existing_pool=deploy_pool,
        )
    require(uid_out == 2050 and gid_out == 2050, "_install 返回的运行 UID/GID 异常")
    require(builder_out.host_resource_pool_id == pool_id, "_install 返回的 builder 未绑定复用资源池")
    require(any(pool_id in script for script in ssh_scripts), "_install 未将已有部署池配置传递给 node_builder init")
    require(upgrade_calls == [(pool_id, deploy_pool)], f"_install 池升级调用异常：{upgrade_calls}")
    require(registered_runners == ["node-shared-storage", "node-shared-builder"], f"Runner 注册清单异常：{registered_runners}")
    require(enrolled_pools == [pool_id], f"Runner 凭据未绑定复用池：{enrolled_pools}")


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
        ("node_tools_cgroup_v2_precheck", test_node_tools_cgroup_v2_precheck),
        ("node_connect_options", test_node_connect_options),
        ("node_connect_runtime_ids_and_errors", test_node_connect_runtime_ids_and_errors),
        ("node_connect_package_cwd_independent", test_node_connect_package_cwd_independent),
        ("node_connect_package_untracked_and_filtering", test_node_connect_package_untracked_and_filtering),
        ("node_builder", test_node_builder),
        ("node_services_render", test_node_services_render),
        ("node_services_errors", test_node_services_errors),
        ("cold_remount_storage_recovery", test_cold_remount_storage_recovery),
        ("same_host_deployment_pool_reuse_and_upgrade", test_same_host_deployment_pool_reuse_and_upgrade),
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
