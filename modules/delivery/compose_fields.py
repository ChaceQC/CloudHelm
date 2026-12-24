"""Compose r3 运行字段、插值语法与参数槽校验辅助函数。"""

from __future__ import annotations

import hashlib
import math
import re
import shlex
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from packages.contracts.p1.compose_contracts import (
    ComposeConfigMount,
    ComposeConfigObject,
    ComposeDependsOn,
    ComposeLogging,
    ComposeParameterSlot,
    ComposeTmpfsMount,
    ComposeUlimit,
)


DURATION = re.compile(r"^[1-9][0-9]*(?:ns|us|ms|s|m|h)$")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
MEMORY_SIZE = re.compile(r"^([1-9][0-9]{0,11})(b|k|kb|kib|m|mb|mib|g|gb|gib)?$", re.IGNORECASE)
TMPFS_SIZE = re.compile(r"^([1-9][0-9]{0,11})(k|m|g)?$", re.IGNORECASE)
TMPFS_MODE = re.compile(r"^0?[0-7]{3,4}$")
LOG_SIZE = re.compile(r"^[1-9][0-9]{0,5}[kKmM]$")
USER_SPEC = re.compile(r"^[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?$")
DNS_OPT_ALLOWED = re.compile(
    r"^(?:timeout:[1-9][0-9]?|attempts:[1-9][0-9]?|ndots:[0-9]|single-request|single-request-reopen|use-vc|no-tld-query)$"
)
EXTRA_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+:(?:[A-Za-z0-9.:-]+)$")
ULIMIT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
STOP_SIGNALS = {"SIGTERM", "SIGINT", "SIGQUIT", "SIGHUP", "SIGUSR1", "SIGUSR2"}
INTEGER_TEXT = re.compile(r"^-?(?:0|[1-9][0-9]{0,18})$")
SECRET_MARKER_HINT = re.compile(r"(?:BEGIN\s+[A-Z0-9 ]*PRIVATE KEY|sk-[A-Za-z0-9_-]{20,})")

CONTROLLED_VAR_MARKER = re.compile(r"^\$\{([A-Z][A-Z0-9_]{0,63})\}$")
CONTROLLED_VAR_TOKEN = re.compile(r"\$\{([A-Z][A-Z0-9_]{0,63})(?::-([^}$]*))?\}")
INTERPOLATION = re.compile(r"\$(?:\$|\{|[A-Za-z_])")
SECRET_NAME = re.compile(r"(?:PASSWORD|TOKEN|SECRET|PRIVATE_KEY|API_KEY|CREDENTIAL)")
SECRET_NAME_EXEMPT = re.compile(
    r"_(?:EXPIRY|TTL|HEADER|LENGTH|TIMEOUT|PATH|ENABLED|MODE|TYPE|NAME|COUNT|LIMIT)"
)

_MEM_UNITS = {
    None: 1, "b": 1, "k": 1024, "kb": 1024, "kib": 1024,
    "m": 1024**2, "mb": 1024**2, "mib": 1024**2,
    "g": 1024**3, "gb": 1024**3, "gib": 1024**3,
}


def is_secret_env_name(name: str) -> bool:
    """判断环境变量名是否属于敏感凭据，豁免过期时间、长度、请求头、路径等常见配置项。"""
    return bool(SECRET_NAME.search(name)) and not bool(SECRET_NAME_EXEMPT.search(name))


def is_valid_env_interpolation(value: str) -> bool:
    """允许环境变量中的 `${VAR}`、`${VAR:-default}` 和字符串内复合插值，拒绝裸 `$VAR` 或其他语法。"""
    if not INTERPOLATION.search(value):
        return True
    remainder = CONTROLLED_VAR_TOKEN.sub("", value)
    return not bool(INTERPOLATION.search(remainder))


def extract_env_var_refs(value: str) -> list[tuple[str, str | None]]:
    """按出现顺序提取字符串内的 `(变量名, 默认值或 None)` 引用列表。"""
    return [(match.group(1), match.group(2)) for match in CONTROLLED_VAR_TOKEN.finditer(value)]


def _scalar_to_string(value: Any, path: str, fail) -> str:
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        if not math.isfinite(value):
            fail(path, "string_values_required")
        return str(value)
    if isinstance(value, str):
        return value
    fail(path, "string_values_required")
    return ""


