"""Validated contracts for bounded in-sandbox checks, HTTP probes, exec, Compose preflight and dependency planning."""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterable, Sequence
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.sandboxes.development import DevelopmentEnvironmentId
from packages.contracts.workspaces.git import workspace_path

MAX_SANDBOX_ARGV_LEN = 64
MAX_SANDBOX_ARGV_CHARS = 4096

_FILTER_EXPR = re.compile(r"^[A-Za-z0-9_ .:=/-]{1,96}$")
_HTTP_PATH = re.compile(r"^/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{0,511}$")
_HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_EXECUTABLE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PYTHON_MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_FORBIDDEN_HEADERS = {"host", "authorization", "cookie", "proxy-authorization", "x-forwarded-for", "x-real-ip"}
_FORBIDDEN_ENV_NAMES = frozenset({"LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT"})

SANDBOX_ALLOWED_EXECUTABLES = frozenset({
    # Python 生态
    "python", "python3", "pytest", "ruff", "mypy", "uv", "alembic",
    "flake8", "black", "pyright", "pip", "pip3", "coverage",
    # Node / JS / TS 生态
    "node", "npm", "npx", "pnpm", "yarn", "bun", "tsc", "tsx",
    "vitest", "jest", "playwright", "eslint", "prettier", "vite",
    # Go / Rust / JVM / 其他语言生态
    "go", "gofmt", "golangci-lint", "cargo", "rustc",
    "java", "javac", "mvn", "gradle", "make",
    "dotnet", "php", "composer", "ruby", "bundle",
    # 本地数据服务与客户端检查
    "sqlite3", "psql", "redis-cli",
    # 常规文件、文本与调试命令
    "ls", "cat", "head", "tail", "grep", "rg", "find", "wc", "diff",
    "sed", "awk", "jq", "sort", "uniq", "cut", "tr", "tee", "xargs",
    "mkdir", "cp", "mv", "rm", "touch", "echo", "printf", "pwd",
    "which", "stat", "file", "uname", "date", "timeout", "test", "[",
    "sh", "bash", "env",
})
SANDBOX_FORBIDDEN_EXECUTABLES = frozenset({
    "curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp",
    "rsync", "ftp", "telnet", "nmap", "tcpdump",
    "docker", "podman", "nerdctl", "kubectl",
    "sudo", "su", "doas", "mount", "umount", "chroot", "nsenter", "unshare",
    "iptables", "ip6tables", "nft", "modprobe", "systemctl", "service",
    "passwd", "chown", "chmod", "dd", "mkfs", "fdisk", "reboot", "shutdown", "poweroff",
})
SANDBOX_FORBIDDEN_ARG_PATTERNS = (
    "/var/run/docker",
    "docker.sock",
    "/run/cloudhelm-secrets",
    "/proc/1/",
    "/etc/shadow",
)
_FORBIDDEN_ABS_PATH_PREFIXES = (
    "/var/run/docker",
    "/run/cloudhelm-secrets",
    "/proc/1",
    "/etc/shadow",
    "/etc/sudoers",
)
_PIP_FORBIDDEN_SUBCOMMANDS = frozenset({"install", "uninstall", "download", "wheel"})
_PYTHON_SHORT_HARMLESS_FLAGS = frozenset("uBOsEIqvSP")
_PYTHON_INLINE_FORBIDDEN_MODULES = frozenset({
    "subprocess", "socket", "ctypes", "pty", "fcntl", "multiprocessing",
    "ftplib", "smtplib", "telnetlib", "xmlrpc", "runpy", "code", "builtins", "webbrowser",
})
_PYTHON_INLINE_FORBIDDEN_CALLS = frozenset({
    "__import__", "eval", "exec", "compile", "breakpoint", "input",
})
_PYTHON_INLINE_FORBIDDEN_ATTRS = frozenset({
    "system", "popen", "execv", "execve", "execl", "execle", "execlp", "execvp", "execvpe",
    "spawnl", "spawnle", "spawnv", "spawnve", "fork", "forkpty", "kill", "killpg",
    "__subclasses__", "__globals__", "__builtins__", "__import__",
})
_NODE_FORBIDDEN_FLAGS = frozenset({"-i", "--interactive"})
_NODE_SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
_NPM_ALLOWED_SUBCOMMANDS = frozenset({
    "run", "run-script", "test", "t", "ls", "list", "exec", "explain",
    "pkg", "query", "root", "prefix", "version", "--version", "-v",
})
_SHELL_WRAPPER_WORDS = frozenset({
    "!", "then", "do", "else", "elif", "exec", "command", "builtin",
    "time", "nohup", "nice", "env", "xargs", "timeout",
})


