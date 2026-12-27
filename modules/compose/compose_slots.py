"""Compose 参数槽、密钥槽、托管配置文件槽与工作负载角色解析校验。"""

from __future__ import annotations

import re
from typing import Any

from modules.compose.compose_fields import (
    CONTROLLED_VAR_MARKER,
    ENV_NAME,
    INTERPOLATION,
    SLOT_NAME,
    duration_to_nanoseconds,
    extract_env_var_refs,
    is_secret_env_name,
    parse_configs_definitions,
    parse_service_config_entries,
    parse_service_env_files,
    parse_service_secrets,
    parse_top_level_secrets,
    safe_container_path,
    validate_parameter_value,
)
from modules.compose.compose_parse import (
    EXTENSION_FIELDS,
    _fail,
    _list,
    _mapping,
    _reject_dangerous_values,
    _reject_unknown,
    _string,
)
from packages.contracts.releases.compose import (
    COMPOSE_CONTRACT,
    ComposeEnvConfigFileSlot,
    ComposeParameterSlot,
    ComposeSecretSlot,
    ComposeService,
    ComposeWorkloadSpec,
)

_PARAMETER_SLOT_FIELDS = {
    "services", "target", "kind", "allowed_values", "pattern", "min_length",
    "max_length", "min_value", "max_value", "allowed_schemes", "default",
    "default_source", "purpose", "declaration_location",
}
_SECRET_SLOT_FIELDS = {
    "services", "kind", "target", "mode", "source_name", "purpose",
    "declaration_location", "service_locations",
}
_CONFIG_FILE_SLOT_FIELDS = {
    "services", "target", "mode", "required", "source_name", "purpose",
    "declaration_location", "service_locations",
}
_WORKLOAD_FIELDS = {
    "kind", "readiness_command", "heartbeat_file", "heartbeat_max_age_seconds",
    "drain_command", "drain_timeout_seconds", "handover_mode", "fail_on_drain_timeout",
}
_WORKLOAD_KINDS = {"http", "worker", "queue", "database", "init"}
_ENV_TARGET = re.compile(r"^environment\.([A-Z][A-Z0-9_]{0,63})$")
_EXACT_VAR_WITH_DEFAULT = re.compile(r"^\$\{([A-Z][A-Z0-9_]{0,63})(?::-([^}$]*))?\}$")


def _alloc_managed_slot_name(base: str, group: tuple[str, ...], taken: set[str], multi_group: bool) -> str:
    if not multi_group and base not in taken:
        return base
    suffix = group[0] if len(group) == 1 else f"{group[0]}-{len(group)}"
    candidate = f"{base}_{suffix}"
    if len(candidate) <= 63 and candidate not in taken:
        return candidate
    index = 2
    while True:
        prefix = base[: max(1, 62 - len(str(index)))]
        candidate = f"{prefix}_{index}"
        if candidate not in taken:
            return candidate
        index += 1


def _register_managed_file_slots(
    entries: list[tuple[str, str, str, str, str]],
    target_section: dict[str, Any],
    *,
    kind: str | None,
    conflict_code: str,
    fail,
) -> list[str]:
    """将原生 Compose secrets/configs 挂载按 (source, target, mode) 聚合为托管文件槽。"""
    if not entries:
        return []
    by_source: dict[str, dict[tuple[str, str], list[tuple[str, str]]]] = {}
    for source, svc, target, mode, location in entries:
        by_source.setdefault(source, {}).setdefault((target, mode), []).append((svc, location))
    taken = set(target_section)
    changes: list[str] = []
    for source, groups in by_source.items():
        multi_group = len(groups) > 1
        for (target, mode), usages in groups.items():
            svc_list = list(dict.fromkeys(svc for svc, _ in usages))
            locations = {svc: loc for svc, loc in usages}
            slot_name = _alloc_managed_slot_name(source, tuple(svc_list), taken, multi_group)
            if slot_name in target_section:
                fail(f"$.x-cloudhelm.{slot_name}", conflict_code)
            taken.add(slot_name)
            slot_payload: dict[str, Any] = {
                "services": svc_list,
                "target": target,
                "mode": mode,
                "source_name": source,
                "service_locations": locations,
            }
            if kind is not None:
                slot_payload["kind"] = kind
            else:
                slot_payload["required"] = True
            target_section[slot_name] = slot_payload
            changes.append(
                f"已将 Compose 文件来源 {source} 映射为托管只读文件槽位 {slot_name}（目标 {target}，权限 {mode}），不读取宿主机路径。"
            )
    return changes


