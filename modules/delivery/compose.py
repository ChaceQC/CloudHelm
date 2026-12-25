"""两阶段 Compose 解析与环境配置绑定。

只接收文本输入，不读取宿主机文件、dotenv、进程环境、Docker Socket 或密钥明文。
第一阶段将 Compose 源码解析为不可变的 Release 规格；
第二阶段只把已声明的参数槽、密钥引用和环境配置文件绑定到该规格。
"""

from __future__ import annotations

import hashlib
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath
from typing import Any

import rfc8785
import yaml
from yaml.nodes import MappingNode
from yaml.tokens import AliasToken, AnchorToken, TagToken

from modules.delivery.compose_fields import (
    CONTROLLED_VAR_MARKER,
    CONTROLLED_VAR_TOKEN,
    DNS_OPT_ALLOWED,
    DURATION,
    ENV_NAME,
    INTERPOLATION,
    NAME,
    SECRET_NAME,
    SECRET_NAME_EXEMPT,
    STOP_SIGNALS,
    extract_env_var_refs,
    is_secret_env_name,
    is_valid_env_interpolation,
    parse_command,
    parse_configs_section,
    parse_cpus_millicores,
    parse_depends_on,
    parse_deploy_resources,
    parse_environment,
    parse_expose,
    parse_extra_hosts,
    parse_labels,
    parse_logging,
    parse_memory_bytes,
    parse_pids_limit,
    parse_service_configs,
    parse_string_list,
    parse_tmpfs,
    parse_ulimits,
    parse_user,
    parse_working_dir,
    safe_container_path,
    validate_parameter_value,
)
from packages.contracts.p1.compose_contracts import (
    COMPOSE_CONTRACT,
    PARSER_REVISION,
    ComposeConfigObject,
    ComposeDeploymentPlan,
    ComposeEnvConfigFileMount,
    ComposeEnvConfigFileSlot,
    ComposeEnvironmentConfig,
    ComposeHealthcheck,
    ComposeNetwork,
    ComposeParameterSlot,
    ComposePort,
    ComposeReleaseSpec,
    ComposeSecretFileMount,
    ComposeSecretSlot,
    ComposeService,
    ComposeVolume,
    ComposeVolumeMount,
)


SECRET_REF = re.compile(r"^secret://[A-Za-z0-9._/-]+@v[0-9]+$")
SLOT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")

ROOT_FIELDS = {"name", "services", "networks", "volumes", "configs", "x-cloudhelm"}
SERVICE_FIELDS = {
    "image", "environment", "networks", "volumes", "ports", "expose", "command", "restart",
    "healthcheck", "depends_on", "read_only", "tmpfs", "mem_limit", "cpus", "pids_limit",
    "deploy", "shm_size", "user", "working_dir", "entrypoint", "dns_opt", "extra_hosts",
    "labels", "init", "ulimits", "stop_grace_period", "stop_signal", "configs", "logging",
}
EXTENSION_FIELDS = {"contract", "parameters", "secret_refs", "config_files"}
DENIED_FIELDS = {
    "include", "extends", "profiles", "build", "privileged", "devices", "network_mode",
    "env_file", "volumes_from", "secrets", "external_links", "pid", "ipc",
    "cap_add", "cap_drop", "security_opt",
}
_PARAMETER_SLOT_FIELDS = {
    "services", "target", "kind", "allowed_values", "pattern", "min_length",
    "max_length", "min_value", "max_value", "allowed_schemes", "default",
}


class ComposeParseError(ValueError):
    """返回稳定的错误码和字段路径，不回显输入值或密钥内容。"""

    def __init__(self, path: str, code: str, detail: str | None = None):
        self.path, self.code, self.detail = path, code, detail
        super().__init__(f"{path}: {code}" + (f" ({detail})" if detail else ""))