def parse_environment(raw: Any, path: str, fail) -> dict[str, str]:
    """解析映射或列表形式的 environment，支持标量转字符串、空字符串值与 `- KEY` 简写。"""
    if raw is None:
        return {}
    result: dict[str, str] = {}
    if isinstance(raw, dict):
        if len(raw) > 128:
            fail(path, "environment_count_out_of_bounds")
        for key, value in raw.items():
            if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
                fail(path, "invalid_environment_name")
            converted = _scalar_to_string(value, f"{path}.{key}", fail)
            if not is_valid_env_interpolation(converted):
                fail(f"{path}.{key}", "interpolation_unsupported")
            result[key] = converted
        return result
    if isinstance(raw, list):
        if len(raw) > 128:
            fail(path, "environment_count_out_of_bounds")
        for index, item in enumerate(raw):
            item_path = f"{path}[{index}]"
            if not isinstance(item, str) or not item:
                fail(item_path, "nonempty_string_required")
            if "=" in item:
                key, val = item.split("=", 1)
                if not ENV_NAME.fullmatch(key):
                    fail(item_path, "invalid_environment_name")
                if not is_valid_env_interpolation(val):
                    fail(item_path, "interpolation_unsupported")
            else:
                key = item
                if not ENV_NAME.fullmatch(key):
                    fail(item_path, "invalid_environment_name")
                val = f"${{{key}}}"
            if key in result:
                fail(item_path, "duplicate_environment_name")
            result[key] = val
        return result
    fail(path, "object_required")
    return {}


def parse_command(raw: Any, path: str, fail, *, max_items: int = 64) -> tuple[str, ...]:
    """支持数组或字符串形式的 command/entrypoint，字符串按 shlex.split 拆分为参数列表。"""
    if isinstance(raw, str):
        try:
            items = shlex.split(raw)
        except ValueError:
            fail(path, "command_syntax_invalid")
            return ()
        if not 0 < len(items) <= max_items:
            fail(path, "command_count_out_of_bounds")
        return tuple(items)
    if not isinstance(raw, list):
        fail(path, "list_required")
        return ()
    if not 0 < len(raw) <= max_items:
        fail(path, "command_count_out_of_bounds")
    parsed: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item:
            fail(f"{path}[{index}]", "nonempty_string_required")
        parsed.append(item)
    return tuple(parsed)


def safe_container_path(raw: Any, path: str, fail) -> str:
    if not isinstance(raw, str) or not raw:
        fail(path, "nonempty_string_required")
    parsed = PurePosixPath(raw)
    if (
        not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9._/-]*", raw)
        or raw in {"/", "/var/run/docker.sock"}
        or ".." in parsed.parts
    ):
        fail(path, "unsafe_container_path")
    lowered = raw.lower()
    if "docker.sock" in lowered or "/var/run/docker" in lowered or "/run/cloudhelm-secrets" in lowered:
        fail(path, "docker_socket_unsupported")
    return raw


def parse_memory_bytes(raw: Any, path: str, fail, *, minimum: int = 4 * 1024**2, maximum: int = 64 * 1024**3) -> int:
    if type(raw) is int:
        value = raw
    elif isinstance(raw, str):
        match = MEMORY_SIZE.fullmatch(raw.strip())
        if not match:
            fail(path, "invalid_memory_limit")
        unit = match.group(2).lower() if match.group(2) else None
        value = int(match.group(1)) * _MEM_UNITS[unit]
    else:
        fail(path, "invalid_memory_limit")
    if not minimum <= value <= maximum:
        fail(path, "memory_limit_out_of_bounds")
    return value


def parse_cpus_millicores(raw: Any, path: str, fail) -> int:
    if type(raw) is bool or not isinstance(raw, (int, float, str)):
        fail(path, "invalid_cpu_limit")
    try:
        numeric = float(raw)
    except ValueError:
        fail(path, "invalid_cpu_limit")
    if not math.isfinite(numeric) or numeric <= 0 or numeric > 32:
        fail(path, "cpu_limit_out_of_bounds")
    millicores = round(numeric * 1000)
    if not 50 <= millicores <= 32000:
        fail(path, "cpu_limit_out_of_bounds")
    return millicores


def parse_pids_limit(raw: Any, path: str, fail) -> int:
    if type(raw) is not int or not 1 <= raw <= 65536:
        fail(path, "pids_limit_out_of_bounds")
    return raw