def normalize_native_compose_slots(
    document: dict[str, Any],
    fail=_fail,
) -> tuple[dict[str, list[str]], list[str]]:
    """把顶层/服务级原生 secrets、外部 configs 与 env_file 转为托管声明与提示，绝不读宿主机文件。"""
    env_files_by_path: dict[str, list[str]] = {}
    changes: list[str] = []
    declared_secrets = parse_top_level_secrets(document.get("secrets"), fail)
    inline_configs, managed_configs = parse_configs_definitions(document.get("configs"), fail)
    services = document.get("services")
    if not isinstance(services, dict):
        return env_files_by_path, changes

    secret_entries: list[tuple[str, str, str, str, str]] = []
    config_entries: list[tuple[str, str, str, str, str]] = []
    for service_name, raw_service in services.items():
        if not isinstance(raw_service, dict):
            continue
        service_path = f"$.services.{service_name}"
        if "env_file" in raw_service and raw_service["env_file"] is not None:
            parsed_env_files = parse_service_env_files(raw_service["env_file"], f"{service_path}.env_file", fail)
            for rel_path in parsed_env_files:
                users = env_files_by_path.setdefault(rel_path, [])
                if service_name not in users:
                    users.append(service_name)
            raw_service.pop("env_file", None)
            changes.append(f"服务 {service_name} 引用了 env_file，已转为配置提示且不会加载本地文件。")
        elif "env_file" in raw_service:
            raw_service.pop("env_file", None)

        if "secrets" in raw_service and raw_service["secrets"] is not None:
            parsed_secrets = parse_service_secrets(
                raw_service["secrets"], f"{service_path}.secrets", declared_secrets, fail,
            )
            for item in parsed_secrets:
                secret_entries.append((
                    item["source"], service_name, item["target"], item["mode"],
                    f"services.{service_name}.secrets.{item['source']}",
                ))
            raw_service.pop("secrets", None)
        elif "secrets" in raw_service:
            raw_service.pop("secrets", None)

        if "configs" in raw_service and raw_service["configs"] is not None:
            inline_mounts, managed_mounts = parse_service_config_entries(
                raw_service["configs"], f"{service_path}.configs", inline_configs, managed_configs, fail,
            )
            for item in managed_mounts:
                config_entries.append((
                    item["source"], service_name, item["target"], item["mode"],
                    f"services.{service_name}.configs.{item['source']}",
                ))
            if inline_mounts:
                raw_service["configs"] = [
                    {"source": mount.source, "target": mount.target, "mode": mount.mode}
                    for mount in inline_mounts
                ]
            else:
                raw_service.pop("configs", None)

    document.pop("secrets", None)
    if "configs" in document:
        if inline_configs:
            document["configs"] = {
                name: {"content": obj.content_utf8} for name, obj in inline_configs.items()
            }
        else:
            document.pop("configs", None)

    if secret_entries or config_entries:
        raw_ext = document.get("x-cloudhelm")
        if raw_ext is None:
            raw_ext = {"contract": COMPOSE_CONTRACT}
            document["x-cloudhelm"] = raw_ext
        if isinstance(raw_ext, dict):
            if secret_entries:
                secret_refs = raw_ext.setdefault("secret_refs", {})
                if not isinstance(secret_refs, dict):
                    fail("$.x-cloudhelm.secret_refs", "object_required")
                changes.extend(_register_managed_file_slots(
                    secret_entries, secret_refs, kind="file", conflict_code="duplicate_secret_slot", fail=fail,
                ))
            if config_entries:
                config_files = raw_ext.setdefault("config_files", {})
                if not isinstance(config_files, dict):
                    fail("$.x-cloudhelm.config_files", "object_required")
                changes.extend(_register_managed_file_slots(
                    config_entries, config_files, kind=None, conflict_code="duplicate_config_file_slot", fail=fail,
                ))
    return env_files_by_path, changes


def _collect_env_var_usage(
    services: dict[str, ComposeService],
) -> tuple[
    dict[str, tuple[str, ...]],
    dict[tuple[str, str], list[tuple[str, bool, str | None]]],
]:
    """收集各环境变量槽在哪些服务中被引用，以及每个引用的 (环境变量名, 是否整值, 行内默认值)。"""
    by_var: dict[str, list[str]] = {}
    usages: dict[tuple[str, str], list[tuple[str, bool, str | None]]] = {}
    for service_name, spec in services.items():
        for env_key, value in spec.environment.items():
            exact_match = _EXACT_VAR_WITH_DEFAULT.fullmatch(value)
            for var_name, inline_default in extract_env_var_refs(value):
                users = by_var.setdefault(var_name, [])
                if service_name not in users:
                    users.append(service_name)
                is_exact = exact_match is not None and exact_match.group(1) == var_name
                usages.setdefault((service_name, var_name), []).append((env_key, is_exact, inline_default))
    return {var: tuple(names) for var, names in by_var.items()}, usages