class _StrictLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ComposeParseError("$", "yaml_merge_unsupported")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ComposeParseError("$", "mapping_keys_must_be_strings")
            if key in result:
                raise ComposeParseError("$", "duplicate_yaml_key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()


def _text_digest(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _fail(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        _fail(path, "object_required")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        _fail(path, "list_required")
    return value


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(path, "nonempty_string_required")
    if INTERPOLATION.search(value):
        _fail(path, "interpolation_unsupported")
    return value


def _reject_unknown(value: dict[str, Any], allowed: set[str], path: str) -> None:
    for key in value:
        if key in DENIED_FIELDS:
            _fail(f"{path}.{key}", "unsupported_compose_feature")
        if key not in allowed:
            _fail(f"{path}.{key}", "unknown_compose_field")


def _reject_interpolation(value: Any, path: str = "$", *, allow_service_env_var: bool = False) -> None:
    if isinstance(value, str) and INTERPOLATION.search(value):
        if not (allow_service_env_var and is_valid_env_interpolation(value)):
            _fail(path, "interpolation_unsupported")
    if isinstance(value, dict):
        in_env = bool(re.fullmatch(r"\$\.services\.[^.]+\.environment", path))
        for key, child in value.items():
            _reject_interpolation(child, f"{path}.{key}", allow_service_env_var=in_env)
    elif isinstance(value, list):
        in_env = bool(re.fullmatch(r"\$\.services\.[^.]+\.environment", path))
        for index, child in enumerate(value):
            _reject_interpolation(child, f"{path}[{index}]", allow_service_env_var=in_env)


def _reject_dangerous_values(value: Any, path: str) -> None:
    if isinstance(value, str):
        lowered = value.lower()
        if "docker.sock" in lowered or "/var/run/docker" in lowered:
            _fail(path, "docker_socket_unsupported")
    elif isinstance(value, dict):
        for key, child in value.items():
            _reject_dangerous_values(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_dangerous_values(child, f"{path}[{index}]")


def _parse_yaml(source_text: str) -> dict[str, Any]:
    if not isinstance(source_text, str) or not source_text.strip():
        _fail("$", "compose_source_required")
    try:
        for token in yaml.scan(source_text):
            if isinstance(token, (AnchorToken, AliasToken)):
                _fail("$", "yaml_anchor_alias_unsupported")
            if isinstance(token, TagToken):
                _fail("$", "yaml_tag_unsupported")
        document = yaml.load(source_text, Loader=_StrictLoader)
    except ComposeParseError:
        raise
    except yaml.YAMLError:
        _fail("$", "invalid_yaml")
    if not isinstance(document, dict):
        _fail("$", "compose_document_mapping_required")
    _reject_interpolation(document)
    return document


def _validate_networks(raw: Any) -> dict[str, ComposeNetwork]:
    networks = _mapping({} if raw is None else raw, "$.networks")
    if len(networks) > 32:
        _fail("$.networks", "too_many_networks")
    result: dict[str, ComposeNetwork] = {}
    for name, value in networks.items():
        if not NAME.fullmatch(name):
            _fail(f"$.networks.{name}", "invalid_network_name")
        spec = _mapping({} if value is None else value, f"$.networks.{name}")
        _reject_unknown(spec, {"driver", "internal", "egress"}, f"$.networks.{name}")
        if spec.get("driver", "bridge") != "bridge":
            _fail(f"$.networks.{name}.driver", "only_bridge_networks_supported")
        has_egress = "egress" in spec and spec["egress"] is not None
        has_internal = "internal" in spec and spec["internal"] is not None
        if has_egress and spec["egress"] not in {"restricted", "allowed"}:
            _fail(f"$.networks.{name}.egress", "invalid_network_egress")
        if has_internal and type(spec["internal"]) is not bool:
            _fail(f"$.networks.{name}.internal", "boolean_required")
        if has_egress and has_internal:
            egress = spec["egress"]
            internal = spec["internal"]
            if internal != (egress == "restricted"):
                _fail(f"$.networks.{name}", "compose_network_egress_conflict")
        elif has_egress:
            egress = spec["egress"]
            internal = egress == "restricted"
        elif has_internal:
            internal = spec["internal"]
            egress = "restricted" if internal else "allowed"
        else:
            egress = "restricted"
            internal = True
        result[name] = ComposeNetwork(driver="bridge", egress=egress, internal=internal)
    return result


def _validate_volumes(raw: Any) -> dict[str, ComposeVolume]:
    volumes = _mapping({} if raw is None else raw, "$.volumes")
    if len(volumes) > 32:
        _fail("$.volumes", "too_many_volumes")
    result = {}
    for name, value in volumes.items():
        if not NAME.fullmatch(name):
            _fail(f"$.volumes.{name}", "invalid_volume_name")
        spec = _mapping({} if value is None else value, f"$.volumes.{name}")
        _reject_unknown(spec, {"driver"}, f"$.volumes.{name}")
        if spec.get("driver", "local") != "local":
            _fail(f"$.volumes.{name}", "only_managed_local_volumes_supported")
        result[name] = ComposeVolume()
    return result


def _validate_mount(raw: Any, path: str, volumes: dict[str, ComposeVolume]) -> ComposeVolumeMount:
    mount = _mapping(raw, path)
    _reject_unknown(mount, {"type", "source", "target", "read_only"}, path)
    if mount.get("type") != "volume":
        _fail(f"{path}.type", "bind_mount_or_device_unsupported")
    source = _string(mount.get("source"), f"{path}.source")
    if source not in volumes or "/" in source or "\\" in source:
        _fail(f"{path}.source", "external_volume_unsupported")
    target = _string(mount.get("target"), f"{path}.target")
    target_path = PurePosixPath(target)
    if (
        not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9._/-]*", target)
        or target in {"/", "/var/run/docker.sock"}
        or ".." in target_path.parts
    ):
        _fail(f"{path}.target", "unsafe_container_path")
    if "docker.sock" in target.lower() or "/var/run/docker" in target.lower():
        _fail(path, "docker_socket_unsupported")
    read_only = mount.get("read_only", False)
    if type(read_only) is not bool:
        _fail(f"{path}.read_only", "boolean_required")
    return ComposeVolumeMount(source=source, target=target, read_only=read_only)


def _parse_port(raw: Any, path: str) -> ComposePort:
    if isinstance(raw, str):
        text = raw
        if "/" in text:
            text, proto = text.rsplit("/", 1)
            if proto.lower() != "tcp":
                _fail(path, "only_tcp_ports_supported")
        parts = text.split(":")
        if len(parts) != 3 or parts[0] != "127.0.0.1":
            _fail(path, "loopback_port_required")
        host_ip, published, target = parts
        try:
            published_int, target_int = int(published), int(target)
        except ValueError:
            _fail(path, "port_number_required")
        try:
            return ComposePort(host_ip=host_ip, published=published_int, target=target_int)
        except ValueError:
            _fail(path, "port_bounds_invalid")
    spec = _mapping(raw, path)
    _reject_unknown(spec, {"host_ip", "published", "target", "protocol"}, path)
    if spec.get("host_ip") != "127.0.0.1":
        _fail(f"{path}.host_ip", "loopback_port_required")
    if spec.get("protocol", "tcp") != "tcp":
        _fail(f"{path}.protocol", "only_tcp_ports_supported")
    try:
        return ComposePort(host_ip="127.0.0.1", published=spec.get("published"), target=spec.get("target"))
    except ValueError:
        _fail(path, "port_bounds_invalid")


def _validate_healthcheck(raw: Any, path: str) -> ComposeHealthcheck:
    health = _mapping(raw, path)
    _reject_unknown(health, {"test", "interval", "timeout", "retries", "start_period", "disable"}, path)
    items = _list(health.get("test", ["NONE"] if health.get("disable") else None), f"{path}.test")
    if not 1 <= len(items) <= 32:
        _fail(f"{path}.test", "healthcheck_test_invalid")
    test = tuple(_string(item, f"{path}.test[{index}]") for index, item in enumerate(items))
    values: dict[str, Any] = {"test": test}
    for key in ("interval", "timeout", "start_period"):
        value = health.get(key)
        if value is not None and (not isinstance(value, str) or not DURATION.fullmatch(value)):
            _fail(f"{path}.{key}", "duration_required")
        values[key] = value
    retries = health.get("retries")
    if retries is not None and (type(retries) is not int or not 0 <= retries <= 100):
        _fail(f"{path}.retries", "bounded_integer_required")
    values["retries"] = retries
    disable = health.get("disable", False)
    if type(disable) is not bool:
        _fail(f"{path}.disable", "boolean_required")
    values["disable"] = disable
    return ComposeHealthcheck(**values)


def _collect_env_var_usage(
    services: dict[str, ComposeService],
) -> tuple[dict[str, tuple[str, ...]], dict[tuple[str, str], list[str | None]]]:
    """收集各环境变量槽在哪些服务中被 `${VAR}` 引用，以及各服务处的默认值声明。"""
    by_var: dict[str, list[str]] = {}
    defaults: dict[tuple[str, str], list[str | None]] = {}
    for service_name, spec in services.items():
        for value in spec.environment.values():
            for var_name, inline_default in extract_env_var_refs(value):
                users = by_var.setdefault(var_name, [])
                if service_name not in users:
                    users.append(service_name)
                defaults.setdefault((service_name, var_name), []).append(inline_default)
    return {var: tuple(names) for var, names in by_var.items()}, defaults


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


def _infer_inline_default(
    var_name: str,
    slot_services: tuple[str, ...],
    defaults: dict[tuple[str, str], list[str | None]],
) -> str | None:
    found: list[str | None] = []
    for svc in slot_services:
        found.extend(defaults.get((svc, var_name), ()))
    if not found or any(item is None for item in found):
        return None
    unique = set(found)
    return found[0] if len(unique) == 1 else None


def _validate_parameter_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
    var_services: dict[str, tuple[str, ...]],
    var_defaults: dict[tuple[str, str], list[str | None]],
) -> ComposeParameterSlot:
    path = f"$.x-cloudhelm.parameters.{name}"
    if not ENV_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, _PARAMETER_SLOT_FIELDS, path)
    slot_services = _parse_slot_services(
        slot, path, services, auto_services=var_services.get(name), invalid_code="parameter_slot_binding_invalid",
    )
    target = slot.get("target", f"environment.{name}")
    if target != f"environment.{name}":
        _fail(path, "parameter_slot_binding_invalid")
    kind = slot.get("kind", "enum")
    if kind not in {"enum", "string", "integer", "boolean", "url"}:
        _fail(f"{path}.kind", "parameter_slot_binding_invalid")
    kwargs: dict[str, Any] = {"services": slot_services, "target": target, "kind": kind}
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
    if "default" in slot:
        if is_secret_env_name(name):
            _fail(f"{path}.default", "secret_default_unsupported")
        raw_default = slot["default"]
        if not isinstance(raw_default, str) or INTERPOLATION.search(raw_default):
            _fail(f"{path}.default", "string_values_required")
        kwargs["default"] = raw_default
    else:
        inferred = _infer_inline_default(name, slot_services, var_defaults)
        if inferred is not None:
            if is_secret_env_name(name):
                _fail(f"{path}.default", "secret_default_unsupported")
            kwargs["default"] = inferred
    try:
        parsed = ComposeParameterSlot(**kwargs)
    except ValueError:
        _fail(path, "incomplete_parameter_contract")
    if parsed.default is not None:
        validate_parameter_value(parsed, parsed.default, f"{path}.default", _fail)
    return parsed


def _validate_secret_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
    var_services: dict[str, tuple[str, ...]],
) -> ComposeSecretSlot:
    path = f"$.x-cloudhelm.secret_refs.{name}"
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, {"services", "kind", "target", "mode"}, path)
    kind = slot.get("kind")
    if kind not in {"env", "file"}:
        _fail(f"{path}.kind", "secret_slot_kind_required")
    slot_services = _parse_slot_services(
        slot,
        path,
        services,
        auto_services=var_services.get(name) if kind == "env" else None,
        invalid_code="secret_slot_binding_invalid",
    )
    if kind == "env":
        if not ENV_NAME.fullmatch(name):
            _fail(path, "invalid_slot_name")
        if "mode" in slot:
            _fail(f"{path}.mode", "unknown_compose_field")
        target = slot.get("target", f"environment.{name}")
        if target != f"environment.{name}":
            _fail(path, "secret_slot_binding_invalid")
        return ComposeSecretSlot(services=slot_services, kind="env", target=target)
    if not SLOT_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    target = safe_container_path(slot.get("target"), f"{path}.target", _fail)
    raw_mode = slot.get("mode", "0400")
    mode = f"{raw_mode:04o}" if type(raw_mode) is int else raw_mode
    if mode not in {"0400", "0440"}:
        _fail(f"{path}.mode", "readonly_secret_mode_required")
    return ComposeSecretSlot(services=slot_services, kind="file", target=target, mode=mode)