def parse_deploy_resources(raw: Any, path: str, fail) -> dict[str, int]:
    """解析 deploy.resources.limits 并映射到 mem_limit_bytes/cpus_millicores/pids_limit。"""
    if not isinstance(raw, dict):
        fail(path, "object_required")
    unknown = set(raw) - {"resources"}
    if unknown:
        fail(f"{path}.{sorted(unknown)[0]}", "unsupported_compose_feature")
    resources = raw.get("resources")
    if resources is None:
        return {}
    if not isinstance(resources, dict):
        fail(f"{path}.resources", "object_required")
    unknown_res = set(resources) - {"limits"}
    if unknown_res:
        fail(f"{path}.resources.{sorted(unknown_res)[0]}", "unsupported_compose_feature")
    limits = resources.get("limits")
    if limits is None:
        return {}
    if not isinstance(limits, dict):
        fail(f"{path}.resources.limits", "object_required")
    unknown_limits = set(limits) - {"memory", "cpus", "pids"}
    if unknown_limits:
        fail(f"{path}.resources.limits.{sorted(unknown_limits)[0]}", "unknown_compose_field")
    result: dict[str, int] = {}
    if "memory" in limits and limits["memory"] is not None:
        result["mem_limit_bytes"] = parse_memory_bytes(limits["memory"], f"{path}.resources.limits.memory", fail)
    if "cpus" in limits and limits["cpus"] is not None:
        result["cpus_millicores"] = parse_cpus_millicores(limits["cpus"], f"{path}.resources.limits.cpus", fail)
    if "pids" in limits and limits["pids"] is not None:
        result["pids_limit"] = parse_pids_limit(limits["pids"], f"{path}.resources.limits.pids", fail)
    return result


def _parse_tmpfs_mode(raw: Any, path: str, fail) -> str:
    if type(raw) is int:
        mode = f"{raw:04o}"
    elif isinstance(raw, str):
        mode = raw.strip()
    else:
        fail(path, "tmpfs_mode_invalid")
        return ""
    if not TMPFS_MODE.fullmatch(mode):
        fail(path, "tmpfs_mode_invalid")
    return mode


def parse_tmpfs(raw: Any, path: str, fail) -> tuple[ComposeTmpfsMount, ...]:
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list) or not 0 < len(items) <= 16:
        fail(path, "tmpfs_list_invalid")
    mounts: list[ComposeTmpfsMount] = []
    targets: set[str] = set()
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        mode: str | None = None
        if isinstance(item, str):
            parts = item.split(":", 1)
            target = safe_container_path(parts[0], item_path, fail)
            if len(parts) != 2 or not parts[1]:
                fail(item_path, "tmpfs_size_required")
            size_bytes = None
            for option in parts[1].split(","):
                opt = option.strip()
                if opt in {"rw", "nosuid", "nodev", "noexec"}:
                    continue
                if opt in {"exec", "suid", "dev"}:
                    fail(item_path, "tmpfs_unsafe_option")
                if opt.startswith("size="):
                    size_bytes = parse_memory_bytes(opt[5:], item_path, fail, minimum=65536, maximum=1024**3)
                    continue
                if opt.startswith("mode="):
                    mode = _parse_tmpfs_mode(opt[5:], item_path, fail)
                    continue
                fail(item_path, "tmpfs_option_unsupported")
            if size_bytes is None:
                fail(item_path, "tmpfs_size_required")
        elif isinstance(item, dict):
            unknown = set(item) - {"target", "size", "size_bytes", "mode"}
            if unknown:
                fail(f"{item_path}.{sorted(unknown)[0]}", "unknown_compose_field")
            target = safe_container_path(item.get("target"), f"{item_path}.target", fail)
            raw_size = item.get("size_bytes") if "size_bytes" in item else item.get("size")
            if raw_size is None:
                fail(f"{item_path}.size", "tmpfs_size_required")
            size_bytes = parse_memory_bytes(raw_size, f"{item_path}.size", fail, minimum=65536, maximum=1024**3)
            if "mode" in item and item["mode"] is not None:
                mode = _parse_tmpfs_mode(item["mode"], f"{item_path}.mode", fail)
        else:
            fail(item_path, "tmpfs_entry_invalid")
        if target in targets:
            fail(item_path, "duplicate_tmpfs_target")
        targets.add(target)
        mounts.append(ComposeTmpfsMount(target=target, size_bytes=size_bytes, mode=mode))
    return tuple(mounts)


