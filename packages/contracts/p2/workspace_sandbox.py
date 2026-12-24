"""Validated contracts for bounded in-sandbox checks, HTTP probes, exec, Compose preflight and dependency planning."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Sequence
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p1.development_environment import DevelopmentEnvironmentId
from packages.contracts.p1.project_descriptor import ServiceKey
from packages.contracts.p1.workspace_git import workspace_path


_FILTER_EXPR = re.compile(r"^[A-Za-z0-9_ .:=/-]{1,96}$")
_HTTP_PATH = re.compile(r"^/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{0,511}$")
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_EXECUTABLE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_FORBIDDEN_HEADERS = {"host", "authorization", "cookie", "proxy-authorization", "x-forwarded-for", "x-real-ip"}

SANDBOX_ALLOWED_EXECUTABLES = frozenset({
    "python", "python3", "pytest", "ruff", "mypy", "uv", "alembic",
    "node", "npm", "npx", "pnpm", "yarn", "bun", "tsc", "vitest", "eslint",
    "go", "cargo", "rustc", "java", "javac", "mvn", "gradle", "make",
    "dotnet", "php", "composer", "ruby", "bundle",
    "ls", "cat", "head", "tail", "grep", "find", "wc", "diff", "sh",
})
SANDBOX_FORBIDDEN_EXECUTABLES = frozenset({
    "bash", "zsh", "dash", "ash", "ksh", "csh", "fish",
    "curl", "wget", "nc", "ncat", "socat", "ssh", "scp", "sftp",
    "docker", "podman", "nerdctl", "kubectl", "sudo", "su",
    "chmod", "chown", "mount", "umount", "chroot", "nsenter", "env",
})
SANDBOX_FORBIDDEN_ARG_PATTERNS = (
    "/var/run/docker", "docker.sock", "/run/cloudhelm-secrets",
    "/proc/1/", "/etc/shadow", "$(", "`",
)
_PYTHON_ALLOWED_MODULES = frozenset({
    "pytest", "unittest", "py_compile", "compileall", "json.tool",
    "ruff", "mypy", "alembic", "pip",
})
_PYTHON_PIP_ALLOWED_SUBCOMMANDS = frozenset({"list", "show", "check"})


class _SandboxEnvironmentGuard(Contract):
    workspace_id: Identifier
    environment_id: DevelopmentEnvironmentId
    expected_workspace_revision: Revision
    expected_write_generation: Revision
    expected_manifest_digest: Digest


class WorkspaceRunTest(_SandboxEnvironmentGuard):
    """Run one project-declared test suite inside the isolated development sandbox container."""

    suite_id: Identifier
    service: ServiceKey | None = None
    target_path: str | None = Field(default=None, max_length=256)
    filter_expr: str | None = Field(default=None, max_length=96)
    timeout_seconds: int = Field(default=180, strict=True, ge=1, le=1800)

    @field_validator("target_path")
    @classmethod
    def check_target(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)

    @field_validator("filter_expr")
    @classmethod
    def check_filter(cls, value: str | None) -> str | None:
        if value is not None and not _FILTER_EXPR.fullmatch(value):
            raise ValueError("workspace_test_filter_invalid")
        return value


class WorkspaceRunLint(_SandboxEnvironmentGuard):
    """Run one project-declared static check / lint target inside the development sandbox."""

    target_id: Identifier
    service: ServiceKey | None = None
    paths: tuple[str, ...] = Field(default=(), max_length=16)
    timeout_seconds: int = Field(default=180, strict=True, ge=1, le=1800)

    @field_validator("paths")
    @classmethod
    def check_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(workspace_path(item) for item in values)


class WorkspaceHttpProbe(_SandboxEnvironmentGuard):
    """Send one bounded HTTP request to a declared service inside the isolated development sandbox."""

    service: ServiceKey
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"] = "GET"
    path: str = Field(default="/health", max_length=512)
    headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    body_json: dict[str, Any] | list[Any] | None = None
    body_text: str | None = Field(default=None, max_length=16384)
    timeout_seconds: int = Field(default=15, strict=True, ge=1, le=60)

    @field_validator("path")
    @classmethod
    def check_http_path(cls, value: str) -> str:
        if not _HTTP_PATH.fullmatch(value) or "://" in value or value.startswith("//"):
            raise ValueError("workspace_http_probe_path_invalid")
        return value

    @field_validator("headers")
    @classmethod
    def check_headers(cls, values: dict[str, str]) -> dict[str, str]:
        for key, val in values.items():
            if not _HEADER_NAME.fullmatch(key) or key.lower() in _FORBIDDEN_HEADERS:
                raise ValueError("workspace_http_probe_header_forbidden")
            if not isinstance(val, str) or len(val) > 512 or any(ch in "\r\n\x00" for ch in val):
                raise ValueError("workspace_http_probe_header_invalid")
        return values

    @model_validator(mode="after")
    def check_body(self) -> "WorkspaceHttpProbe":
        if self.body_json is not None and self.body_text is not None:
            raise ValueError("workspace_http_probe_body_conflict")
        if self.body_text is not None and len(self.body_text.encode("utf-8")) > 16384:
            raise ValueError("workspace_http_probe_body_too_large")
        return self


def validate_sandbox_argv(
    values: Sequence[str],
    *,
    extra_executables: Iterable[str] = (),
    check_allowlist: bool = True,
) -> tuple[str, ...]:
    """Validate sandbox exec argv against forbidden patterns and allowed/extra executables."""
    argv = tuple(values)
    if not argv or len(argv) > 32:
        raise ValueError("sandbox_exec_argument_invalid")
    total = 0
    for item in argv:
        if not isinstance(item, str) or not item or any(ch in "\x00\r\n" for ch in item):
            raise ValueError("sandbox_exec_argument_invalid")
        total += len(item)
        lowered = item.lower()
        if any(marker in lowered for marker in SANDBOX_FORBIDDEN_ARG_PATTERNS):
            raise ValueError("sandbox_exec_forbidden_path_or_syntax")
        if ".." in item.replace("\\", "/").split("/"):
            raise ValueError("sandbox_exec_path_traversal_denied")
    if total > 2048:
        raise ValueError("sandbox_exec_arguments_too_large")
    exe = argv[0]
    if (
        "/" in exe
        or "\\" in exe
        or not _EXECUTABLE_NAME.fullmatch(exe)
        or ".." in exe
        or exe in SANDBOX_FORBIDDEN_EXECUTABLES
    ):
        raise ValueError("sandbox_exec_executable_not_allowed")
    if check_allowlist:
        allowed = SANDBOX_ALLOWED_EXECUTABLES
        if extra_executables:
            extras = {
                name for name in extra_executables
                if isinstance(name, str) and _EXECUTABLE_NAME.fullmatch(name) and ".." not in name
                and name not in SANDBOX_FORBIDDEN_EXECUTABLES
            }
            if extras:
                allowed = allowed | extras
        if exe not in allowed:
            raise ValueError("sandbox_exec_executable_not_allowed")
    if exe in {"python", "python3"}:
        _validate_python_argv(argv[1:])
    elif exe in {"node", "npm", "npx"}:
        _validate_node_argv(exe, argv[1:])
    elif exe == "sh":
        _validate_sh_argv(argv[1:])
    return argv


class SandboxExec(_SandboxEnvironmentGuard):
    """Run one bounded allowlisted argv command directly inside the isolated development container (no host shell)."""

    argv: tuple[str, ...] = Field(min_length=1, max_length=32)
    service: ServiceKey | None = None
    working_dir: str = Field(default=".", max_length=256)
    timeout_seconds: int = Field(default=180, strict=True, ge=1, le=1800)

    @field_validator("working_dir")
    @classmethod
    def check_working_dir(cls, value: str) -> str:
        return "." if value == "." else workspace_path(value, allow_root=True)

    @field_validator("argv")
    @classmethod
    def check_argv(cls, values: tuple[str, ...], info: ValidationInfo) -> tuple[str, ...]:
        if isinstance(info.context, dict) and (
            "extra_executables" in info.context or info.context.get("enforce_allowlist")
        ):
            extra = info.context.get("extra_executables", ())
            return validate_sandbox_argv(values, extra_executables=extra, check_allowlist=True)
        # 静态入参校验先强制执行黑名单、路径穿越、危险语法及解释器规则；
        # 项目自定义 dev_environment.allowed_executables 由 Hub 网关与 Dev Runner 结合当前 cloudhelm.project.json 双重核验。
        return validate_sandbox_argv(values, check_allowlist=False)


_PYTHON_INLINE_FORBIDDEN_MODULES = frozenset({
    "subprocess", "socket", "ctypes", "pty", "fcntl", "signal", "multiprocessing",
    "urllib", "http", "ftplib", "smtplib", "telnetlib", "xmlrpc",
    "importlib", "runpy", "code", "builtins", "shutil", "webbrowser", "ssl", "asyncio",
})
_PYTHON_INLINE_FORBIDDEN_CALLS = frozenset({
    "__import__", "eval", "exec", "compile", "breakpoint", "input",
})
_PYTHON_INLINE_FORBIDDEN_ATTRS = frozenset({
    "system", "popen", "execv", "execve", "execl", "execle", "execlp", "execvp", "execvpe",
    "spawnl", "spawnle", "spawnv", "spawnve", "fork", "forkpty", "kill", "killpg",
    "remove", "unlink", "rmdir", "removedirs", "rmtree", "__subclasses__", "__globals__",
    "__builtins__", "__import__",
})
_PYTHON_INLINE_FORBIDDEN_PATH_PREFIXES = ("/run", "/etc", "/proc", "/var/run", "/root", "/home")
_NODE_FORBIDDEN_FLAGS = frozenset({
    "-e", "--eval", "-p", "--print", "-r", "--require", "--import",
    "-i", "--interactive", "--loader", "--experimental-loader",
})


def _validate_python_inline(snippet: str) -> None:
    try:
        tree = ast.parse(snippet, mode="exec")
    except SyntaxError:
        raise ValueError("sandbox_exec_python_inline_invalid") from None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _PYTHON_INLINE_FORBIDDEN_MODULES:
                    raise ValueError("sandbox_exec_python_inline_forbidden")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _PYTHON_INLINE_FORBIDDEN_MODULES:
                raise ValueError("sandbox_exec_python_inline_forbidden")
        elif isinstance(node, ast.Name) and node.id in _PYTHON_INLINE_FORBIDDEN_CALLS:
            raise ValueError("sandbox_exec_python_inline_forbidden")
        elif isinstance(node, ast.Attribute) and node.attr in _PYTHON_INLINE_FORBIDDEN_ATTRS:
            raise ValueError("sandbox_exec_python_inline_forbidden")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip().lower()
            if any(val.startswith(prefix) for prefix in _PYTHON_INLINE_FORBIDDEN_PATH_PREFIXES):
                raise ValueError("sandbox_exec_python_inline_forbidden")


def _validate_python_argv(args: tuple[str, ...]) -> None:
    if not args:
        raise ValueError("sandbox_exec_python_interactive_denied")
    first = args[0]
    if first == "-m":
        if len(args) < 2 or args[1] not in _PYTHON_ALLOWED_MODULES:
            raise ValueError("sandbox_exec_python_module_not_allowed")
        if args[1] == "pip" and (len(args) < 3 or args[2] not in _PYTHON_PIP_ALLOWED_SUBCOMMANDS):
            raise ValueError("sandbox_exec_pip_mutation_denied")
    elif first == "-c":
        if len(args) != 2:
            raise ValueError("sandbox_exec_python_inline_invalid")
        _validate_python_inline(args[1])
    elif first.startswith("-"):
        if first not in {"--version", "-V"}:
            raise ValueError("sandbox_exec_python_flag_not_allowed")
    else:
        workspace_path(first)


def _validate_node_argv(exe: str, args: tuple[str, ...]) -> None:
    if not args:
        raise ValueError("sandbox_exec_node_args_required")
    if exe == "node":
        first = args[0]
        if first in {"--version", "-v"} and len(args) == 1:
            return
        for item in args:
            lowered = item.lower()
            if lowered in _NODE_FORBIDDEN_FLAGS or lowered.startswith((
                "--eval=", "--print=", "--require=", "--import=", "--inspect", "--loader=", "--experimental-loader=",
            )):
                raise ValueError("sandbox_exec_node_flag_not_allowed")
        if first.startswith("-"):
            raise ValueError("sandbox_exec_node_flag_not_allowed")
        if not first.endswith((".js", ".mjs", ".cjs")):
            raise ValueError("sandbox_exec_node_script_required")
        workspace_path(first)
    elif exe == "npm":
        if args[0] not in {"run", "test", "ls", "list", "--version"}:
            raise ValueError("sandbox_exec_npm_subcommand_not_allowed")
    elif exe == "npx":
        if args[0] not in {"tsc", "vitest", "eslint", "vite", "jest", "prettier"}:
            raise ValueError("sandbox_exec_npx_tool_not_allowed")


def _validate_sh_argv(args: tuple[str, ...]) -> None:
    if not args:
        raise ValueError("sandbox_exec_sh_script_required")
    first = args[0]
    if first.startswith("-"):
        raise ValueError("sandbox_exec_sh_flag_not_allowed")
    workspace_path(first)


class ComposeValidate(Contract):
    """Validate a workspace Compose file or draft text against CloudHelm's safe subset with fix suggestions."""

    workspace_id: Identifier
    path: str | None = Field(default=None, max_length=256)
    source_text: str | None = Field(default=None, max_length=65536, repr=False)
    allow_build: bool = True
    expected_manifest_digest: Digest | None = None

    @field_validator("path")
    @classmethod
    def check_path(cls, value: str | None) -> str | None:
        return None if value is None else workspace_path(value)

    @model_validator(mode="after")
    def check_source(self) -> "ComposeValidate":
        if self.path is not None and self.source_text is not None:
            raise ValueError("compose_validate_source_conflict")
        if self.source_text is not None and len(self.source_text.encode("utf-8")) > 65536:
            raise ValueError("compose_validate_source_too_large")
        return self


class WorkspaceDependencyPlan(Contract):
    """Inspect declared dependency manifests and lockfiles to plan a controlled offline cache refresh."""

    workspace_id: Identifier
    expected_manifest_digest: Digest | None = None


WORKSPACE_SANDBOX_SCHEMAS = {
    "workspace.run_test": WorkspaceRunTest,
    "workspace.run_lint": WorkspaceRunLint,
    "workspace.http_probe": WorkspaceHttpProbe,
    "sandbox.exec": SandboxExec,
}

WORKSPACE_INSPECT_SCHEMAS = {
    "compose.validate": ComposeValidate,
    "workspace.dependency_plan": WorkspaceDependencyPlan,
}