def _validate_config_file_slot(
    name: str,
    raw_slot: Any,
    services: dict[str, ComposeService],
) -> ComposeEnvConfigFileSlot:
    path = f"$.x-cloudhelm.config_files.{name}"
    if not SLOT_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, {"services", "target", "mode", "required"}, path)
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
    return ComposeEnvConfigFileSlot(services=slot_services, target=target, mode=mode, required=required)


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


def _check_and_resolve_marker_bindings(
    services: dict[str, ComposeService],
    parameters: dict[str, ComposeParameterSlot],
    secrets: dict[str, ComposeSecretSlot],
) -> dict[str, ComposeService]:
    """核对全部变量引用，并把未声明但带静态默认值的 `${VAR:-default}` 在阶段一就地展开。"""
    env_secrets = {name: slot for name, slot in secrets.items() if slot.kind == "env"}
    resolved_services: dict[str, ComposeService] = {}
    used_parameters: dict[tuple[str, str], bool] = {}

    for service_name, spec in services.items():
        updated_env: dict[str, str] = {}
        changed = False
        for env_key, raw_value in spec.environment.items():
            env_path = f"$.services.{service_name}.environment.{env_key}"
            tokens = extract_env_var_refs(raw_value)
            exact = CONTROLLED_VAR_MARKER.fullmatch(raw_value)
            is_exact_secret = bool(
                exact
                and exact.group(1) == env_key
                and env_key in env_secrets
                and service_name in env_secrets[env_key].services
            )
            if is_secret_env_name(env_key) and not is_exact_secret:
                _fail(env_path, "secret_value_must_be_reference")
            if not tokens:
                updated_env[env_key] = raw_value
                continue

            def _replace(match: re.Match[str]) -> str:
                nonlocal changed
                var_name, inline_default = match.group(1), match.group(2)
                if var_name in env_secrets:
                    if inline_default is not None:
                        _fail(env_path, "secret_default_unsupported")
                    if not (
                        raw_value == f"${{{var_name}}}"
                        and env_key == var_name
                        and service_name in env_secrets[var_name].services
                    ):
                        _fail(env_path, "undeclared_controlled_variable")
                    return match.group(0)
                if var_name in parameters:
                    if service_name not in parameters[var_name].services:
                        _fail(env_path, "undeclared_controlled_variable")
                    if inline_default is not None:
                        if is_secret_env_name(var_name):
                            _fail(env_path, "secret_default_unsupported")
                        validate_parameter_value(parameters[var_name], inline_default, env_path, _fail)
                    used_parameters[(service_name, var_name)] = True
                    return match.group(0)
                if inline_default is not None:
                    if is_secret_env_name(var_name):
                        _fail(env_path, "secret_value_must_be_reference")
                    changed = True
                    return inline_default
                _fail(env_path, "undeclared_controlled_variable")
                return match.group(0)

            updated_env[env_key] = CONTROLLED_VAR_TOKEN.sub(_replace, raw_value)
        resolved_services[service_name] = (
            spec.model_copy(update={"environment": updated_env}) if changed else spec
        )

    for name, slot in parameters.items():
        for service_name in slot.services:
            if not used_parameters.get((service_name, name)):
                _fail(f"$.services.{service_name}.environment.{name}", "parameter_marker_required")
    for name, slot in env_secrets.items():
        for service_name in slot.services:
            if resolved_services[service_name].environment.get(name) != f"${{{name}}}":
                _fail(f"$.services.{service_name}.environment.{name}", "secret_marker_required")
    return resolved_services