def parse_depends_on(raw: Any, path: str, fail) -> dict[str, ComposeDependsOn]:
    result: dict[str, ComposeDependsOn] = {}
    if isinstance(raw, list):
        if len(raw) > 16:
            fail(path, "depends_on_count_out_of_bounds")
        for index, dep in enumerate(raw):
            if not isinstance(dep, str) or not NAME.fullmatch(dep):
                fail(f"{path}[{index}]", "invalid_service_name")
            if dep in result:
                fail(f"{path}[{index}]", "duplicate_depends_on")
            result[dep] = ComposeDependsOn(condition="service_started")
        return result
    if not isinstance(raw, dict) or len(raw) > 16:
        fail(path, "depends_on_invalid")
    for dep, spec in raw.items():
        if not isinstance(dep, str) or not NAME.fullmatch(dep):
            fail(f"{path}.{dep}", "invalid_service_name")
        if not isinstance(spec, dict):
            fail(f"{path}.{dep}", "object_required")
        unknown = set(spec) - {"condition"}
        if unknown:
            fail(f"{path}.{dep}.{sorted(unknown)[0]}", "unknown_compose_field")
        condition = spec.get("condition", "service_started")
        if condition not in {"service_started", "service_healthy", "service_completed_successfully"}:
            fail(f"{path}.{dep}.condition", "unsupported_depends_on_condition")
        result[dep] = ComposeDependsOn(condition=condition)
    return result


def parse_user(raw: Any, path: str, fail) -> str:
    """支持非 root 数字 UID[:GID] 或具名用户（如 node、nginx、app:app）。"""
    if type(raw) is int:
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        fail(path, "non_root_user_required")
        return ""
    if not text or len(text) > 128 or not USER_SPEC.fullmatch(text):
        fail(path, "non_root_user_required")
    for part in text.split(":"):
        if part.lower() == "root" or (part.isdigit() and int(part) == 0):
            fail(path, "non_root_user_required")
    return text


def parse_working_dir(raw: Any, path: str, fail) -> str:
    if not isinstance(raw, str) or not raw.startswith("/") or ".." in PurePosixPath(raw).parts:
        fail(path, "unsafe_working_dir")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]*", raw):
        fail(path, "unsafe_working_dir")
    return raw


def parse_expose(raw: Any, path: str, fail) -> tuple[int, ...]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 32:
        fail(path, "expose_list_invalid")
    ports: list[int] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        item_path = f"{path}[{index}]"
        if type(item) is int:
            port = item
        elif isinstance(item, str):
            text = item.strip()
            if "/" in text:
                port_part, proto = text.split("/", 1)
                if proto.lower() != "tcp":
                    fail(item_path, "only_tcp_ports_supported")
                text = port_part
            if not text.isdigit():
                fail(item_path, "port_number_required")
            port = int(text)
        else:
            fail(item_path, "port_number_required")
            continue
        if not 1 <= port <= 65535:
            fail(item_path, "port_bounds_invalid")
        if port in seen:
            fail(item_path, "duplicate_expose_port")
        seen.add(port)
        ports.append(port)
    return tuple(ports)


def parse_extra_hosts(raw: Any, path: str, fail) -> tuple[str, ...]:
    entries: list[str] = []
    if isinstance(raw, list):
        if not 1 <= len(raw) <= 32:
            fail(path, "extra_hosts_out_of_bounds")
        for index, item in enumerate(raw):
            item_path = f"{path}[{index}]"
            if not isinstance(item, str) or not item:
                fail(item_path, "invalid_extra_host")
            normalized = item.replace("=", ":", 1) if (":" not in item and "=" in item) else item
            if len(normalized) > 256 or not EXTRA_HOST_RE.fullmatch(normalized):
                fail(item_path, "invalid_extra_host")
            entries.append(normalized)
    elif isinstance(raw, dict):
        if not 1 <= len(raw) <= 32:
            fail(path, "extra_hosts_out_of_bounds")
        for host, addr in raw.items():
            if not isinstance(host, str) or not isinstance(addr, str):
                fail(f"{path}.{host}", "invalid_extra_host")
            normalized = f"{host}:{addr}"
            if len(normalized) > 256 or not EXTRA_HOST_RE.fullmatch(normalized):
                fail(f"{path}.{host}", "invalid_extra_host")
            entries.append(normalized)
    else:
        fail(path, "list_required")
    if len(set(entries)) != len(entries):
        fail(path, "duplicate_extra_host")
    return tuple(entries)