def _parse_slot_services(
    slot: dict[str, Any],
    path: str,
    services: dict[str, ComposeService],
    *,
    auto_services: tuple[str, ...] | None,
    invalid_code: str,
) -> tuple[str, ...]:
    if "services" not in slot:
        if auto_services:
            return auto_services
        _fail(f"{path}.services", invalid_code)
    raw_services = _list(slot["services"], f"{path}.services")
    if not 1 <= len(raw_services) <= 16:
        _fail(f"{path}.services", invalid_code)
    parsed: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_services):
        name = _string(item, f"{path}.services[{index}]")
        if name not in services or name in seen:
            _fail(f"{path}.services", invalid_code)
        seen.add(name)
        parsed.append(name)
    return tuple(parsed)


def _infer_env_target(
    var_name: str,
    slot_services: tuple[str, ...],
    usages: dict[tuple[str, str], list[tuple[str, bool, str | None]]],
) -> str:
    exact_env_keys = {
        env_key
        for svc in slot_services
        for env_key, is_exact, _ in usages.get((svc, var_name), ())
        if is_exact
    }
    if len(exact_env_keys) == 1:
        return f"environment.{next(iter(exact_env_keys))}"
    return f"environment.{var_name}"


def _infer_inline_default(
    var_name: str,
    slot_services: tuple[str, ...],
    usages: dict[tuple[str, str], list[tuple[str, bool, str | None]]],
) -> str | None:
    found: list[str | None] = []
    for svc in slot_services:
        found.extend(default for _, _, default in usages.get((svc, var_name), ()))
    if not found or any(item is None for item in found):
        return None
    unique = set(found)
    return found[0] if len(unique) == 1 else None


def _parse_optional_text(slot: dict[str, Any], key: str, path: str, *, max_len: int = 256) -> str | None:
    if key not in slot or slot[key] is None:
        return None
    value = slot[key]
    if not isinstance(value, str) or len(value) > max_len or INTERPOLATION.search(value):
        _fail(f"{path}.{key}", "string_values_required")
    return value


def _parse_optional_service_locations(
    slot: dict[str, Any], path: str, services: tuple[str, ...],
) -> dict[str, str] | None:
    raw = slot.get("service_locations")
    if raw is None:
        return None
    mapping = _mapping(raw, f"{path}.service_locations")
    allowed = set(services)
    result: dict[str, str] = {}
    for svc, loc in mapping.items():
        if svc not in allowed or not isinstance(loc, str) or not loc or len(loc) > 256:
            _fail(f"{path}.service_locations", "string_values_required")
        result[svc] = loc
    return result or None


def _validate_parameter_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
    var_services: dict[str, tuple[str, ...]],
    var_usages: dict[tuple[str, str], list[tuple[str, bool, str | None]]],
) -> tuple[ComposeParameterSlot, bool]:
    path = f"$.x-cloudhelm.parameters.{name}"
    if not ENV_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, _PARAMETER_SLOT_FIELDS, path)
    slot_services = _parse_slot_services(
        slot, path, services, auto_services=var_services.get(name), invalid_code="parameter_slot_binding_invalid",
    )
    target_explicit = "target" in slot and slot["target"] is not None
    if target_explicit:
        target = slot["target"]
        if not isinstance(target, str) or not _ENV_TARGET.fullmatch(target):
            _fail(path, "parameter_slot_binding_invalid")
    else:
        target = _infer_env_target(name, slot_services, var_usages)
    kind = slot.get("kind", "enum")
    if kind not in {"enum", "string", "integer", "boolean", "url"}:
        _fail(f"{path}.kind", "parameter_slot_binding_invalid")
    kwargs: dict[str, Any] = {"services": slot_services, "target": target, "kind": kind}
    purpose = _parse_optional_text(slot, "purpose", path)
    if purpose is not None:
        kwargs["purpose"] = purpose
    declaration_location = _parse_optional_text(slot, "declaration_location", path)
    if declaration_location is not None:
        kwargs["declaration_location"] = declaration_location
    if "allowed_values" in slot:
        kwargs["allowed_values"] = tuple(
            _string(value, f"{path}.allowed_values")
            for value in _list(slot["allowed_values"], f"{path}.allowed_values")
        )
    if "pattern" in slot:
        pattern = _string(slot["pattern"], f"{path}.pattern")
        try:
            re.compile(pattern)
        except re.error:
            _fail(f"{path}.pattern", "parameter_pattern_invalid")
        kwargs["pattern"] = pattern
    for int_field in ("min_length", "max_length", "min_value", "max_value"):
        if int_field in slot:
            if type(slot[int_field]) is not int:
                _fail(f"{path}.{int_field}", "bounded_integer_required")
            kwargs[int_field] = slot[int_field]
    if "allowed_schemes" in slot:
        schemes = tuple(
            _string(item, f"{path}.allowed_schemes")
            for item in _list(slot["allowed_schemes"], f"{path}.allowed_schemes")
        )
        if any(item not in {"http", "https"} for item in schemes):
            _fail(f"{path}.allowed_schemes", "parameter_slot_binding_invalid")
        kwargs["allowed_schemes"] = schemes
    if "default" in slot and slot["default"] is not None:
        if is_secret_env_name(name):
            _fail(f"{path}.default", "secret_default_unsupported")
        raw_default = slot["default"]
        if not isinstance(raw_default, str) or INTERPOLATION.search(raw_default):
            _fail(f"{path}.default", "string_values_required")
        raw_source = slot.get("default_source", "declared")
        if raw_source not in {"declared", "compose_interpolation"}:
            _fail(f"{path}.default_source", "parameter_slot_binding_invalid")
        kwargs["default"] = raw_default
        kwargs["default_source"] = raw_source
    else:
        inferred = _infer_inline_default(name, slot_services, var_usages)
        if inferred is not None:
            if is_secret_env_name(name):
                _fail(f"{path}.default", "secret_default_unsupported")
            kwargs["default"] = inferred
            kwargs["default_source"] = "compose_interpolation"
    try:
        parsed = ComposeParameterSlot(**kwargs)
    except ValueError:
        _fail(path, "incomplete_parameter_contract")
    if parsed.default is not None:
        validate_parameter_value(parsed, parsed.default, f"{path}.default", _fail)
    return parsed, target_explicit