def _validate_slots(
    document: dict[str, Any],
    services: dict[str, ComposeService],
) -> tuple[
    dict[str, ComposeService],
    dict[str, ComposeParameterSlot],
    dict[str, ComposeSecretSlot],
    dict[str, ComposeEnvConfigFileSlot],
]:
    raw = document.get("x-cloudhelm")
    if raw is None:
        resolved = _check_and_resolve_marker_bindings(services, {}, {})
        _check_mount_conflicts(resolved, {}, {})
        return resolved, {}, {}, {}
    extension = _mapping(raw, "$.x-cloudhelm")
    _reject_unknown(extension, EXTENSION_FIELDS, "$.x-cloudhelm")
    if extension.get("contract") != COMPOSE_CONTRACT:
        _fail("$.x-cloudhelm.contract", "compose_contract_revision_required")
    parameters = _mapping(extension.get("parameters", {}), "$.x-cloudhelm.parameters")
    secrets = _mapping(extension.get("secret_refs", {}), "$.x-cloudhelm.secret_refs")
    config_files = _mapping(extension.get("config_files", {}), "$.x-cloudhelm.config_files")
    if set(parameters) & set(secrets):
        _fail("$.x-cloudhelm", "parameter_secret_name_collision")
    var_services, var_defaults = _collect_env_var_usage(services)
    parameter_slots = {
        name: _validate_parameter_slot(name, raw_slot, services, var_services, var_defaults)
        for name, raw_slot in parameters.items()
    }
    secret_slots = {
        name: _validate_secret_slot(name, raw_slot, services, var_services)
        for name, raw_slot in secrets.items()
    }
    config_file_slots = {
        name: _validate_config_file_slot(name, raw_slot, services)
        for name, raw_slot in config_files.items()
    }
    resolved = _check_and_resolve_marker_bindings(services, parameter_slots, secret_slots)
    _check_mount_conflicts(resolved, secret_slots, config_file_slots)
    return resolved, parameter_slots, secret_slots, config_file_slots


def _merge_resource_limit(extras: dict[str, Any], key: str, value: int, path: str) -> None:
    if key in extras and extras[key] != value:
        _fail(path, "resource_limit_conflict")
    extras[key] = value