def parse_labels(raw: Any, path: str, fail) -> dict[str, str]:
    result: dict[str, str] = {}
    if isinstance(raw, dict):
        if len(raw) > 64:
            fail(path, "labels_count_out_of_bounds")
        for key, value in raw.items():
            if not isinstance(key, str) or not key or len(key) > 128:
                fail(path, "invalid_label")
            if key.startswith("cloudhelm."):
                fail(f"{path}.{key}", "cloudhelm_label_prefix_forbidden")
            converted = _scalar_to_string(value, f"{path}.{key}", fail)
            if len(converted) > 1024:
                fail(f"{path}.{key}", "invalid_label")
            result[key] = converted
        return result
    if isinstance(raw, list):
        if len(raw) > 64:
            fail(path, "labels_count_out_of_bounds")
        for index, item in enumerate(raw):
            item_path = f"{path}[{index}]"
            if not isinstance(item, str) or not item:
                fail(item_path, "invalid_label")
            key, _, val = item.partition("=")
            if not key or len(key) > 128 or len(val) > 1024:
                fail(item_path, "invalid_label")
            if key.startswith("cloudhelm."):
                fail(item_path, "cloudhelm_label_prefix_forbidden")
            if key in result:
                fail(item_path, "duplicate_label")
            result[key] = val
        return result
    fail(path, "object_required")
    return {}


def parse_ulimits(raw: Any, path: str, fail) -> dict[str, ComposeUlimit]:
    if not isinstance(raw, dict) or len(raw) > 16:
        fail(path, "ulimits_invalid")
    result: dict[str, ComposeUlimit] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not ULIMIT_NAME_RE.fullmatch(name):
            fail(f"{path}.{name}", "invalid_ulimit_name")
        item_path = f"{path}.{name}"
        if type(value) is int:
            if value < 0:
                fail(item_path, "ulimit_bounds_invalid")
            result[name] = ComposeUlimit(soft=value, hard=value)
        elif isinstance(value, dict):
            unknown = set(value) - {"soft", "hard"}
            if unknown:
                fail(f"{item_path}.{sorted(unknown)[0]}", "unknown_compose_field")
            soft, hard = value.get("soft"), value.get("hard")
            if type(soft) is not int or type(hard) is not int or soft < 0 or hard < 0 or soft > hard:
                fail(item_path, "ulimit_bounds_invalid")
            result[name] = ComposeUlimit(soft=soft, hard=hard)
        else:
            fail(item_path, "ulimit_bounds_invalid")
    return result


def parse_string_list(
    raw: Any,
    path: str,
    fail,
    *,
    max_items: int,
    pattern: re.Pattern[str] | None = None,
    code: str = "invalid_list_item",
) -> tuple[str, ...]:
    if not isinstance(raw, list) or not 0 < len(raw) <= max_items:
        fail(path, "list_out_of_bounds")
    items = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item:
            fail(f"{path}[{index}]", "nonempty_string_required")
        if pattern is not None and not pattern.fullmatch(item):
            fail(f"{path}[{index}]", code)
        items.append(item)
    return tuple(items)


def parse_logging(raw: Any, path: str, fail) -> ComposeLogging:
    if not isinstance(raw, dict):
        fail(path, "object_required")
    unknown = set(raw) - {"driver", "options"}
    if unknown:
        fail(f"{path}.{sorted(unknown)[0]}", "unknown_compose_field")
    if raw.get("driver", "json-file") != "json-file":
        fail(f"{path}.driver", "only_bounded_json_file_logging_supported")
    options = raw.get("options")
    if not isinstance(options, dict):
        fail(f"{path}.options", "logging_bounds_required")
    unknown_opts = set(options) - {"max-size", "max-file"}
    if unknown_opts:
        fail(f"{path}.options.{sorted(unknown_opts)[0]}", "unknown_compose_field")
    max_size = options.get("max-size")
    if not isinstance(max_size, str) or not LOG_SIZE.fullmatch(max_size):
        fail(f"{path}.options.max-size", "invalid_log_max_size")
    raw_files = options.get("max-file")
    if isinstance(raw_files, str) and raw_files.isdigit():
        max_file = int(raw_files)
    elif type(raw_files) is int:
        max_file = raw_files
    else:
        fail(f"{path}.options.max-file", "invalid_log_max_file")
    if not 1 <= max_file <= 10:
        fail(f"{path}.options.max-file", "invalid_log_max_file")
    return ComposeLogging(driver="json-file", max_size=max_size, max_file=max_file)