def _validate_secret_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
    var_services: dict[str, tuple[str, ...]],
    var_usages: dict[tuple[str, str], list[tuple[str, bool, str | None]]],
    *,
    section_key: str = "secret_refs",
    allow_infer_kind: bool = False,
) -> tuple[ComposeSecretSlot, bool]:
    path = f"$.x-cloudhelm.{section_key}.{name}"
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, _SECRET_SLOT_FIELDS, path)
    kind = slot.get("kind")
    if kind is None and allow_infer_kind:
        raw_target = slot.get("target")
        if isinstance(raw_target, str) and raw_target.startswith("/"):
            kind = "file"
        elif (isinstance(raw_target, str) and raw_target.startswith("environment.")) or name in var_services:
            kind = "env"
    if kind not in {"env", "file"}:
        _fail(f"{path}.kind", "secret_slot_kind_required")
    slot_services = _parse_slot_services(
        slot,
        path,
        services,
        auto_services=var_services.get(name) if kind == "env" else None,
        invalid_code="secret_slot_binding_invalid",
    )
    purpose = _parse_optional_text(slot, "purpose", path)
    source_name = _parse_optional_text(slot, "source_name", path, max_len=128)
    declaration_location = _parse_optional_text(slot, "declaration_location", path)
    service_locations = _parse_optional_service_locations(slot, path, slot_services)
    if kind == "env":
        if not ENV_NAME.fullmatch(name):
            _fail(path, "invalid_slot_name")
        if "mode" in slot:
            _fail(f"{path}.mode", "unknown_compose_field")
        target_explicit = "target" in slot and slot["target"] is not None
        if target_explicit:
            target = slot["target"]
            if not isinstance(target, str) or not _ENV_TARGET.fullmatch(target):
                _fail(path, "secret_slot_binding_invalid")
        else:
            target = _infer_env_target(name, slot_services, var_usages)
        return ComposeSecretSlot(
            services=slot_services, kind="env", target=target, source_name=source_name,
            purpose=purpose, declaration_location=declaration_location, service_locations=service_locations,
        ), target_explicit
    if not SLOT_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    target = safe_container_path(slot.get("target"), f"{path}.target", _fail)
    raw_mode = slot.get("mode", "0400")
    mode = f"{raw_mode:04o}" if type(raw_mode) is int else raw_mode
    if mode not in {"0400", "0440"}:
        _fail(f"{path}.mode", "readonly_secret_mode_required")
    return ComposeSecretSlot(
        services=slot_services, kind="file", target=target, mode=mode, source_name=source_name,
        purpose=purpose, declaration_location=declaration_location, service_locations=service_locations,
    ), True