def _validate_services(
    raw: Any,
    networks: dict[str, ComposeNetwork],
    volumes: dict[str, ComposeVolume],
    configs: dict[str, ComposeConfigObject] | None,
) -> dict[str, ComposeService]:
    services = _mapping(raw, "$.services")
    if not services or len(services) > 16:
        _fail("$.services", "service_count_out_of_bounds")
    result: dict[str, ComposeService] = {}
    for name, raw_spec in services.items():
        if not NAME.fullmatch(name):
            _fail(f"$.services.{name}", "invalid_service_name")
        service_path = f"$.services.{name}"
        spec = _mapping(raw_spec, service_path)
        _reject_unknown(spec, SERVICE_FIELDS, service_path)
        _reject_dangerous_values(spec, service_path)
        image = _string(spec.get("image"), f"{service_path}.image")
        if "@sha256:" not in image or not re.fullmatch(r".+@sha256:[0-9a-f]{64}", image):
            _fail(f"{service_path}.image", "digest_pinned_image_required")
        environment = parse_environment(spec.get("environment"), f"{service_path}.environment", _fail)
        network_raw = spec.get("networks", [])
        if isinstance(network_raw, list):
            network_names = tuple(network_raw)
        else:
            network_mapping = _mapping(network_raw, f"{service_path}.networks")
            if any(value not in (None, {}) for value in network_mapping.values()):
                _fail(f"{service_path}.networks", "network_options_unsupported")
            network_names = tuple(network_mapping)
        if len(set(network_names)) != len(network_names):
            _fail(f"{service_path}.networks", "duplicate_network_reference")
        if any(not isinstance(item, str) or item not in networks for item in network_names):
            _fail(f"{service_path}.networks", "undeclared_network_reference")
        mount_raw = _list(spec.get("volumes", []), f"{service_path}.volumes")
        mounts = tuple(_validate_mount(item, f"{service_path}.volumes[{index}]", volumes) for index, item in enumerate(mount_raw))
        if len({mount.target for mount in mounts}) != len(mounts):
            _fail(f"{service_path}.volumes", "duplicate_mount_target")
        ports_raw = _list(spec.get("ports", []), f"{service_path}.ports")
        ports = tuple(_parse_port(item, f"{service_path}.ports[{index}]") for index, item in enumerate(ports_raw))
        if len({(port.published, port.target) for port in ports}) != len(ports):
            _fail(f"{service_path}.ports", "duplicate_port")
        command = parse_command(spec["command"], f"{service_path}.command", _fail) if spec.get("command") is not None else None
        restart = spec.get("restart", "no")
        if restart not in {"no", "always", "on-failure", "unless-stopped"}:
            _fail(f"{service_path}.restart", "unsupported_restart_policy")
        healthcheck = _validate_healthcheck(spec["healthcheck"], f"{service_path}.healthcheck") if "healthcheck" in spec else None
        extras: dict[str, Any] = {}
        if "expose" in spec and spec["expose"] is not None:
            extras["expose"] = parse_expose(spec["expose"], f"{service_path}.expose", _fail)
        if "depends_on" in spec:
            extras["depends_on"] = parse_depends_on(spec["depends_on"], f"{service_path}.depends_on", _fail)
        if "read_only" in spec:
            if type(spec["read_only"]) is not bool:
                _fail(f"{service_path}.read_only", "boolean_required")
            extras["read_only"] = spec["read_only"]
        if "tmpfs" in spec:
            extras["tmpfs"] = parse_tmpfs(spec["tmpfs"], f"{service_path}.tmpfs", _fail)
        if "mem_limit" in spec:
            extras["mem_limit_bytes"] = parse_memory_bytes(spec["mem_limit"], f"{service_path}.mem_limit", _fail)
        if "cpus" in spec:
            extras["cpus_millicores"] = parse_cpus_millicores(spec["cpus"], f"{service_path}.cpus", _fail)
        if "pids_limit" in spec:
            extras["pids_limit"] = parse_pids_limit(spec["pids_limit"], f"{service_path}.pids_limit", _fail)
        if "deploy" in spec and spec["deploy"] is not None:
            deploy_limits = parse_deploy_resources(spec["deploy"], f"{service_path}.deploy", _fail)
            for limit_key, limit_val in deploy_limits.items():
                _merge_resource_limit(extras, limit_key, limit_val, f"{service_path}.deploy.resources.limits")
        if "shm_size" in spec and spec["shm_size"] is not None:
            extras["shm_size_bytes"] = parse_memory_bytes(
                spec["shm_size"], f"{service_path}.shm_size", _fail, minimum=65536, maximum=16 * 1024**3,
            )
        if "user" in spec and spec["user"] is not None:
            extras["user"] = parse_user(spec["user"], f"{service_path}.user", _fail)
        if "working_dir" in spec:
            extras["working_dir"] = parse_working_dir(spec["working_dir"], f"{service_path}.working_dir", _fail)
        if "entrypoint" in spec and spec["entrypoint"] is not None:
            extras["entrypoint"] = parse_command(spec["entrypoint"], f"{service_path}.entrypoint", _fail)
        if "dns_opt" in spec:
            extras["dns_opt"] = parse_string_list(
                spec["dns_opt"], f"{service_path}.dns_opt", _fail,
                max_items=16, pattern=DNS_OPT_ALLOWED, code="unsupported_dns_opt",
            )
        if "extra_hosts" in spec and spec["extra_hosts"] is not None:
            extras["extra_hosts"] = parse_extra_hosts(spec["extra_hosts"], f"{service_path}.extra_hosts", _fail)
        if "labels" in spec and spec["labels"] is not None:
            extras["labels"] = parse_labels(spec["labels"], f"{service_path}.labels", _fail)
        if "init" in spec and spec["init"] is not None:
            if type(spec["init"]) is not bool:
                _fail(f"{service_path}.init", "boolean_required")
            extras["init"] = spec["init"]
        if "ulimits" in spec and spec["ulimits"] is not None:
            extras["ulimits"] = parse_ulimits(spec["ulimits"], f"{service_path}.ulimits", _fail)
        if "stop_grace_period" in spec:
            value = spec["stop_grace_period"]
            if not isinstance(value, str) or not DURATION.fullmatch(value):
                _fail(f"{service_path}.stop_grace_period", "duration_required")
            extras["stop_grace_period"] = value
        if "stop_signal" in spec:
            if spec["stop_signal"] not in STOP_SIGNALS:
                _fail(f"{service_path}.stop_signal", "unsupported_stop_signal")
            extras["stop_signal"] = spec["stop_signal"]
        if "configs" in spec:
            extras["configs"] = parse_service_configs(spec["configs"], f"{service_path}.configs", configs, _fail)
        if "logging" in spec:
            extras["logging"] = parse_logging(spec["logging"], f"{service_path}.logging", _fail)
        result[name] = ComposeService(
            image=image, environment=environment, networks=network_names, volumes=mounts,
            ports=ports, command=command, restart=restart, healthcheck=healthcheck, **extras,
        )
    service_start_order(result)
    return result


