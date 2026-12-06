"""Bounded parsing helpers for safe Compose r2 runtime fields and typed parameters."""

from __future__ import annotations

import hashlib
import re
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
)


DURATION = re.compile(r"^[1-9][0-9]*(?:ns|us|ms|s|m|h)$")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
MEMORY_SIZE = re.compile(r"^([1-9][0-9]{0,11})(b|k|kb|kib|m|mb|mib|g|gb|gib)?$", re.IGNORECASE)
TMPFS_SIZE = re.compile(r"^([1-9][0-9]{0,11})(k|m|g)?$", re.IGNORECASE)
LOG_SIZE = re.compile(r"^[1-9][0-9]{0,5}[kKmM]$")
USER_SPEC = re.compile(r"^([1-9][0-9]{0,9})(?::([1-9][0-9]{0,9}))?$")
DNS_OPT_ALLOWED = re.compile(r"^(?:timeout:[1-9][0-9]?|attempts:[1-9][0-9]?|ndots:[0-9]|single-request|single-request-reopen|use-vc|no-tld-query)$")
STOP_SIGNALS = {"SIGTERM", "SIGINT", "SIGQUIT", "SIGHUP", "SIGUSR1", "SIGUSR2"}
INTEGER_TEXT = re.compile(r"^-?(?:0|[1-9][0-9]{0,18})$")
SECRET_MARKER_HINT = re.compile(r"(?:BEGIN\s+[A-Z0-9 ]*PRIVATE KEY|sk-[A-Za-z0-9_-]{20,})")

_MEM_UNITS = {
    None: 1, "b": 1, "k": 1024, "kb": 1024, "kib": 1024,
    "m": 1024**2, "mb": 1024**2, "mib": 1024**2,
    "g": 1024**3, "gb": 1024**3, "gib": 1024**3,
}


def safe_container_path(raw: Any, path: str, fail) -> str:
    if not isinstance(raw, str) or not raw:
        fail(path, "nonempty_string_required")
    parsed = PurePosixPath(raw)
    if (not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9._/-]*", raw)
            or raw in {"/", "/var/run/docker.sock"} or ".." in parsed.parts):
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
    if numeric != numeric or numeric <= 0 or numeric > 32:
        fail(path, "cpu_limit_out_of_bounds")
    millicores = round(numeric * 1000)
    if not 50 <= millicores <= 32000:
        fail(path, "cpu_limit_out_of_bounds")
    return millicores


def parse_pids_limit(raw: Any, path: str, fail) -> int:
    if type(raw) is not int or not 1 <= raw <= 65536:
        fail(path, "pids_limit_out_of_bounds")
    return raw


def parse_tmpfs(raw: Any, path: str, fail) -> tuple[ComposeTmpfsMount, ...]:
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list) or not 0 < len(items) <= 16:
        fail(path, "tmpfs_list_invalid")
    mounts, targets = [], set()
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        if isinstance(item, str):
            parts = item.split(":", 1)
            target = safe_container_path(parts[0], item_path, fail)
            if len(parts) != 2 or not parts[1]:
                fail(item_path, "tmpfs_size_required")
            size_bytes = None
            for option in parts[1].split(","):
                opt = option.strip()
                if opt in {"rw", "nosuid", "nodev", "noexec"} or opt.startswith("mode="):
                    continue
                if opt in {"exec", "suid", "dev"}:
                    fail(item_path, "tmpfs_unsafe_option")
                if opt.startswith("size="):
                    size_bytes = parse_memory_bytes(opt[5:], item_path, fail, minimum=65536, maximum=1024**3)
                    continue
                fail(item_path, "tmpfs_option_unsupported")
            if size_bytes is None:
                fail(item_path, "tmpfs_size_required")
        elif isinstance(item, dict):
            unknown = set(item) - {"target", "size", "size_bytes"}
            if unknown:
                fail(f"{item_path}.{sorted(unknown)[0]}", "unknown_compose_field")
            target = safe_container_path(item.get("target"), f"{item_path}.target", fail)
            raw_size = item.get("size_bytes") if "size_bytes" in item else item.get("size")
            if raw_size is None:
                fail(f"{item_path}.size", "tmpfs_size_required")
            size_bytes = parse_memory_bytes(raw_size, f"{item_path}.size", fail, minimum=65536, maximum=1024**3)
        else:
            fail(item_path, "tmpfs_entry_invalid")
        if target in targets:
            fail(item_path, "duplicate_tmpfs_target")
        targets.add(target)
        mounts.append(ComposeTmpfsMount(target=target, size_bytes=size_bytes))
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
        if condition not in {"service_started", "service_healthy"}:
            fail(f"{path}.{dep}.condition", "unsupported_depends_on_condition")
        result[dep] = ComposeDependsOn(condition=condition)
    return result


def parse_user(raw: Any, path: str, fail) -> str:
    if not isinstance(raw, str) or not USER_SPEC.fullmatch(raw):
        fail(path, "non_root_numeric_user_required")
    return raw


def parse_working_dir(raw: Any, path: str, fail) -> str:
    if not isinstance(raw, str) or not raw.startswith("/") or ".." in PurePosixPath(raw).parts:
        fail(path, "unsafe_working_dir")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]*", raw):
        fail(path, "unsafe_working_dir")
    return raw


def parse_string_list(raw: Any, path: str, fail, *, max_items: int, pattern: re.Pattern[str] | None = None, code: str = "invalid_list_item") -> tuple[str, ...]:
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


def parse_service_configs(raw: Any, path: str, configs: dict[str, ComposeConfigObject] | None, fail) -> tuple[ComposeConfigMount, ...]:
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