def _validate_config_file_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
) -> ComposeEnvConfigFileSlot:
    path = f"$.x-cloudhelm.config_files.{name}"
    if not SLOT_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, _CONFIG_FILE_SLOT_FIELDS, path)
    slot_services = _parse_slot_services(
        slot, path, services, auto_services=None, invalid_code="config_file_slot_binding_invalid",
    )
    target = safe_container_path(slot.get("target"), f"{path}.target", _fail)
    raw_mode = slot.get("mode", "0444")
    mode = f"{raw_mode:04o}" if type(raw_mode) is int else raw_mode
    if mode not in {"0400", "0440", "0444"}:
        _fail(f"{path}.mode", "readonly_config_mode_required")
    required = slot.get("required", True)
    if type(required) is not bool:
        _fail(f"{path}.required", "boolean_required")
    purpose = _parse_optional_text(slot, "purpose", path)
    source_name = _parse_optional_text(slot, "source_name", path, max_len=128)
    declaration_location = _parse_optional_text(slot, "declaration_location", path)
    service_locations = _parse_optional_service_locations(slot, path, slot_services)
    return ComposeEnvConfigFileSlot(
        services=slot_services, target=target, mode=mode, required=required,
        source_name=source_name, purpose=purpose, declaration_location=declaration_location,
        service_locations=service_locations,
    )


def _has_valid_healthcheck(service: ComposeService) -> bool:
    check = service.healthcheck
    if check is None or check.disable or not check.test or check.test == ("NONE",):
        return False
    if check.test[0] in {"CMD", "CMD-SHELL"}:
        return len(check.test) >= 2 and bool(check.test[1].strip())
    return bool(check.test[0].strip())


def _parse_workload_command(raw: Any, path: str) -> tuple[str, ...]:
    items = _list(raw, path)
    if not 1 <= len(items) <= 32:
        _fail(path, "command_count_out_of_bounds")
    parsed: list[str] = []
    for index, item in enumerate(items):
        text = _string(item, f"{path}[{index}]")
        if "\x00" in text:
            _fail(f"{path}[{index}]", "command_syntax_invalid")
        parsed.append(text)
    return tuple(parsed)


def _validate_workload_entry(
    service_name: str,
    raw_spec: Any,
    services: dict[str, ComposeService],
) -> ComposeWorkloadSpec:
    path = f"$.x-cloudhelm.workloads.{service_name}"
    if service_name not in services:
        _fail(path, "compose_workload_service_not_found")
    item = _mapping(raw_spec, path)
    _reject_unknown(item, _WORKLOAD_FIELDS, path)
    _reject_dangerous_values(item, path)

    kind = item.get("kind", "http")
    if not isinstance(kind, str) or kind not in _WORKLOAD_KINDS:
        _fail(f"{path}.kind", "compose_workload_kind_invalid")

    kwargs: dict[str, Any] = {"kind": kind}
    if "readiness_command" in item and item["readiness_command"] is not None:
        kwargs["readiness_command"] = _parse_workload_command(
            item["readiness_command"], f"{path}.readiness_command",
        )
    if "heartbeat_file" in item and item["heartbeat_file"] is not None:
        kwargs["heartbeat_file"] = safe_container_path(
            item["heartbeat_file"], f"{path}.heartbeat_file", _fail,
        )
    if "heartbeat_max_age_seconds" in item and item["heartbeat_max_age_seconds"] is not None:
        age = item["heartbeat_max_age_seconds"]
        if type(age) is not int or not 5 <= age <= 600:
            _fail(f"{path}.heartbeat_max_age_seconds", "bounded_integer_required")
        kwargs["heartbeat_max_age_seconds"] = age
    if "drain_command" in item and item["drain_command"] is not None:
        kwargs["drain_command"] = _parse_workload_command(
            item["drain_command"], f"{path}.drain_command",
        )
    if "drain_timeout_seconds" in item and item["drain_timeout_seconds"] is not None:
        timeout = item["drain_timeout_seconds"]
        if type(timeout) is not int or not 5 <= timeout <= 300:
            _fail(f"{path}.drain_timeout_seconds", "bounded_integer_required")
        kwargs["drain_timeout_seconds"] = timeout
    if "handover_mode" in item and item["handover_mode"] is not None:
        if item["handover_mode"] != "stop_before_start":
            _fail(f"{path}.handover_mode", "compose_worker_handover_mode_invalid")
        kwargs["handover_mode"] = item["handover_mode"]
    if "fail_on_drain_timeout" in item and item["fail_on_drain_timeout"] is not None:
        if type(item["fail_on_drain_timeout"]) is not bool:
            _fail(f"{path}.fail_on_drain_timeout", "boolean_required")
        kwargs["fail_on_drain_timeout"] = item["fail_on_drain_timeout"]

    try:
        return ComposeWorkloadSpec(**kwargs)
    except ValueError:
        _fail(path, "compose_workload_invalid")
        raise AssertionError("unreachable")