def service_start_order(services: dict[str, ComposeService]) -> tuple[str, ...]:
    """逐层启动服务，同一层按服务名排序。报错时按声明方向列出依赖环。"""
    graph = TopologicalSorter({name: service.depends_on or {} for name, service in services.items()})
    try:
        graph.prepare()
    except CycleError as error:
        cycle = error.args[1][::-1]
        raise ComposeParseError(
            f"$.services.{cycle[0]}.depends_on.{cycle[1]}",
            "dependency_cycle", " → ".join(cycle),
        ) from None
    for name, service in services.items():
        for dep, rule in (service.depends_on or {}).items():
            path = f"$.services.{name}.depends_on.{dep}"
            if dep not in services:
                _fail(path, "undeclared_depends_on_service")
            if rule.condition == "service_healthy":
                check = services[dep].healthcheck
                if (
                    not check or check.disable or len(check.test) < 2 or not check.test[1].strip()
                    or check.test[0] not in {"CMD", "CMD-SHELL"}
                ):
                    _fail(f"{path}.condition", "dependency_healthcheck_missing")
    order = []
    while graph.is_active():
        layer = sorted(graph.get_ready())
        order.extend(layer)
        graph.done(*layer)
    return tuple(order)


def parse_release_source(source_text: str) -> ComposeReleaseSpec:
    """第一阶段：把带固定镜像摘要的 Compose 文本解析成发布规格。"""
    document = _parse_yaml(source_text)
    _reject_unknown(document, ROOT_FIELDS, "$")
    project_name = _string(document.get("name"), "$.name")
    if not NAME.fullmatch(project_name):
        _fail("$.name", "invalid_project_name")
    networks = _validate_networks(document.get("networks", {}))
    volumes = _validate_volumes(document.get("volumes", {}))
    configs = parse_configs_section(document.get("configs"), _fail)
    raw_services = _validate_services(document.get("services"), networks, volumes, configs)
    services, parameters, secrets, config_files = _validate_slots(services=raw_services, document=document)
    payload: dict[str, Any] = {
        "contract": COMPOSE_CONTRACT,
        "parser_revision": PARSER_REVISION,
        "project_name": project_name,
        "source_digest": _text_digest(source_text),
        "services": {key: value.model_dump(mode="json") for key, value in services.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in volumes.items()},
        "parameter_contract": {key: value.model_dump(mode="json") for key, value in parameters.items()},
        "secret_reference_contract": {key: value.model_dump(mode="json") for key, value in secrets.items()},
        "config_file_contract": {key: value.model_dump(mode="json") for key, value in config_files.items()},
    }
    if configs is not None:
        payload["configs"] = {key: value.model_dump(mode="json") for key, value in configs.items()}
    release_digest = _digest(payload)
    return ComposeReleaseSpec(
        contract=COMPOSE_CONTRACT,
        parser_revision=PARSER_REVISION,
        release_id=f"release-{release_digest[-24:]}",
        release_digest=release_digest,
        project_name=project_name,
        source_digest=payload["source_digest"],
        services=services,
        networks=networks,
        volumes=volumes,
        configs=configs,
        parameter_contract=parameters,
        secret_reference_contract=secrets,
        config_file_contract=config_files,
    )


def _config_digest(config: ComposeEnvironmentConfig) -> str:
    return _digest(config.model_dump(mode="json"))


def _resolve_parameters(release: ComposeReleaseSpec, config: ComposeEnvironmentConfig) -> dict[str, str]:
    provided = dict(config.parameters)
    unknown = set(provided) - set(release.parameter_contract)
    if unknown:
        _fail("$.parameters", "parameter_set_mismatch")
    resolved: dict[str, str] = {}
    for name, slot in release.parameter_contract.items():
        if name in provided:
            value = provided[name]
        elif slot.default is not None:
            value = slot.default
        else:
            _fail("$.parameters", "parameter_set_mismatch")
        validate_parameter_value(slot, value, f"$.parameters.{name}", _fail)
        resolved[name] = value
    return resolved


def _render_services(
    release: ComposeReleaseSpec,
    resolved_parameters: dict[str, str],
    secret_refs: dict[str, str],
) -> dict[str, ComposeService]:
    env_secrets = {name: slot for name, slot in release.secret_reference_contract.items() if slot.kind == "env"}
    rendered: dict[str, ComposeService] = {}
    for service_name, service in release.services.items():
        environment: dict[str, str] = {}
        for env_key, raw_value in service.environment.items():
            if not CONTROLLED_VAR_TOKEN.search(raw_value):
                environment[env_key] = raw_value
                continue

            def _subst(match: re.Match[str]) -> str:
                var_name, inline_default = match.group(1), match.group(2)
                if var_name in release.parameter_contract and service_name in release.parameter_contract[var_name].services:
                    val = resolved_parameters[var_name]
                    return inline_default if (val == "" and inline_default is not None) else val
                if var_name in env_secrets and service_name in env_secrets[var_name].services:
                    return secret_refs[var_name]
                return match.group(0)

            environment[env_key] = CONTROLLED_VAR_TOKEN.sub(_subst, raw_value)
        rendered[service_name] = service.model_copy(deep=True, update={"environment": environment})
    return rendered


def _build_secret_file_mounts(
    release: ComposeReleaseSpec,
    secret_refs: dict[str, str],
) -> dict[str, tuple[ComposeSecretFileMount, ...]]:
    grouped: dict[str, list[ComposeSecretFileMount]] = {}
    for name in sorted(release.secret_reference_contract):
        slot = release.secret_reference_contract[name]
        if slot.kind != "file":
            continue
        for service_name in slot.services:
            grouped.setdefault(service_name, []).append(
                ComposeSecretFileMount(
                    slot=name,
                    secret_ref=secret_refs[name],
                    target=slot.target,
                    mode=slot.mode,
                )
            )
    return {service: tuple(items) for service, items in sorted(grouped.items())}