class SandboxCommandError(ValueError):
    """沙箱命令校验失败，携带稳定错误码和脱敏诊断明细。"""

    def __init__(self, code: str, *, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.details = dict(details) if details else {}
        hint = self.details.get("hint")
        message = f"{code}: {hint.strip()}" if isinstance(hint, str) and hint.strip() else code
        super().__init__(message)


class _SandboxEnvironmentGuard(Contract):
    workspace_id: Identifier
    environment_id: DevelopmentEnvironmentId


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


def _is_forbidden_abs_path(path: str) -> bool:
    norm = posixpath.normpath(path.replace("\\", "/")).lower()
    if "docker.sock" in norm:
        return True
    return any(norm == prefix or norm.startswith(prefix + "/") for prefix in _FORBIDDEN_ABS_PATH_PREFIXES)


def _check_sensitive_text(text: str, *, executable: str) -> None:
    lowered = text.lower()
    for marker in SANDBOX_FORBIDDEN_ARG_PATTERNS:
        if marker in lowered:
            raise SandboxCommandError(
                "sandbox_exec_forbidden_path_or_syntax",
                details={
                    "executable": executable,
                    "matched_pattern": marker,
                    "reason": "forbidden_sensitive_path",
                    "hint": f"命令中包含受保护路径 {marker}，沙箱禁止访问宿主机敏感文件或套接字。",
                },
            )
    if "/proc/1" in lowered and re.search(r"/proc/1(?:/|\b)", lowered):
        raise SandboxCommandError(
            "sandbox_exec_forbidden_path_or_syntax",
            details={
                "executable": executable,
                "matched_pattern": "/proc/1",
                "reason": "forbidden_sensitive_path",
                "hint": "沙箱禁止访问 /proc/1 宿主机或 init 进程信息。",
            },
        )
    if "/etc/sudoers" in lowered:
        raise SandboxCommandError(
            "sandbox_exec_forbidden_path_or_syntax",
            details={
                "executable": executable,
                "matched_pattern": "/etc/sudoers",
                "reason": "forbidden_sensitive_path",
                "hint": "沙箱禁止访问系统提权配置路径。",
            },
        )


def _check_path_token(raw_token: str, *, working_dir: str, executable: str) -> None:
    """允许工作区内的子目录相对路径（如 ../shared），仅拦截越出 /workspace 或指向敏感绝对路径的参数。"""
    candidate = raw_token.split("=", 1)[1] if ("=" in raw_token and raw_token.startswith("-")) else raw_token
    if not candidate:
        return
    normalized = candidate.replace("\\", "/")
    if normalized.startswith("/"):
        if _is_forbidden_abs_path(normalized):
            raise SandboxCommandError(
                "sandbox_exec_forbidden_path_or_syntax",
                details={
                    "executable": executable,
                    "rejected_argument": candidate[:160],
                    "reason": "forbidden_absolute_path",
                    "hint": "沙箱禁止访问宿主机敏感路径或系统提权路径。",
                },
            )
        if normalized.startswith("/workspace"):
            resolved = posixpath.normpath(normalized)
            if resolved != "/workspace" and not resolved.startswith("/workspace/"):
                raise SandboxCommandError(
                    "sandbox_exec_path_traversal_denied",
                    details={
                        "executable": executable,
                        "rejected_argument": candidate[:160],
                        "working_dir": working_dir,
                        "reason": "path_outside_workspace",
                        "hint": "路径不能通过 .. 越出 /workspace 根目录。",
                    },
                )
        return

    parts = normalized.split("/")
    if ".." not in parts:
        return
    base_parts = [] if working_dir in ("", ".") else [seg for seg in working_dir.strip("/").split("/") if seg]
    depth = len(base_parts)
    for seg in parts:
        if seg in ("", "."):
            continue
        if seg == "..":
            depth -= 1
            if depth < 0:
                raise SandboxCommandError(
                    "sandbox_exec_path_traversal_denied",
                    details={
                        "executable": executable,
                        "rejected_argument": candidate[:160],
                        "working_dir": working_dir,
                        "reason": "path_outside_workspace",
                        "hint": "相对路径不能越出工作区根目录；若需引用兄弟目录，请将 working_dir 设为子目录或从仓库根路径引用。",
                    },
                )
        else:
            depth += 1


def _validate_env_pair(key: str, value: str) -> None:
    if not isinstance(key, str) or not _ENV_NAME.fullmatch(key):
        raise SandboxCommandError(
            "sandbox_exec_env_invalid",
            details={
                "env_key": str(key)[:64],
                "reason": "invalid_env_name",
                "hint": "环境变量名必须匹配 [A-Za-z_][A-Za-z0-9_]{0,63}。",
            },
        )
    upper = key.upper()
    if upper in _FORBIDDEN_ENV_NAMES or upper.startswith("DYLD_"):
        raise SandboxCommandError(
            "sandbox_exec_env_forbidden",
            details={
                "env_key": key,
                "reason": "forbidden_env_name",
                "hint": f"环境变量 {key} 可能影响动态链接加载安全，沙箱禁止设置。",
            },
        )
    if not isinstance(value, str) or len(value) > 1024 or any(ch in "\x00\r\n" for ch in value):
        raise SandboxCommandError(
            "sandbox_exec_env_invalid",
            details={
                "env_key": key,
                "reason": "invalid_env_value",
                "hint": "环境变量值必须为不含换行与空字节的字符串，长度不超过 1024。",
            },
        )
    lowered = value.lower()
    if "secret://" in lowered or "/run/cloudhelm-secrets" in lowered:
        raise SandboxCommandError(
            "sandbox_exec_env_forbidden",
            details={
                "env_key": key,
                "reason": "secret_reference_forbidden",
                "hint": "开发沙箱环境变量禁止传入 secret:// 或密钥目录引用。",
            },
        )


def _check_workspace_script_path(
    path: str, *, working_dir: str, executable: str, allow_dir: bool = False
) -> None:
    _check_path_token(path, working_dir=working_dir, executable=executable)
    if path.startswith("/"):
        resolved = posixpath.normpath(path.replace("\\", "/"))
        if resolved != "/workspace" and not resolved.startswith("/workspace/"):
            raise SandboxCommandError(
                "sandbox_exec_path_traversal_denied",
                details={
                    "executable": executable,
                    "rejected_argument": path[:160],
                    "working_dir": working_dir,
                    "reason": "script_outside_workspace",
                    "hint": "脚本路径必须在工作区目录内。",
                },
            )
        return
    if ".." not in path.replace("\\", "/").split("/"):
        candidate = path
        if allow_dir:
            while candidate.startswith("./"):
                candidate = candidate[2:]
            candidate = candidate.rstrip("/")
            if candidate in ("", "."):
                return
        try:
            workspace_path(candidate)
        except ValueError:
            raise SandboxCommandError(
                "sandbox_exec_argument_invalid",
                details={
                    "executable": executable,
                    "rejected_argument": path[:160],
                    "reason": "invalid_script_path",
                    "hint": "请提供合法的工作区相对路径。" if allow_dir else "请提供合法的工作区相对脚本路径。",
                },
            ) from None


def _validate_python_inline(snippet: str, *, executable: str) -> None:
    _check_sensitive_text(snippet, executable=executable)
    try:
        tree = ast.parse(snippet, mode="exec")
    except SyntaxError as error:
        raise SandboxCommandError(
            "sandbox_exec_python_inline_invalid",
            details={
                "executable": executable,
                "reason": "syntax_error",
                "hint": f"python -c 代码存在语法错误：{error.msg}。",
            },
        ) from None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _PYTHON_INLINE_FORBIDDEN_MODULES:
                    raise SandboxCommandError(
                        "sandbox_exec_python_inline_forbidden",
                        details={
                            "executable": executable,
                            "rejected_module": root,
                            "reason": "forbidden_inline_module",
                            "hint": f"python -c 禁止直接导入 {root}，请改用测试脚本或允许的命令。",
                        },
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _PYTHON_INLINE_FORBIDDEN_MODULES:
                raise SandboxCommandError(
                    "sandbox_exec_python_inline_forbidden",
                    details={
                        "executable": executable,
                        "rejected_module": root,
                        "reason": "forbidden_inline_module",
                        "hint": f"python -c 禁止直接导入 {root}，请改用测试脚本或允许的命令。",
                    },
                )
        elif isinstance(node, ast.Name) and node.id in _PYTHON_INLINE_FORBIDDEN_CALLS:
            raise SandboxCommandError(
                "sandbox_exec_python_inline_forbidden",
                details={
                    "executable": executable,
                    "rejected_symbol": node.id,
                    "reason": "forbidden_inline_call",
                    "hint": f"python -c 禁止调用 {node.id}。",
                },
            )
        elif isinstance(node, ast.Attribute) and node.attr in _PYTHON_INLINE_FORBIDDEN_ATTRS:
            raise SandboxCommandError(
                "sandbox_exec_python_inline_forbidden",
                details={
                    "executable": executable,
                    "rejected_symbol": node.attr,
                    "reason": "forbidden_inline_attribute",
                    "hint": f"python -c 禁止访问属性 {node.attr}。",
                },
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if val.startswith("/") and _is_forbidden_abs_path(val):
                raise SandboxCommandError(
                    "sandbox_exec_python_inline_forbidden",
                    details={
                        "executable": executable,
                        "rejected_argument": val[:160],
                        "reason": "forbidden_sensitive_path",
                        "hint": "python -c 禁止访问宿主机敏感路径。",
                    },
                )
            _check_sensitive_text(val, executable=executable)


def _validate_pip_subcommand(exe: str, args: tuple[str, ...]) -> None:
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token in {"-V", "--version", "-h", "--help"}:
            return
        if token.startswith("-"):
            idx += 1
            continue
        if token.lower() in _PIP_FORBIDDEN_SUBCOMMANDS:
            raise SandboxCommandError(
                "sandbox_exec_pip_mutation_denied",
                details={
                    "executable": exe,
                    "rejected_argument": token,
                    "reason": "pip_mutation_forbidden",
                    "hint": "开发沙箱处于离线隔离模式，禁止执行 pip install/uninstall/download/wheel；可用 pip list/show/check 查看已装依赖。",
                },
            )
        return


def _validate_python_argv(exe: str, args: tuple[str, ...], *, working_dir: str) -> None:
    if not args:
        raise SandboxCommandError(
            "sandbox_exec_python_interactive_denied",
            details={
                "executable": exe,
                "reason": "interactive_denied",
                "hint": "请传入 -m 模块、-c 代码段或脚本路径，不能启动交互式 Python。",
            },
        )
    idx = 0
    saw_info_flag = False
    while idx < len(args):
        token = args[idx]
        if token in {"--version", "-V", "-h", "--help"}:
            saw_info_flag = True
            idx += 1
            continue
        if token in {"-W", "-X"}:
            if idx + 1 >= len(args):
                raise SandboxCommandError(
                    "sandbox_exec_argument_invalid",
                    details={"executable": exe, "rejected_argument": token, "reason": "missing_flag_value"},
                )
            idx += 2
            continue
        if token.startswith(("-W", "-X")) and len(token) > 2:
            idx += 1
            continue
        if token.startswith("-") and not token.startswith("--") and len(token) > 1 and set(token[1:]) <= _PYTHON_SHORT_HARMLESS_FLAGS:
            idx += 1
            continue
        break

    rest = args[idx:]
    if not rest:
        if saw_info_flag:
            return
        raise SandboxCommandError(
            "sandbox_exec_python_interactive_denied",
            details={
                "executable": exe,
                "reason": "interactive_denied",
                "hint": "请传入 -m 模块、-c 代码段或脚本路径，不能启动交互式 Python。",
            },
        )

    first = rest[0]
    if first == "-m":
        if len(rest) < 2 or not _PYTHON_MODULE_NAME.fullmatch(rest[1]):
            raise SandboxCommandError(
                "sandbox_exec_python_module_not_allowed",
                details={
                    "executable": exe,
                    "rejected_argument": rest[1] if len(rest) >= 2 else "",
                    "reason": "invalid_module_name",
                    "hint": "请提供合法的 Python 模块名，例如 python -m pytest 或 python -m unittest。",
                },
            )
        module_name = rest[1]
        if module_name == "pip" or module_name.startswith("pip."):
            _validate_pip_subcommand(exe, rest[2:])
        elif module_name == "ensurepip":
            raise SandboxCommandError(
                "sandbox_exec_pip_mutation_denied",
                details={
                    "executable": exe,
                    "rejected_argument": module_name,
                    "reason": "pip_mutation_forbidden",
                    "hint": "开发沙箱禁止通过 ensurepip 修改环境。",
                },
            )
        return
    if first == "-c":
        if len(rest) < 2:
            raise SandboxCommandError(
                "sandbox_exec_python_inline_invalid",
                details={"executable": exe, "reason": "missing_inline_code", "hint": "python -c 需要提供要执行的代码片段。"},
            )
        _validate_python_inline(rest[1], executable=exe)
        return
    if first.startswith("-"):
        raise SandboxCommandError(
            "sandbox_exec_python_flag_not_allowed",
            details={
                "executable": exe,
                "rejected_argument": first,
                "reason": "flag_not_allowed",
                "hint": f"不允许使用 Python 标志 {first}；可使用 -u/-B/-W/-X/-O/-s/-E/-I/-q/-v/-m/-c。",
            },
        )
    _check_workspace_script_path(first, working_dir=working_dir, executable=exe)


def _validate_node_argv(exe: str, args: tuple[str, ...], *, working_dir: str) -> None:
    if not args:
        raise SandboxCommandError(
            "sandbox_exec_node_args_required",
            details={"executable": exe, "reason": "args_required", "hint": f"{exe} 需要传入明确的子命令或脚本参数。"},
        )
    if exe == "node":
        if args[0] in {"--version", "-v", "-h", "--help"}:
            return
        idx = 0
        test_mode = False
        inline_mode = False
        saw_separator = False
        while idx < len(args):
            token = args[idx]
            lowered = token.lower()
            if lowered in _NODE_FORBIDDEN_FLAGS or lowered.startswith("--inspect"):
                raise SandboxCommandError(
                    "sandbox_exec_node_flag_not_allowed",
                    details={
                        "executable": exe,
                        "rejected_argument": token,
                        "reason": "flag_not_allowed",
                        "hint": f"沙箱禁止使用 node 调试/交互标志 {token}。",
                    },
                )
            if token in {"-e", "--eval", "-p", "--print"}:
                if idx + 1 >= len(args):
                    raise SandboxCommandError(
                        "sandbox_exec_argument_invalid",
                        details={"executable": exe, "rejected_argument": token, "reason": "missing_inline_code"},
                    )
                _check_sensitive_text(args[idx + 1], executable=exe)
                inline_mode = True
                idx += 2
                break
            if lowered.startswith(("--eval=", "--print=")):
                _check_sensitive_text(token.split("=", 1)[1], executable=exe)
                inline_mode = True
                idx += 1
                break
            if token == "--test" or token.startswith("--test-"):
                test_mode = True
                idx += 1
                continue
            if token in {"--check", "-c", "--experimental-strip-types", "--no-warnings", "--enable-source-maps"}:
                idx += 1
                continue
            if token.startswith(("--conditions=", "--env-file=", "--max-old-space-size=")):
                idx += 1
                continue
            if token == "--" and test_mode:
                saw_separator = True
                idx += 1
                break
            if token.startswith("-"):
                raise SandboxCommandError(
                    "sandbox_exec_node_flag_not_allowed",
                    details={
                        "executable": exe,
                        "rejected_argument": token,
                        "reason": "flag_not_allowed",
                        "hint": f"不允许使用 node 标志 {token}；支持 --test、--check、-e/-p 及常规运行脚本。",
                    },
                )
            break
        if inline_mode:
            return
        if test_mode:
            for target in args[idx:]:
                if not saw_separator and target == "--":
                    saw_separator = True
                    continue
                if not saw_separator and target.startswith("-"):
                    if target == "--test" or target.startswith("--test-"):
                        continue
                    raise SandboxCommandError(
                        "sandbox_exec_node_flag_not_allowed",
                        details={
                            "executable": exe,
                            "rejected_argument": target,
                            "reason": "flag_not_allowed",
                            "hint": f"不允许使用 node 标志 {target}；支持 --test、--test-* 及测试目标路径。",
                        },
                    )
                _check_workspace_script_path(target, working_dir=working_dir, executable=exe, allow_dir=True)
            return
        if idx >= len(args):
            raise SandboxCommandError(
                "sandbox_exec_node_script_required",
                details={"executable": exe, "reason": "script_required", "hint": "请指定脚本路径或使用 --test / -e。"},
            )
        script = args[idx]
        if not script.endswith(_NODE_SCRIPT_SUFFIXES):
            raise SandboxCommandError(
                "sandbox_exec_node_script_required",
                details={
                    "executable": exe,
                    "rejected_argument": script[:160],
                    "reason": "unsupported_script_extension",
                    "hint": "node 脚本需为 .js/.mjs/.cjs/.ts/.mts/.cts 文件，或配合 --test 使用。",
                },
            )
        _check_workspace_script_path(script, working_dir=working_dir, executable=exe)
        return

    if exe == "npm":
        sub = args[0]
        if sub not in _NPM_ALLOWED_SUBCOMMANDS:
            raise SandboxCommandError(
                "sandbox_exec_npm_subcommand_not_allowed",
                details={
                    "executable": exe,
                    "rejected_argument": sub,
                    "allowed_subcommands": sorted(_NPM_ALLOWED_SUBCOMMANDS),
                    "reason": "subcommand_not_allowed",
                    "hint": f"npm 不允许子命令 {sub}；支持 run、test、exec、ls 等只读/本地执行命令。",
                },
            )
        if sub == "exec":
            _validate_npx_tool(exe, args[1:])
        return

    if exe == "npx":
        _validate_npx_tool(exe, args)


def _validate_npx_tool(exe: str, args: tuple[str, ...]) -> None:
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token == "--":
            idx += 1
            break
        if token in {"-p", "--package", "-c", "--call"}:
            idx += 2
            continue
        if token.startswith("-"):
            idx += 1
            continue
        break
    if idx >= len(args):
        raise SandboxCommandError(
            "sandbox_exec_npx_tool_not_allowed",
            details={"executable": exe, "reason": "missing_tool_name", "hint": f"{exe} 需要指定要执行的工具名称。"},
        )
    tool_name = args[idx].rsplit("/", 1)[-1].split("@", 1)[0]
    if not tool_name or tool_name in SANDBOX_FORBIDDEN_EXECUTABLES:
        raise SandboxCommandError(
            "sandbox_exec_npx_tool_not_allowed",
            details={
                "executable": exe,
                "rejected_argument": args[idx][:128],
                "reason": "forbidden",
                "hint": f"禁止通过 {exe} 调用受限命令 {tool_name or args[idx]}。",
            },
        )


def _shell_command_words(script: str) -> list[str]:
    """轻量词法扫描 shell 脚本中的命令位词元（包括管道、&&、;、$(...) 与反引号内部）。"""
    words: list[str] = []
    tokens: list[tuple[str, bool]] = []  # (token, is_operator)
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(script)

    def _flush() -> None:
        if buf:
            tokens.append(("".join(buf), False))
            buf.clear()

    while i < n:
        ch = script[i]
        if escaped:
            buf.append(ch)
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            i += 1
            continue
        if in_single:
            if ch == "'":
                in_single = False
            else:
                buf.append(ch)
            i += 1
            continue
        if ch == "'":
            if not in_double:
                in_single = True
            else:
                buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = not in_double
            i += 1
            continue
        if ch == "$" and i + 1 < n and script[i + 1] == "(":
            _flush()
            tokens.append(("$(", True))
            i += 2
            continue
        if ch == "`":
            _flush()
            tokens.append(("`", True))
            i += 1
            continue
        if in_double:
            buf.append(ch)
            i += 1
            continue
        if ch in " \t\r":
            _flush()
            i += 1
            continue
        if ch == "\n":
            _flush()
            tokens.append(("\n", True))
            i += 1
            continue
        if ch in "|&;(){}":
            _flush()
            if ch in "|&" and i + 1 < n and script[i + 1] == ch:
                tokens.append((ch + ch, True))
                i += 2
            else:
                tokens.append((ch, True))
                i += 1
            continue
        buf.append(ch)
        i += 1
    _flush()

    expect_cmd = True
    wrapper_mode: str | None = None
    skip_next_arg = False
    for tok, is_op in tokens:
        if is_op:
            if tok in {"|", "||", "&&", ";", "&", "\n", "(", "{", "$(", "`"}:
                expect_cmd = True
                wrapper_mode = None
                skip_next_arg = False
            continue
        if not expect_cmd:
            continue
        if skip_next_arg:
            skip_next_arg = False
            continue
        if wrapper_mode == "timeout":
            if tok in {"-k", "--kill-after", "-s", "--signal"}:
                skip_next_arg = True
                continue
            if tok.startswith("-") or re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[smhd]?", tok):
                continue
            wrapper_mode = None
        elif wrapper_mode == "xargs":
            if tok in {"-n", "-L", "-P", "-I", "-d", "-E", "-s", "--max-args", "--max-procs", "--replace", "--delimiter"}:
                skip_next_arg = True
                continue
            if tok.startswith("-"):
                continue
            wrapper_mode = None
        if "=" in tok and not tok.startswith("=") and _ENV_NAME.fullmatch(tok.split("=", 1)[0]):
            continue
        base = tok.rsplit("/", 1)[-1]
        if base in _SHELL_WRAPPER_WORDS:
            if base in {"timeout", "xargs"}:
                wrapper_mode = base
            continue
        if tok.startswith("-"):
            continue
        words.append(base)
        expect_cmd = False
    return words


def _validate_shell_argv(exe: str, args: tuple[str, ...], *, working_dir: str) -> None:
    if not args:
        raise SandboxCommandError(
            "sandbox_exec_sh_script_required",
            details={"executable": exe, "reason": "script_required", "hint": f"{exe} 需要传入 -c 命令串或脚本路径，不能启动交互式 shell。"},
        )
    idx = 0
    inline_script: str | None = None
    while idx < len(args):
        token = args[idx]
        if token == "-o":
            if idx + 1 >= len(args) or args[idx + 1] not in {"pipefail", "errexit", "nounset"}:
                raise SandboxCommandError(
                    "sandbox_exec_sh_flag_not_allowed",
                    details={
                        "executable": exe,
                        "rejected_argument": token,
                        "reason": "flag_not_allowed",
                        "hint": f"{exe} -o 仅允许 pipefail、errexit 或 nounset。",
                    },
                )
            idx += 2
            continue
        if token.startswith("-") and not token.startswith("--") and len(token) > 1:
            chars = set(token[1:])
            if chars <= {"e", "u", "x", "c", "l"}:
                idx += 1
                if "c" in chars:
                    if idx >= len(args):
                        raise SandboxCommandError(
                            "sandbox_exec_sh_script_required",
                            details={"executable": exe, "reason": "missing_inline_script", "hint": f"{exe} -c 后必须提供命令字符串。"},
                        )
                    inline_script = args[idx]
                    break
                continue
            raise SandboxCommandError(
                "sandbox_exec_sh_flag_not_allowed",
                details={
                    "executable": exe,
                    "rejected_argument": token,
                    "reason": "flag_not_allowed",
                    "hint": f"{exe} 仅允许 -c/-e/-u/-x/-l/-o pipefail 标志。",
                },
            )
        break

    if inline_script is not None:
        _check_sensitive_text(inline_script, executable=exe)
        for word in _shell_command_words(inline_script):
            if word in SANDBOX_FORBIDDEN_EXECUTABLES:
                raise SandboxCommandError(
                    "sandbox_exec_executable_not_allowed",
                    details={
                        "executable": word,
                        "shell": exe,
                        "reason": "forbidden",
                        "hint": f"脚本中的命令 {word} 涉及提权、容器逃逸或网络外联，禁止在开发沙箱中运行。",
                    },
                )
        has_cd = bool(re.search(r"(?:^|[\s;|&(])cd\s+", inline_script))
        for raw_piece in re.findall(r"(?:^|[\s;|&(])((?:/|\.\./)[^\s;|&)'\"]+)", inline_script):
            if raw_piece.startswith("/") or not has_cd:
                _check_path_token(raw_piece, working_dir=working_dir, executable=exe)
        return

    if idx >= len(args):
        raise SandboxCommandError(
            "sandbox_exec_sh_script_required",
            details={"executable": exe, "reason": "script_required", "hint": f"{exe} 需要传入 -c 命令串或脚本路径。"},
        )
    _check_workspace_script_path(args[idx], working_dir=working_dir, executable=exe)


def _validate_env_argv(
    args: tuple[str, ...],
    *,
    extra_executables: Iterable[str],
    check_allowlist: bool,
    working_dir: str,
) -> None:
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token == "--":
            idx += 1
            break
        if token in {"-i", "--ignore-environment", "-0", "--null"}:
            idx += 1
            continue
        if token in {"-u", "--unset"}:
            idx += 2
            continue
        if token.startswith("--unset="):
            idx += 1
            continue
        if "=" in token and not token.startswith("-"):
            key, val = token.split("=", 1)
            _validate_env_pair(key, val)
            idx += 1
            continue
        if token.startswith("-"):
            raise SandboxCommandError(
                "sandbox_exec_argument_invalid",
                details={"executable": "env", "rejected_argument": token, "reason": "flag_not_allowed"},
            )
        break
    if idx < len(args):
        validate_sandbox_argv(
            args[idx:],
            extra_executables=extra_executables,
            check_allowlist=check_allowlist,
            working_dir=working_dir,
        )


def _validate_timeout_argv(
    args: tuple[str, ...],
    *,
    extra_executables: Iterable[str],
    check_allowlist: bool,
    working_dir: str,
) -> None:
    idx = 0
    while idx < len(args):
        token = args[idx]
        if token == "--":
            idx += 1
            break
        if token in {"-k", "--kill-after", "-s", "--signal"}:
            idx += 2
            continue
        if token.startswith(("--kill-after=", "--signal=", "--preserve-status", "--foreground", "-v", "--verbose")):
            idx += 1
            continue
        if token.startswith("-"):
            idx += 1
            continue
        break
    # 跳过时长参数
    if idx + 1 >= len(args):
        raise SandboxCommandError(
            "sandbox_exec_argument_invalid",
            details={"executable": "timeout", "reason": "command_required", "hint": "timeout 需要同时指定超时时长与目标命令。"},
        )
    validate_sandbox_argv(
        args[idx + 1:],
        extra_executables=extra_executables,
        check_allowlist=check_allowlist,
        working_dir=working_dir,
    )


def _validate_xargs_argv(args: tuple[str, ...]) -> None:
    idx = 0
    value_flags = {"-n", "-L", "-P", "-I", "-d", "-E", "-s", "--max-args", "--max-procs", "--replace", "--delimiter"}
    while idx < len(args):
        token = args[idx]
        if token == "--":
            idx += 1
            break
        if token in value_flags:
            idx += 2
            continue
        if token.startswith("-"):
            idx += 1
            continue
        break
    if idx < len(args):
        target = args[idx].rsplit("/", 1)[-1]
        if target in SANDBOX_FORBIDDEN_EXECUTABLES:
            raise SandboxCommandError(
                "sandbox_exec_executable_not_allowed",
                details={
                    "executable": target,
                    "reason": "forbidden",
                    "hint": f"禁止通过 xargs 调用受限命令 {target}。",
                },
            )


def validate_sandbox_argv(
    values: Sequence[str],
    *,
    extra_executables: Iterable[str] = (),
    check_allowlist: bool = True,
    working_dir: str = ".",
) -> tuple[str, ...]:
    """Validate sandbox exec argv against forbidden patterns and allowed/extra executables."""
    argv = tuple(values)
    if not argv or len(argv) > MAX_SANDBOX_ARGV_LEN:
        raise SandboxCommandError(
            "sandbox_exec_argument_invalid",
            details={
                "reason": "argv_length_invalid",
                "max_args": MAX_SANDBOX_ARGV_LEN,
                "hint": f"argv 必须包含 1 到 {MAX_SANDBOX_ARGV_LEN} 个非空参数。",
            },
        )
    exe = argv[0]
    total = 0
    is_inline_shell = exe in {"sh", "bash"}
    is_python = exe in {"python", "python3"}
    is_node = exe == "node"
    for idx, item in enumerate(argv):
        if not isinstance(item, str) or not item or any(ch in "\x00\r\n" for ch in item):
            raise SandboxCommandError(
                "sandbox_exec_argument_invalid",
                details={
                    "executable": exe if isinstance(exe, str) else "",
                    "arg_index": idx,
                    "reason": "invalid_argument_value",
                    "hint": "命令参数必须是非空字符串且不能包含换行或空字节。",
                },
            )
        total += len(item)
        _check_sensitive_text(item, executable=exe)
        skip_path_check = (
            (is_inline_shell and idx > 0 and argv[idx - 1].startswith("-") and "c" in argv[idx - 1])
            or (is_python and idx > 0 and argv[idx - 1] == "-c")
            or (is_node and idx > 0 and argv[idx - 1] in {"-e", "--eval", "-p", "--print"})
        )
        if not skip_path_check:
            _check_path_token(item, working_dir=working_dir, executable=exe)
    if total > MAX_SANDBOX_ARGV_CHARS:
        raise SandboxCommandError(
            "sandbox_exec_arguments_too_large",
            details={
                "executable": exe,
                "total_chars": total,
                "max_chars": MAX_SANDBOX_ARGV_CHARS,
                "reason": "arguments_too_large",
                "hint": f"命令总长度不能超过 {MAX_SANDBOX_ARGV_CHARS} 字符。",
            },
        )
    if "/" in exe or "\\" in exe or ".." in exe or (exe != "[" and not _EXECUTABLE_NAME.fullmatch(exe)):
        raise SandboxCommandError(
            "sandbox_exec_executable_not_allowed",
            details={
                "executable": exe[:64],
                "reason": "invalid_executable_name",
                "hint": "可执行命令必须使用不带路径分隔符的命令名（例如 pytest、node、bash）。",
            },
        )
    if exe in SANDBOX_FORBIDDEN_EXECUTABLES:
        raise SandboxCommandError(
            "sandbox_exec_executable_not_allowed",
            details={
                "executable": exe,
                "reason": "forbidden",
                "hint": f"命令 {exe} 涉及提权、容器逃逸或网络外联，禁止在开发沙箱中执行。",
            },
        )
    if check_allowlist:
        allowed = SANDBOX_ALLOWED_EXECUTABLES
        if extra_executables:
            extras = {
                name
                for name in extra_executables
                if isinstance(name, str)
                and _EXECUTABLE_NAME.fullmatch(name)
                and ".." not in name
                and name not in SANDBOX_FORBIDDEN_EXECUTABLES
            }
            if extras:
                allowed = allowed | extras
        if exe not in allowed:
            raise SandboxCommandError(
                "sandbox_exec_executable_not_allowed",
                details={
                    "executable": exe,
                    "reason": "not_in_allowlist",
                    "allowed_executables": sorted(allowed),
                    "hint": f"命令 {exe} 不在沙箱允许列表中；可改用内置命令或在 cloudhelm.project.json 的 dev_environment.allowed_executables 中补充。",
                },
            )

    if exe in {"python", "python3"}:
        _validate_python_argv(exe, argv[1:], working_dir=working_dir)
    elif exe in {"pip", "pip3"}:
        _validate_pip_subcommand(exe, argv[1:])
    elif exe in {"node", "npm", "npx"}:
        _validate_node_argv(exe, argv[1:], working_dir=working_dir)
    elif exe in {"sh", "bash"}:
        _validate_shell_argv(exe, argv[1:], working_dir=working_dir)
    elif exe == "env":
        _validate_env_argv(
            argv[1:],
            extra_executables=extra_executables,
            check_allowlist=check_allowlist,
            working_dir=working_dir,
        )
    elif exe == "timeout":
        _validate_timeout_argv(
            argv[1:],
            extra_executables=extra_executables,
            check_allowlist=check_allowlist,
            working_dir=working_dir,
        )
    elif exe == "xargs":
        _validate_xargs_argv(argv[1:])
    return argv


class SandboxExec(_SandboxEnvironmentGuard):
    """Run one bounded allowlisted argv command directly inside the isolated development container (no host shell)."""

    argv: tuple[str, ...] = Field(min_length=1, max_length=MAX_SANDBOX_ARGV_LEN)
    service: ServiceKey | None = None
    working_dir: str = Field(default=".", max_length=256)
    env: dict[str, str] = Field(default_factory=dict, max_length=16)
    timeout_seconds: int = Field(default=180, strict=True, ge=1, le=1800)

    @field_validator("working_dir")
    @classmethod
    def check_working_dir(cls, value: str) -> str:
        return "." if value == "." else workspace_path(value, allow_root=True)

    @field_validator("env")
    @classmethod
    def check_env(cls, values: dict[str, str]) -> dict[str, str]:
        for key, val in values.items():
            _validate_env_pair(key, val)
        return values

    @model_validator(mode="after")
    def check_argv_with_workdir(self, info: ValidationInfo) -> "SandboxExec":
        if isinstance(info.context, dict) and (
            "extra_executables" in info.context or info.context.get("enforce_allowlist")
        ):
            extra = info.context.get("extra_executables", ())
            validate_sandbox_argv(
                self.argv,
                extra_executables=extra,
                check_allowlist=True,
                working_dir=self.working_dir,
            )
            return self
        # 静态入参校验先拦截黑名单、敏感路径与解释器规则；自定义允许命令由 Hub 网关与 Dev Runner 结合项目描述符核验。
        validate_sandbox_argv(self.argv, check_allowlist=False, working_dir=self.working_dir)
        return self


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