def _apply_workload_rules(
    services: dict[str, ComposeService],
    workloads: dict[str, ComposeWorkloadSpec],
) -> dict[str, ComposeService]:
    """执行持久队列与非 HTTP Worker 编译规则，并补齐默认停机宽限期。"""
    if not workloads:
        return services
    updated = dict(services)
    for name, workload in workloads.items():
        service = updated[name]
        if workload.kind == "queue":
            if not any(not mount.read_only for mount in service.volumes):
                _fail(f"$.services.{name}.volumes", "compose_queue_persistence_required")
            if not _has_valid_healthcheck(service):
                _fail(f"$.services.{name}.healthcheck", "compose_queue_healthcheck_required")
            if service.stop_grace_period is None:
                updated[name] = service.model_copy(update={"stop_grace_period": "30s"})
        elif workload.kind == "worker":
            has_probe = (
                bool(workload.readiness_command)
                or _has_valid_healthcheck(service)
                or bool(workload.heartbeat_file)
            )
            if not has_probe:
                _fail(f"$.x-cloudhelm.workloads.{name}", "compose_worker_readiness_required")
            if service.stop_grace_period is None:
                updated[name] = service.model_copy(
                    update={"stop_grace_period": f"{workload.drain_timeout_seconds}s"},
                )
            elif duration_to_nanoseconds(service.stop_grace_period) < workload.drain_timeout_seconds * 1_000_000_000:
                _fail(f"$.services.{name}.stop_grace_period", "compose_worker_stop_grace_too_short")
    return updated


def _check_mount_conflicts(
    services: dict[str, ComposeService],
    secrets: dict[str, ComposeSecretSlot],
    config_files: dict[str, ComposeEnvConfigFileSlot],
) -> None:
    targets: dict[str, set[str]] = {name: set() for name in services}
    for service_name, spec in services.items():
        for mount in spec.volumes:
            if mount.target in targets[service_name]:
                _fail(f"$.services.{service_name}.volumes", "duplicate_mount_target")
            targets[service_name].add(mount.target)
        for mount in (spec.configs or ()):
            if mount.target in targets[service_name]:
                _fail(f"$.services.{service_name}.configs", "duplicate_mount_target")
            targets[service_name].add(mount.target)
    for name, slot in secrets.items():
        if slot.kind == "file":
            for service_name in slot.services:
                if slot.target in targets[service_name]:
                    _fail(f"$.x-cloudhelm.secret_refs.{name}.target", "duplicate_mount_target")
                targets[service_name].add(slot.target)
    for name, slot in config_files.items():
        for service_name in slot.services:
            if slot.target in targets[service_name]:
                _fail(f"$.x-cloudhelm.config_files.{name}.target", "duplicate_mount_target")
            targets[service_name].add(slot.target)


def _check_env_target_conflicts(
    parameters: dict[str, ComposeParameterSlot],
    env_secrets: dict[str, ComposeSecretSlot],
    explicit_param_targets: set[str],
    explicit_secret_targets: set[str],
    used_parameters: dict[tuple[str, str], set[str]],
    exact_param_bindings: dict[tuple[str, str], set[str]],
    used_secrets: dict[tuple[str, str], set[str]],
) -> None:
    """同一服务的同一环境变量不能被两个不同来源同时占用。"""
    claimed: dict[tuple[str, str], str] = {}

    def claim(service_name: str, env_key: str, owner: str) -> None:
        key = (service_name, env_key)
        previous = claimed.get(key)
        if previous is not None and previous != owner:
            _fail(f"$.services.{service_name}.environment.{env_key}", "duplicate_environment_target")
        claimed[key] = owner

    for name, slot in env_secrets.items():
        owner = f"secret:{name}"
        explicit_env = slot.target.removeprefix("environment.") if name in explicit_secret_targets else None
        for service_name in slot.services:
            if explicit_env is not None:
                claim(service_name, explicit_env, owner)
            for env_key in used_secrets.get((service_name, name), ()):
                claim(service_name, env_key, owner)

    for name, slot in parameters.items():
        owner = f"parameter:{name}"
        explicit_env = slot.target.removeprefix("environment.") if name in explicit_param_targets else None
        for service_name in slot.services:
            if explicit_env is not None:
                claim(service_name, explicit_env, owner)
            for env_key in exact_param_bindings.get((service_name, name), ()):
                claim(service_name, env_key, owner)
            for env_key in used_parameters.get((service_name, name), ()):
                existing = claimed.get((service_name, env_key))
                if existing is not None and existing.startswith("secret:"):
                    _fail(f"$.services.{service_name}.environment.{env_key}", "duplicate_environment_target")