def _build_config_file_mounts(
    release: ComposeReleaseSpec,
    config: ComposeEnvironmentConfig,
) -> dict[str, tuple[ComposeEnvConfigFileMount, ...]]:
    unknown = set(config.config_files) - set(release.config_file_contract)
    if unknown:
        _fail("$.config_files", "config_file_set_mismatch")
    grouped: dict[str, list[ComposeEnvConfigFileMount]] = {}
    for name in sorted(release.config_file_contract):
        slot = release.config_file_contract[name]
        ref = config.config_files.get(name)
        if ref is None:
            if slot.required:
                _fail(f"$.config_files.{name}", "config_file_required")
            continue
        for service_name in slot.services:
            grouped.setdefault(service_name, []).append(
                ComposeEnvConfigFileMount(
                    slot=name,
                    file_version_id=ref.file_version_id,
                    content_sha256=ref.content_sha256,
                    target=slot.target,
                    mode=slot.mode,
                )
            )
    return {service: tuple(items) for service, items in sorted(grouped.items())}


def _plan_payload(plan: ComposeDeploymentPlan) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract": plan.contract,
        "parser_revision": plan.parser_revision,
        "release_id": plan.release_id,
        "release_digest": plan.release_digest,
        "config_revision_id": plan.config_revision_id,
        "config_digest": plan.config_digest,
        "services": {key: value.model_dump(mode="json") for key, value in plan.services.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in plan.networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in plan.volumes.items()},
        "secret_file_mounts": {
            service: [item.model_dump(mode="json") for item in items]
            for service, items in plan.secret_file_mounts.items()
        },
        "config_file_mounts": {
            service: [item.model_dump(mode="json") for item in items]
            for service, items in plan.config_file_mounts.items()
        },
    }
    if plan.configs is not None:
        payload["configs"] = {key: value.model_dump(mode="json") for key, value in plan.configs.items()}
    return payload


def bind_environment_config(
    release: ComposeReleaseSpec | dict[str, Any],
    config: ComposeEnvironmentConfig | dict[str, Any],
) -> ComposeDeploymentPlan:
    """第二阶段：只把声明的参数、密钥引用和环境配置文件绑定到 Release 规格。"""
    if isinstance(config, dict):
        for field in ("parameters", "secret_refs"):
            values = config.get(field, {})
            if not isinstance(values, dict) or any(type(value) is not str for value in values.values()):
                _fail(f"$.{field}", "string_values_required")
    try:
        release_model = release if isinstance(release, ComposeReleaseSpec) else ComposeReleaseSpec.model_validate(release)
        config_model = config if isinstance(config, ComposeEnvironmentConfig) else ComposeEnvironmentConfig.model_validate(config)
    except ValueError:
        _fail("$", "compose_contract_invalid")
    resolved_parameters = _resolve_parameters(release_model, config_model)
    secrets = set(release_model.secret_reference_contract)
    if set(config_model.secret_refs) != secrets:
        _fail("$.secret_refs", "secret_reference_set_mismatch")
    for name, value in config_model.secret_refs.items():
        if not SECRET_REF.fullmatch(value):
            _fail(f"$.secret_refs.{name}", "versioned_secret_reference_required")
    rendered = _render_services(release_model, resolved_parameters, config_model.secret_refs)
    secret_file_mounts = _build_secret_file_mounts(release_model, config_model.secret_refs)
    config_file_mounts = _build_config_file_mounts(release_model, config_model)
    config_digest = _config_digest(config_model)
    base: dict[str, Any] = {
        "contract": release_model.contract,
        "parser_revision": release_model.parser_revision,
        "release_id": release_model.release_id,
        "release_digest": release_model.release_digest,
        "config_revision_id": config_model.config_revision_id,
        "config_digest": config_digest,
        "services": {key: value.model_dump(mode="json") for key, value in rendered.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in release_model.networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in release_model.volumes.items()},
        "secret_file_mounts": {
            service: [item.model_dump(mode="json") for item in items]
            for service, items in secret_file_mounts.items()
        },
        "config_file_mounts": {
            service: [item.model_dump(mode="json") for item in items]
            for service, items in config_file_mounts.items()
        },
    }
    if release_model.configs is not None:
        base["configs"] = {key: value.model_dump(mode="json") for key, value in release_model.configs.items()}
    plan_digest = _digest(base)
    plan = ComposeDeploymentPlan(
        plan_id=f"plan-{plan_digest[-24:]}",
        plan_digest=plan_digest,
        **base,
    )
    validate_deployment_plan(plan, release_model)
    return plan


def _validate_rendered_env_value(
    service_name: str,
    env_key: str,
    original_value: str,
    actual_value: str,
    release_model: ComposeReleaseSpec,
    env_secrets: dict[str, ComposeSecretSlot],
    bound_secret_refs: dict[str, str],
) -> None:
    path = f"$.services.{service_name}.environment.{env_key}"
    # 节点会解析这个前缀。普通参数和常量不能借它向服务传递密钥。
    if actual_value.startswith("secret://") and (
        env_key not in env_secrets or service_name not in env_secrets[env_key].services
        or original_value != f"${{{env_key}}}"
    ):
        _fail(path, "secret_marker_required")
    matches = list(CONTROLLED_VAR_TOKEN.finditer(original_value))
    if not matches:
        if actual_value != original_value:
            _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")
        return
    if len(matches) == 1 and matches[0].span() == (0, len(original_value)):
        var_name = matches[0].group(1)
        if var_name in env_secrets and service_name in env_secrets[var_name].services:
            if not SECRET_REF.fullmatch(actual_value):
                _fail(path, "versioned_secret_reference_required")
            previous = bound_secret_refs.setdefault(var_name, actual_value)
            if previous != actual_value:
                _fail(path, "environment_change_outside_contract")
            return
        if var_name in release_model.parameter_contract and service_name in release_model.parameter_contract[var_name].services:
            validate_parameter_value(release_model.parameter_contract[var_name], actual_value, path, _fail)
            return
        _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")
    parts: list[str] = ["\\A"]
    cursor = 0
    token_vars: list[str] = []
    for match in matches:
        parts.append(re.escape(original_value[cursor : match.start()]))
        var_name = match.group(1)
        if var_name not in release_model.parameter_contract or service_name not in release_model.parameter_contract[var_name].services:
            _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")
        parts.append("(.*)")
        token_vars.append(var_name)
        cursor = match.end()
    parts.append(re.escape(original_value[cursor:]))
    parts.append("\\Z")
    matched = re.match("".join(parts), actual_value, flags=re.DOTALL)
    if matched is None:
        _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")
    for idx, var_name in enumerate(token_vars, start=1):
        validate_parameter_value(release_model.parameter_contract[var_name], matched.group(idx), path, _fail)