def parse_configs_section(raw: Any, fail) -> dict[str, ComposeConfigObject] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > 32:
        fail("$.configs", "configs_out_of_bounds")
    result: dict[str, ComposeConfigObject] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            fail(f"$.configs.{name}", "invalid_config_name")
        if not isinstance(value, dict):
            fail(f"$.configs.{name}", "object_required")
        if "file" in value or "external" in value:
            fail(f"$.configs.{name}", "external_or_host_file_config_unsupported")
        unknown = set(value) - {"content"}
        if unknown:
            fail(f"$.configs.{name}.{sorted(unknown)[0]}", "unknown_compose_field")
        content = value.get("content")
        if not isinstance(content, str):
            fail(f"$.configs.{name}.content", "inline_config_content_required")
        if "\x00" in content or SECRET_MARKER_HINT.search(content):
            fail(f"$.configs.{name}.content", "config_content_unsafe")
        encoded = content.encode("utf-8")
        if len(encoded) > 65536:
            fail(f"$.configs.{name}.content", "config_content_too_large")
        digest = "sha256:" + hashlib.sha256(encoded).hexdigest()
        result[name] = ComposeConfigObject(content_digest=digest, size_bytes=len(encoded), content_utf8=content)
    return result or None


def parse_service_configs(
    raw: Any,
    path: str,
    configs: dict[str, ComposeConfigObject] | None,
    fail,
) -> tuple[ComposeConfigMount, ...]:
    if not isinstance(raw, list) or not 0 < len(raw) <= 16:
        fail(path, "service_configs_invalid")
    known = configs or {}
    mounts, targets = [], set()
    for index, item in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(item, dict):
            fail(item_path, "object_required")
        unknown = set(item) - {"source", "target", "mode"}
        if unknown:
            fail(f"{item_path}.{sorted(unknown)[0]}", "unknown_compose_field")
        source = item.get("source")
        if not isinstance(source, str) or source not in known:
            fail(f"{item_path}.source", "undeclared_config_reference")
        target = safe_container_path(item.get("target"), f"{item_path}.target", fail)
        if target in targets:
            fail(f"{item_path}.target", "duplicate_config_target")
        targets.add(target)
        raw_mode = item.get("mode", "0444")
        mode = f"{raw_mode:04o}" if type(raw_mode) is int else raw_mode
        if mode not in {"0400", "0440", "0444"}:
            fail(f"{item_path}.mode", "readonly_config_mode_required")
        mounts.append(ComposeConfigMount(source=source, target=target, mode=mode))
    return tuple(mounts)


def validate_parameter_value(slot: ComposeParameterSlot, value: str, path: str, fail) -> None:
    if type(value) is not str:
        fail(path, "string_values_required")
    if "\x00" in value or "\r" in value or "\n" in value:
        fail(path, "parameter_value_control_chars_unsupported")
    if slot.kind == "enum":
        if not slot.allowed_values or value not in slot.allowed_values:
            fail(path, "parameter_value_outside_contract")
    elif slot.kind == "string":
        if slot.min_length is not None and len(value) < slot.min_length:
            fail(path, "parameter_value_too_short")
        if slot.max_length is not None and len(value) > slot.max_length:
            fail(path, "parameter_value_too_long")
        if slot.pattern is not None:
            try:
                if re.fullmatch(slot.pattern, value) is None:
                    fail(path, "parameter_value_pattern_mismatch")
            except re.error:
                fail(path, "parameter_pattern_invalid")
    elif slot.kind == "integer":
        if not INTEGER_TEXT.fullmatch(value):
            fail(path, "parameter_integer_required")
        parsed = int(value)
        if slot.min_value is not None and parsed < slot.min_value:
            fail(path, "parameter_integer_below_min")
        if slot.max_value is not None and parsed > slot.max_value:
            fail(path, "parameter_integer_above_max")
    elif slot.kind == "boolean":
        if value not in {"true", "false"}:
            fail(path, "parameter_boolean_required")
    elif slot.kind == "url":
        if len(value) > 2048 or any(ch.isspace() for ch in value):
            fail(path, "parameter_url_invalid")
        parsed = urlsplit(value)
        allowed_schemes = slot.allowed_schemes or ("http", "https")
        if parsed.scheme not in allowed_schemes or not parsed.netloc or parsed.username or parsed.password:
            fail(path, "parameter_url_invalid")