def _check_and_resolve_marker_bindings(
    services: dict[str, ComposeService],
    parameters: dict[str, ComposeParameterSlot],
    secrets: dict[str, ComposeSecretSlot],
    *,
    explicit_param_targets: set[str],
    explicit_secret_targets: set[str],
) -> tuple[dict[str, ComposeService], dict[str, ComposeParameterSlot]]:
    """核对变量引用，允许声明槽名与容器环境变量名解耦，并把未声明的 `${VAR:-default}` 转为可追踪参数槽。"""
    env_secrets = {name: slot for name, slot in secrets.items() if slot.kind == "env"}
    used_parameters: dict[tuple[str, str], set[str]] = {}
    exact_param_bindings: dict[tuple[str, str], set[str]] = {}
    used_secrets: dict[tuple[str, str], set[str]] = {}
    inferred_defaults: dict[str, str] = {}
    inferred_services: dict[str, list[str]] = {}
    inferred_exact_keys: dict[str, set[str]] = {}

    for service_name, spec in services.items():
        for env_key, raw_value in spec.environment.items():
            env_path = f"$.services.{service_name}.environment.{env_key}"
            tokens = extract_env_var_refs(raw_value)
            exact = CONTROLLED_VAR_MARKER.fullmatch(raw_value)
            exact_with_default = _EXACT_VAR_WITH_DEFAULT.fullmatch(raw_value)
            is_exact_secret = bool(
                exact is not None
                and exact.group(1) in env_secrets
                and service_name in env_secrets[exact.group(1)].services
            )
            if is_secret_env_name(env_key) and not is_exact_secret:
                _fail(env_path, "secret_value_must_be_reference")
            if not tokens:
                continue

            for var_name, inline_default in tokens:
                if var_name in env_secrets:
                    if inline_default is not None:
                        _fail(env_path, "secret_default_unsupported")
                    if not (raw_value == f"${{{var_name}}}" and service_name in env_secrets[var_name].services):
                        _fail(env_path, "undeclared_controlled_variable")
                    if var_name in explicit_secret_targets and env_secrets[var_name].target != f"environment.{env_key}":
                        _fail(env_path, "secret_slot_binding_invalid")
                    used_secrets.setdefault((service_name, var_name), set()).add(env_key)
                elif var_name in parameters:
                    if service_name not in parameters[var_name].services:
                        _fail(env_path, "undeclared_controlled_variable")
                    if inline_default is not None:
                        if is_secret_env_name(var_name):
                            _fail(env_path, "secret_default_unsupported")
                        validate_parameter_value(parameters[var_name], inline_default, env_path, _fail)
                    used_parameters.setdefault((service_name, var_name), set()).add(env_key)
                    if exact_with_default is not None and exact_with_default.group(1) == var_name:
                        exact_param_bindings.setdefault((service_name, var_name), set()).add(env_key)
                elif inline_default is not None:
                    if is_secret_env_name(var_name):
                        _fail(env_path, "secret_value_must_be_reference")
                    if var_name in inferred_defaults and inferred_defaults[var_name] != inline_default:
                        _fail(env_path, "parameter_default_conflict")
                    inferred_defaults[var_name] = inline_default
                    svc_list = inferred_services.setdefault(var_name, [])
                    if service_name not in svc_list:
                        svc_list.append(service_name)
                    if exact_with_default is not None and exact_with_default.group(1) == var_name:
                        inferred_exact_keys.setdefault(var_name, set()).add(env_key)
                        exact_param_bindings.setdefault((service_name, var_name), set()).add(env_key)
                    used_parameters.setdefault((service_name, var_name), set()).add(env_key)
                else:
                    _fail(env_path, "undeclared_controlled_variable")

    merged_parameters = dict(parameters)
    for var_name, default_val in inferred_defaults.items():
        if var_name in secrets:
            _fail(f"$.x-cloudhelm.parameters.{var_name}", "parameter_secret_name_collision")
        svc_tuple = tuple(inferred_services[var_name])
        exact_keys = inferred_exact_keys.get(var_name, set())
        target = f"environment.{next(iter(exact_keys))}" if len(exact_keys) == 1 else f"environment.{var_name}"
        merged_parameters[var_name] = ComposeParameterSlot(
            services=svc_tuple,
            target=target,
            kind="string",
            default=default_val,
            default_source="compose_interpolation",
        )

    _check_env_target_conflicts(
        merged_parameters, env_secrets, explicit_param_targets, explicit_secret_targets,
        used_parameters, exact_param_bindings, used_secrets,
    )

    for name, slot in parameters.items():
        explicit_env = slot.target.removeprefix("environment.") if name in explicit_param_targets else None
        for service_name in slot.services:
            used_keys = used_parameters.get((service_name, name), set())
            if not used_keys or (explicit_env is not None and explicit_env not in used_keys):
                target_key = explicit_env or name
                _fail(f"$.services.{service_name}.environment.{target_key}", "parameter_marker_required")
    for name, slot in env_secrets.items():
        explicit_env = slot.target.removeprefix("environment.") if name in explicit_secret_targets else None
        for service_name in slot.services:
            used_keys = used_secrets.get((service_name, name), set())
            if not used_keys or (explicit_env is not None and explicit_env not in used_keys):
                target_key = explicit_env or name
                _fail(f"$.services.{service_name}.environment.{target_key}", "secret_marker_required")
    return services, merged_parameters