def validate_deployment_plan(
    plan: ComposeDeploymentPlan | dict[str, Any],
    release: ComposeReleaseSpec | dict[str, Any],
) -> None:
    """检查部署计划只改动了已声明的环境槽位，没有改写服务拓扑和基础运行规格。"""
    try:
        plan_model = plan if isinstance(plan, ComposeDeploymentPlan) else ComposeDeploymentPlan.model_validate(plan)
        release_model = release if isinstance(release, ComposeReleaseSpec) else ComposeReleaseSpec.model_validate(release)
    except ValueError:
        _fail("$", "compose_contract_invalid")
    if (
        plan_model.release_id != release_model.release_id
        or plan_model.release_digest != release_model.release_digest
        or plan_model.contract != release_model.contract
        or plan_model.parser_revision != release_model.parser_revision
    ):
        _fail("$.release", "release_identity_mismatch")
    expected_digest = _digest(_plan_payload(plan_model))
    if plan_model.plan_digest != expected_digest or plan_model.plan_id != f"plan-{expected_digest[-24:]}":
        _fail("$.plan_digest", "plan_digest_mismatch")
    if (
        plan_model.networks != release_model.networks
        or plan_model.volumes != release_model.volumes
        or plan_model.configs != release_model.configs
    ):
        _fail("$", "topology_changed")
    if set(plan_model.services) != set(release_model.services):
        _fail("$.services", "service_topology_changed")
    env_secrets = {name: slot for name, slot in release_model.secret_reference_contract.items() if slot.kind == "env"}
    file_secrets = {name: slot for name, slot in release_model.secret_reference_contract.items() if slot.kind == "file"}
    bound_secret_refs: dict[str, str] = {}
    for service_name, original in release_model.services.items():
        actual = plan_model.services.get(service_name)
        if actual is None:
            _fail(f"$.services.{service_name}", "service_removed")
        original_payload = original.model_dump(mode="json")
        actual_payload = actual.model_dump(mode="json")
        original_environment = dict(original_payload.pop("environment"))
        actual_environment = dict(actual_payload.pop("environment"))
        if actual_payload != original_payload:
            _fail(f"$.services.{service_name}", "runtime_contract_changed")
        if set(actual_environment) != set(original_environment):
            _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")
        for env_key, original_value in original_environment.items():
            _validate_rendered_env_value(
                service_name,
                env_key,
                original_value,
                actual_environment[env_key],
                release_model,
                env_secrets,
                bound_secret_refs,
            )

    seen_file_pairs: set[tuple[str, str]] = set()
    file_secret_refs: dict[str, str] = {}
    for service_name, mounts in plan_model.secret_file_mounts.items():
        if service_name not in release_model.services:
            _fail("$.secret_file_mounts", "service_topology_changed")
        for mount in mounts:
            slot = file_secrets.get(mount.slot)
            pair = (service_name, mount.slot)
            if (
                slot is None
                or service_name not in slot.services
                or mount.target != slot.target
                or mount.mode != slot.mode
                or not SECRET_REF.fullmatch(mount.secret_ref)
                or pair in seen_file_pairs
            ):
                _fail(f"$.secret_file_mounts.{service_name}", "secret_file_mount_invalid")
            previous_ref = file_secret_refs.setdefault(mount.slot, mount.secret_ref)
            if previous_ref != mount.secret_ref:
                _fail(f"$.secret_file_mounts.{service_name}", "secret_file_mount_invalid")
            seen_file_pairs.add(pair)
    expected_file_pairs = {(svc, name) for name, slot in file_secrets.items() for svc in slot.services}
    if seen_file_pairs != expected_file_pairs:
        _fail("$.secret_file_mounts", "secret_reference_set_mismatch")

    seen_config_pairs: set[tuple[str, str]] = set()
    config_file_bindings: dict[str, tuple[str, str]] = {}
    for service_name, mounts in plan_model.config_file_mounts.items():
        if service_name not in release_model.services:
            _fail("$.config_file_mounts", "service_topology_changed")
        for mount in mounts:
            slot = release_model.config_file_contract.get(mount.slot)
            pair = (service_name, mount.slot)
            if (
                slot is None
                or service_name not in slot.services
                or mount.target != slot.target
                or mount.mode != slot.mode
                or pair in seen_config_pairs
            ):
                _fail(f"$.config_file_mounts.{service_name}", "config_file_mount_invalid")
            binding = (mount.file_version_id, mount.content_sha256)
            previous_binding = config_file_bindings.setdefault(mount.slot, binding)
            if previous_binding != binding:
                _fail(f"$.config_file_mounts.{service_name}", "config_file_mount_invalid")
            seen_config_pairs.add(pair)
    for name, slot in release_model.config_file_contract.items():
        if name in config_file_bindings or slot.required:
            for svc in slot.services:
                if (svc, name) not in seen_config_pairs:
                    _fail("$.config_file_mounts", "config_file_required")