def _validate_slots(
    document: dict[str, Any],
    services: dict[str, ComposeService],
) -> tuple[
    dict[str, ComposeService],
    dict[str, ComposeParameterSlot],
    dict[str, ComposeSecretSlot],
    dict[str, ComposeEnvConfigFileSlot],
    dict[str, ComposeWorkloadSpec],
]:
    raw = document.get("x-cloudhelm")
    if raw is None:
        resolved, inferred_params = _check_and_resolve_marker_bindings(
            services, {}, {}, explicit_param_targets=set(), explicit_secret_targets=set(),
        )
        _check_mount_conflicts(resolved, {}, {})
        return resolved, inferred_params, {}, {}, {}
    extension = _mapping(raw, "$.x-cloudhelm")
    _reject_unknown(extension, EXTENSION_FIELDS, "$.x-cloudhelm")
    if extension.get("contract") != COMPOSE_CONTRACT:
        _fail("$.x-cloudhelm.contract", "compose_contract_revision_required")
    parameters = _mapping(extension.get("parameters", {}), "$.x-cloudhelm.parameters")
    secret_refs_raw = _mapping(extension.get("secret_refs", {}), "$.x-cloudhelm.secret_refs")
    secrets_alias_raw = _mapping(extension.get("secrets", {}), "$.x-cloudhelm.secrets")
    if set(secret_refs_raw) & set(secrets_alias_raw):
        _fail("$.x-cloudhelm.secrets", "duplicate_secret_slot")
    config_files = _mapping(extension.get("config_files", {}), "$.x-cloudhelm.config_files")
    raw_workloads = _mapping(extension.get("workloads", {}), "$.x-cloudhelm.workloads")
    all_secret_names = set(secret_refs_raw) | set(secrets_alias_raw)
    if set(parameters) & all_secret_names:
        _fail("$.x-cloudhelm", "parameter_secret_name_collision")
    var_services, var_usages = _collect_env_var_usage(services)
    parameter_slots: dict[str, ComposeParameterSlot] = {}
    explicit_param_targets: set[str] = set()
    for name, raw_slot in parameters.items():
        parsed_param, is_explicit = _validate_parameter_slot(name, raw_slot, services, var_services, var_usages)
        parameter_slots[name] = parsed_param
        if is_explicit:
            explicit_param_targets.add(name)
    secret_slots: dict[str, ComposeSecretSlot] = {}
    explicit_secret_targets: set[str] = set()
    for name, raw_slot in secret_refs_raw.items():
        parsed_secret, is_explicit = _validate_secret_slot(
            name, raw_slot, services, var_services, var_usages, section_key="secret_refs", allow_infer_kind=False,
        )
        secret_slots[name] = parsed_secret
        if is_explicit:
            explicit_secret_targets.add(name)
    for name, raw_slot in secrets_alias_raw.items():
        parsed_secret, is_explicit = _validate_secret_slot(
            name, raw_slot, services, var_services, var_usages, section_key="secrets", allow_infer_kind=True,
        )
        secret_slots[name] = parsed_secret
        if is_explicit:
            explicit_secret_targets.add(name)
    config_file_slots = {
        name: _validate_config_file_slot(name, raw_slot, services)
        for name, raw_slot in config_files.items()
    }
    workloads = {
        name: _validate_workload_entry(name, raw_spec, services)
        for name, raw_spec in raw_workloads.items()
    }
    resolved, merged_parameters = _check_and_resolve_marker_bindings(
        services,
        parameter_slots,
        secret_slots,
        explicit_param_targets=explicit_param_targets,
        explicit_secret_targets=explicit_secret_targets,
    )
    _check_mount_conflicts(resolved, secret_slots, config_file_slots)
    resolved = _apply_workload_rules(resolved, workloads)
    return resolved, merged_parameters, secret_slots, config_file_slots, workloads
