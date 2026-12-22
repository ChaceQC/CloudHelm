"""Two-stage, bounded Compose parsing for the P1/P2 delivery boundary.

The module accepts source text only. It never reads a caller-selected file,
dotenv value, process environment, Docker socket, or secret value. Stage one
creates an immutable Release specification (supporting both r1 and safe r2
subsets plus controlled ${VAR} bindings); stage two binds only the declared
parameter slots and versioned secret references to that specification.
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
    DNS_OPT_ALLOWED,
    DURATION,
    NAME,
    STOP_SIGNALS,
    parse_configs_section,
    parse_cpus_millicores,
    parse_depends_on,
    parse_logging,
    parse_memory_bytes,
    parse_pids_limit,
    parse_service_configs,
    parse_string_list,
    parse_tmpfs,
    parse_user,
    parse_working_dir,
    validate_parameter_value,
)
from packages.contracts.p1.compose_contracts import (
    COMPOSE_CONTRACT,
    COMPOSE_CONTRACT_R2,
    PARSER_REVISION,
    PARSER_REVISION_R2,
    ComposeConfigObject,
    ComposeDeploymentPlan,
    ComposeEnvironmentConfig,
    ComposeHealthcheck,
    ComposeNetwork,
    ComposeParameterSlot,
    ComposePort,
    ComposeReleaseSpec,
    ComposeSecretSlot,
    ComposeService,
    ComposeVolume,
    ComposeVolumeMount,
)


PARAMETER_MARKER = re.compile(r"^__CH_PARAMETER:([A-Z][A-Z0-9_]{0,63})__$")
SECRET_MARKER = re.compile(r"^__CH_SECRET_REF:([A-Z][A-Z0-9_]{0,63})__$")
CONTROLLED_VAR_MARKER = re.compile(r"^\$\{([A-Z][A-Z0-9_]{0,63})\}$")
SECRET_REF = re.compile(r"^secret://[A-Za-z0-9._/-]+@v[0-9]+$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
SECRET_NAME = re.compile(r"(?:PASSWORD|TOKEN|SECRET|PRIVATE_KEY|API_KEY|CREDENTIAL)")
INTERPOLATION = re.compile(r"\$(?:\$|\{|[A-Za-z_])")

ROOT_FIELDS = {"name", "services", "networks", "volumes", "configs", "x-cloudhelm"}
R1_SERVICE_FIELDS = {"image", "environment", "networks", "volumes", "ports", "command", "restart", "healthcheck"}
R2_SERVICE_FIELDS = {
    "depends_on", "read_only", "tmpfs", "mem_limit", "cpus", "pids_limit",
    "user", "working_dir", "entrypoint", "dns_opt", "stop_grace_period",
    "stop_signal", "configs", "logging",
}
SERVICE_FIELDS = R1_SERVICE_FIELDS | R2_SERVICE_FIELDS
EXTENSION_FIELDS = {"contract", "parameters", "secret_refs"}
DENIED_FIELDS = {
    "include", "extends", "profiles", "build", "privileged", "devices", "network_mode",
    "env_file", "volumes_from", "secrets", "external_links", "pid", "ipc",
    "cap_add", "cap_drop", "security_opt", "deploy",
}
_PARAMETER_SLOT_FIELDS = {
    "service", "target", "kind", "allowed_values", "pattern", "min_length",
    "max_length", "min_value", "max_value", "allowed_schemes", "default",
}


class ComposeParseError(ValueError):
    """Stable refusal without echoing input values or secret material."""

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


def _string(value: Any, path: str, *, allow_controlled_var: bool = False) -> str:
    if not isinstance(value, str) or not value:
        _fail(path, "nonempty_string_required")
    if INTERPOLATION.search(value):
        if not (allow_controlled_var and CONTROLLED_VAR_MARKER.fullmatch(value)):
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
        if not (allow_service_env_var and CONTROLLED_VAR_MARKER.fullmatch(value)):
            _fail(path, "interpolation_unsupported")
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            in_env = bool(re.fullmatch(r"\$\.services\.[^.]+\.environment", path))
            _reject_interpolation(child, child_path, allow_service_env_var=in_env)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_interpolation(child, f"{path}[{index}]", allow_service_env_var=False)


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
    result = {}
    for name, value in networks.items():
        if not NAME.fullmatch(name):
            _fail(f"$.networks.{name}", "invalid_network_name")
        spec = _mapping({} if value is None else value, f"$.networks.{name}")
        _reject_unknown(spec, {"driver", "internal"}, f"$.networks.{name}")
        if spec.get("driver", "bridge") != "bridge" or spec.get("internal") is not True:
            _fail(f"$.networks.{name}", "only_internal_bridge_networks_supported")
        result[name] = ComposeNetwork()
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
    if (not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9._/-]*", target)
            or target in {"/", "/var/run/docker.sock"} or ".." in target_path.parts):
        _fail(f"{path}.target", "unsafe_container_path")
    if "docker.sock" in target.lower() or "/var/run/docker" in target.lower():
        _fail(path, "docker_socket_unsupported")
    read_only = mount.get("read_only", False)
    if type(read_only) is not bool:
        _fail(f"{path}.read_only", "boolean_required")
    return ComposeVolumeMount(source=source, target=target, read_only=read_only)


def _parse_port(raw: Any, path: str) -> ComposePort:
    if isinstance(raw, str):
        parts = raw.split(":")
        if len(parts) != 3 or parts[0] != "127.0.0.1":
            _fail(path, "loopback_port_required")
        host_ip, published, target = parts
        try:
            published_int, target_int = int(published), int(target)
        except ValueError:
            _fail(path, "port_number_required")
        return ComposePort(host_ip=host_ip, published=published_int, target=target_int)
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


def _validate_parameter_slot(name: str, raw_slot: Any, services: dict[str, ComposeService]) -> tuple[ComposeParameterSlot, bool]:
    path = f"$.x-cloudhelm.parameters.{name}"
    if not ENV_NAME.fullmatch(name):
        _fail(path, "invalid_slot_name")
    slot = _mapping(raw_slot, path)
    _reject_unknown(slot, _PARAMETER_SLOT_FIELDS, path)
    service = _string(slot.get("service"), f"{path}.service")
    kind = slot.get("kind", "enum")
    if service not in services or slot.get("target") != f"environment.{name}":
        _fail(path, "parameter_slot_binding_invalid")
    if kind not in {"enum", "string", "integer", "boolean", "url"}:
        _fail(f"{path}.kind", "parameter_slot_binding_invalid")
    kwargs: dict[str, Any] = {"service": service, "target": f"environment.{name}", "kind": kind}
    uses_r2 = kind != "enum" or "default" in slot
    if "allowed_values" in slot:
        kwargs["allowed_values"] = tuple(
            _string(value, f"{path}.allowed_values") for value in _list(slot["allowed_values"], f"{path}.allowed_values")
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
        schemes = tuple(_string(item, f"{path}.allowed_schemes") for item in _list(slot["allowed_schemes"], f"{path}.allowed_schemes"))
        if any(item not in {"http", "https"} for item in schemes):
            _fail(f"{path}.allowed_schemes", "parameter_slot_binding_invalid")
        kwargs["allowed_schemes"] = schemes
    if "default" in slot:
        if SECRET_NAME.search(name):
            _fail(f"{path}.default", "secret_default_unsupported")
        kwargs["default"] = _string(slot["default"], f"{path}.default")
    try:
        parsed = ComposeParameterSlot(**kwargs)
    except ValueError:
        _fail(path, "incomplete_parameter_contract")
    if parsed.default is not None:
        validate_parameter_value(parsed, parsed.default, f"{path}.default", _fail)
    return parsed, uses_r2


def _validate_slots(document: dict[str, Any], services: dict[str, ComposeService]) -> tuple[dict[str, ComposeParameterSlot], dict[str, ComposeSecretSlot], bool, str | None]:
    raw = document.get("x-cloudhelm")
    if raw is None:
        uses_var = _check_marker_bindings(services, {}, {})
        return {}, {}, uses_var, None
    extension = _mapping(raw, "$.x-cloudhelm")
    _reject_unknown(extension, EXTENSION_FIELDS, "$.x-cloudhelm")
    declared_contract = extension.get("contract")
    if declared_contract not in {COMPOSE_CONTRACT, COMPOSE_CONTRACT_R2}:
        _fail("$.x-cloudhelm.contract", "compose_contract_revision_required")
    parameters = _mapping(extension.get("parameters", {}), "$.x-cloudhelm.parameters")
    secrets = _mapping(extension.get("secret_refs", {}), "$.x-cloudhelm.secret_refs")
    if set(parameters) & set(secrets):
        _fail("$.x-cloudhelm", "parameter_secret_name_collision")
    parameter_slots: dict[str, ComposeParameterSlot] = {}
    secret_slots: dict[str, ComposeSecretSlot] = {}
    uses_r2 = declared_contract == COMPOSE_CONTRACT_R2
    for name, raw_slot in parameters.items():
        slot_model, slot_r2 = _validate_parameter_slot(name, raw_slot, services)
        parameter_slots[name] = slot_model
        uses_r2 = uses_r2 or slot_r2
    for name, raw_slot in secrets.items():
        if not ENV_NAME.fullmatch(name):
            _fail(f"$.x-cloudhelm.secret_refs.{name}", "invalid_slot_name")
        slot = _mapping(raw_slot, f"$.x-cloudhelm.secret_refs.{name}")
        if set(slot) != {"service", "target"}:
            _fail(f"$.x-cloudhelm.secret_refs.{name}", "incomplete_secret_contract")
        service = _string(slot.get("service"), f"$.x-cloudhelm.secret_refs.{name}.service")
        if service not in services or slot.get("target") != f"environment.{name}":
            _fail(f"$.x-cloudhelm.secret_refs.{name}", "secret_slot_binding_invalid")
        secret_slots[name] = ComposeSecretSlot(service=service, target=f"environment.{name}")
    uses_var = _check_marker_bindings(services, parameter_slots, secret_slots)
    return parameter_slots, secret_slots, uses_r2 or uses_var, declared_contract


def _check_marker_bindings(
    services: dict[str, ComposeService],
    parameters: dict[str, ComposeParameterSlot],
    secrets: dict[str, ComposeSecretSlot],
) -> bool:
    declared = set(parameters) | set(secrets)
    uses_controlled_var = False
    for service, spec in services.items():
        updated_env = dict(spec.environment)
        changed = False
        for name, value in spec.environment.items():
            parameter = PARAMETER_MARKER.fullmatch(value)
            secret = SECRET_MARKER.fullmatch(value)
            var = CONTROLLED_VAR_MARKER.fullmatch(value)
            if var:
                var_name = var.group(1)
                if var_name == name and var_name in parameters and parameters[var_name].service == service:
                    updated_env[name] = f"__CH_PARAMETER:{var_name}__"
                    changed = True
                    uses_controlled_var = True
                    parameter = PARAMETER_MARKER.fullmatch(updated_env[name])
                elif var_name == name and var_name in secrets and secrets[var_name].service == service:
                    updated_env[name] = f"__CH_SECRET_REF:{var_name}__"
                    changed = True
                    uses_controlled_var = True
                    secret = SECRET_MARKER.fullmatch(updated_env[name])
                else:
                    _fail(f"$.services.{service}.environment.{name}", "undeclared_controlled_variable")
            if parameter and (parameter.group(1) not in parameters or parameters[parameter.group(1)].service != service):
                _fail(f"$.services.{service}.environment.{name}", "undeclared_parameter_marker")
            if secret and (secret.group(1) not in secrets or secrets[secret.group(1)].service != service):
                _fail(f"$.services.{service}.environment.{name}", "undeclared_secret_marker")
            if (value.startswith("__CH_PARAMETER:") or value.startswith("__CH_SECRET_REF:")) and value not in {
                f"__CH_PARAMETER:{item}__" for item in declared
            } | {f"__CH_SECRET_REF:{item}__" for item in declared}:
                _fail(f"$.services.{service}.environment.{name}", "malformed_slot_marker")
            if SECRET_NAME.search(name) and not secret:
                _fail(f"$.services.{service}.environment.{name}", "secret_value_must_be_reference")
        if changed:
            services[service] = spec.model_copy(update={"environment": updated_env})
    for name, slot in parameters.items():
        marker = f"__CH_PARAMETER:{name}__"
        if services[slot.service].environment.get(name) != marker:
            _fail(f"$.services.{slot.service}.environment.{name}", "parameter_marker_required")
    for name, slot in secrets.items():
        marker = f"__CH_SECRET_REF:{name}__"
        if services[slot.service].environment.get(name) != marker:
            _fail(f"$.services.{slot.service}.environment.{name}", "secret_marker_required")
    return uses_controlled_var


def _validate_services(
    raw: Any,
    networks: dict[str, ComposeNetwork],
    volumes: dict[str, ComposeVolume],
    configs: dict[str, ComposeConfigObject] | None,
) -> tuple[dict[str, ComposeService], bool]:
    services = _mapping(raw, "$.services")
    if not services or len(services) > 16:
        _fail("$.services", "service_count_out_of_bounds")
    result: dict[str, ComposeService] = {}
    uses_r2 = False
    for name, raw_spec in services.items():
        if not NAME.fullmatch(name):
            _fail(f"$.services.{name}", "invalid_service_name")
        spec = _mapping(raw_spec, f"$.services.{name}")
        _reject_unknown(spec, SERVICE_FIELDS, f"$.services.{name}")
        _reject_dangerous_values(spec, f"$.services.{name}")
        if R2_SERVICE_FIELDS & set(spec):
            uses_r2 = True
        image = _string(spec.get("image"), f"$.services.{name}.image")
        if "@sha256:" not in image or not re.fullmatch(r".+@sha256:[0-9a-f]{64}", image):
            _fail(f"$.services.{name}.image", "digest_pinned_image_required")
        environment_raw = _mapping(spec.get("environment", {}), f"$.services.{name}.environment")
        if len(environment_raw) > 128:
            _fail(f"$.services.{name}.environment", "environment_count_out_of_bounds")
        environment = {}
        for env_name, value in environment_raw.items():
            if not ENV_NAME.fullmatch(env_name):
                _fail(f"$.services.{name}.environment", "invalid_environment_name")
            environment[env_name] = _string(value, f"$.services.{name}.environment.{env_name}", allow_controlled_var=True)
        network_raw = spec.get("networks", [])
        if isinstance(network_raw, list):
            network_names = tuple(network_raw)
        else:
            network_mapping = _mapping(network_raw, f"$.services.{name}.networks")
            if any(value not in (None, {}) for value in network_mapping.values()):
                _fail(f"$.services.{name}.networks", "network_options_unsupported")
            network_names = tuple(network_mapping)
        if len(set(network_names)) != len(network_names):
            _fail(f"$.services.{name}.networks", "duplicate_network_reference")
        if any(not isinstance(item, str) or item not in networks for item in network_names):
            _fail(f"$.services.{name}.networks", "undeclared_network_reference")
        mount_raw = _list(spec.get("volumes", []), f"$.services.{name}.volumes")
        mounts = tuple(_validate_mount(item, f"$.services.{name}.volumes[{index}]", volumes) for index, item in enumerate(mount_raw))
        if len({mount.target for mount in mounts}) != len(mounts):
            _fail(f"$.services.{name}.volumes", "duplicate_mount_target")
        ports_raw = _list(spec.get("ports", []), f"$.services.{name}.ports")
        ports = tuple(_parse_port(item, f"$.services.{name}.ports[{index}]") for index, item in enumerate(ports_raw))
        if len({(port.published, port.target) for port in ports}) != len(ports):
            _fail(f"$.services.{name}.ports", "duplicate_port")
        command = spec.get("command")
        if command is not None:
            command_items = _list(command, f"$.services.{name}.command")
            if not 0 < len(command_items) <= 64:
                _fail(f"$.services.{name}.command", "command_count_out_of_bounds")
            command = tuple(_string(item, f"$.services.{name}.command[{index}]") for index, item in enumerate(command_items))
        restart = spec.get("restart", "no")
        if restart not in {"no", "always", "on-failure", "unless-stopped"}:
            _fail(f"$.services.{name}.restart", "unsupported_restart_policy")
        healthcheck = _validate_healthcheck(spec["healthcheck"], f"$.services.{name}.healthcheck") if "healthcheck" in spec else None
        extras: dict[str, Any] = {}
        if "depends_on" in spec:
            extras["depends_on"] = parse_depends_on(spec["depends_on"], f"$.services.{name}.depends_on", _fail)
        if "read_only" in spec:
            if type(spec["read_only"]) is not bool:
                _fail(f"$.services.{name}.read_only", "boolean_required")
            extras["read_only"] = spec["read_only"]
        if "tmpfs" in spec:
            extras["tmpfs"] = parse_tmpfs(spec["tmpfs"], f"$.services.{name}.tmpfs", _fail)
        if "mem_limit" in spec:
            extras["mem_limit_bytes"] = parse_memory_bytes(spec["mem_limit"], f"$.services.{name}.mem_limit", _fail)
        if "cpus" in spec:
            extras["cpus_millicores"] = parse_cpus_millicores(spec["cpus"], f"$.services.{name}.cpus", _fail)
        if "pids_limit" in spec:
            extras["pids_limit"] = parse_pids_limit(spec["pids_limit"], f"$.services.{name}.pids_limit", _fail)
        if "user" in spec:
            extras["user"] = parse_user(spec["user"], f"$.services.{name}.user", _fail)
        if "working_dir" in spec:
            extras["working_dir"] = parse_working_dir(spec["working_dir"], f"$.services.{name}.working_dir", _fail)
        if "entrypoint" in spec:
            extras["entrypoint"] = parse_string_list(spec["entrypoint"], f"$.services.{name}.entrypoint", _fail, max_items=64)
        if "dns_opt" in spec:
            extras["dns_opt"] = parse_string_list(spec["dns_opt"], f"$.services.{name}.dns_opt", _fail,
                                                  max_items=16, pattern=DNS_OPT_ALLOWED, code="unsupported_dns_opt")
        if "stop_grace_period" in spec:
            value = spec["stop_grace_period"]
            if not isinstance(value, str) or not DURATION.fullmatch(value):
                _fail(f"$.services.{name}.stop_grace_period", "duration_required")
            extras["stop_grace_period"] = value
        if "stop_signal" in spec:
            if spec["stop_signal"] not in STOP_SIGNALS:
                _fail(f"$.services.{name}.stop_signal", "unsupported_stop_signal")
            extras["stop_signal"] = spec["stop_signal"]
        if "configs" in spec:
            extras["configs"] = parse_service_configs(spec["configs"], f"$.services.{name}.configs", configs, _fail)
        if "logging" in spec:
            extras["logging"] = parse_logging(spec["logging"], f"$.services.{name}.logging", _fail)
        result[name] = ComposeService(
            image=image, environment=environment, networks=network_names, volumes=mounts,
            ports=ports, command=command, restart=restart, healthcheck=healthcheck, **extras,
        )
    service_start_order(result)
    return result, uses_r2


def service_start_order(services: dict[str, ComposeService]) -> tuple[str, ...]:
    """逐层启动服务，同一层按服务名排序。报错时按声明方向列出依赖环。"""
    graph = TopologicalSorter({name: service.depends_on or {} for name, service in services.items()})
    try:
        graph.prepare()
    except CycleError as error:
        cycle = error.args[1][::-1]
        raise ComposeParseError(f"$.services.{cycle[0]}.depends_on.{cycle[1]}",
                                "dependency_cycle", " → ".join(cycle)) from None
    for name, service in services.items():
        for dep, rule in (service.depends_on or {}).items():
            path = f"$.services.{name}.depends_on.{dep}"
            if dep not in services:
                _fail(path, "undeclared_depends_on_service")
            if rule.condition == "service_healthy":
                check = services[dep].healthcheck
                if (not check or check.disable or len(check.test) < 2 or not check.test[1].strip()
                        or check.test[0] not in {"CMD", "CMD-SHELL"}):
                    _fail(f"{path}.condition", "dependency_healthcheck_missing")
    order = []
    while graph.is_active():
        layer = sorted(graph.get_ready())
        order.extend(layer)
        graph.done(*layer)
    return tuple(order)


def parse_release_source(source_text: str) -> ComposeReleaseSpec:
    """Stage one: parse a fixed, digest-pinned Compose source into a Release."""
    document = _parse_yaml(source_text)
    _reject_unknown(document, ROOT_FIELDS, "$")
    project_name = _string(document.get("name"), "$.name")
    if not NAME.fullmatch(project_name):
        _fail("$.name", "invalid_project_name")
    networks = _validate_networks(document.get("networks", {}))
    volumes = _validate_volumes(document.get("volumes", {}))
    configs = parse_configs_section(document.get("configs"), _fail)
    services, service_r2 = _validate_services(document.get("services"), networks, volumes, configs)
    parameters, secrets, slot_r2, _ = _validate_slots(services=services, document=document)
    uses_r2 = service_r2 or slot_r2 or configs is not None
    contract = COMPOSE_CONTRACT_R2 if uses_r2 else COMPOSE_CONTRACT
    parser_revision = PARSER_REVISION_R2 if uses_r2 else PARSER_REVISION
    payload: dict[str, Any] = {
        "contract": contract, "parser_revision": parser_revision, "project_name": project_name,
        "source_digest": _text_digest(source_text),
        "services": {key: value.model_dump(mode="json") for key, value in services.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in volumes.items()},
        "parameter_contract": {key: value.model_dump(mode="json") for key, value in parameters.items()},
        "secret_reference_contract": {key: value.model_dump(mode="json") for key, value in secrets.items()},
    }
    if configs is not None:
        payload["configs"] = {key: value.model_dump(mode="json") for key, value in configs.items()}
    release_digest = _digest(payload)
    return ComposeReleaseSpec(
        contract=contract, parser_revision=parser_revision,
        release_id=f"release-{release_digest[-24:]}", release_digest=release_digest,
        project_name=project_name, source_digest=payload["source_digest"], services=services,
        networks=networks, volumes=volumes, configs=configs, parameter_contract=parameters,
        secret_reference_contract=secrets,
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
    rendered = {name: service.model_copy(deep=True) for name, service in release.services.items()}
    for name, slot in release.parameter_contract.items():
        service = rendered[slot.service]
        environment = dict(service.environment)
        environment[name] = resolved_parameters[name]
        rendered[slot.service] = service.model_copy(update={"environment": environment})
    for name, slot in release.secret_reference_contract.items():
        service = rendered[slot.service]
        environment = dict(service.environment)
        environment[name] = secret_refs[name]
        rendered[slot.service] = service.model_copy(update={"environment": environment})
    return rendered


def _plan_payload(plan: ComposeDeploymentPlan) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract": plan.contract, "parser_revision": plan.parser_revision,
        "release_id": plan.release_id, "release_digest": plan.release_digest,
        "config_revision_id": plan.config_revision_id, "config_digest": plan.config_digest,
        "services": {key: value.model_dump(mode="json") for key, value in plan.services.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in plan.networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in plan.volumes.items()},
    }
    if plan.configs is not None:
        payload["configs"] = {key: value.model_dump(mode="json") for key, value in plan.configs.items()}
    return payload


def bind_environment_config(
    release: ComposeReleaseSpec | dict[str, Any],
    config: ComposeEnvironmentConfig | dict[str, Any],
) -> ComposeDeploymentPlan:
    """Stage two: bind only declared values and versioned secret references."""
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
    config_digest = _config_digest(config_model)
    base: dict[str, Any] = {
        "contract": release_model.contract, "parser_revision": release_model.parser_revision,
        "release_id": release_model.release_id, "release_digest": release_model.release_digest,
        "config_revision_id": config_model.config_revision_id, "config_digest": config_digest,
        "services": {key: value.model_dump(mode="json") for key, value in rendered.items()},
        "networks": {key: value.model_dump(mode="json") for key, value in release_model.networks.items()},
        "volumes": {key: value.model_dump(mode="json") for key, value in release_model.volumes.items()},
    }
    if release_model.configs is not None:
        base["configs"] = {key: value.model_dump(mode="json") for key, value in release_model.configs.items()}
    plan_digest = _digest(base)
    plan = ComposeDeploymentPlan(
        plan_id=f"plan-{plan_digest[-24:]}", plan_digest=plan_digest, **base,
    )
    validate_deployment_plan(plan, release_model)
    return plan


def validate_deployment_plan(
    plan: ComposeDeploymentPlan | dict[str, Any],
    release: ComposeReleaseSpec | dict[str, Any],
) -> None:
    """Ensure a stage-two plan changed only declared environment slots."""
    try:
        plan_model = plan if isinstance(plan, ComposeDeploymentPlan) else ComposeDeploymentPlan.model_validate(plan)
        release_model = release if isinstance(release, ComposeReleaseSpec) else ComposeReleaseSpec.model_validate(release)
    except ValueError:
        _fail("$", "compose_contract_invalid")
    if (plan_model.release_id != release_model.release_id
            or plan_model.release_digest != release_model.release_digest
            or plan_model.contract != release_model.contract
            or plan_model.parser_revision != release_model.parser_revision):
        _fail("$.release", "release_identity_mismatch")
    expected_digest = _digest(_plan_payload(plan_model))
    if plan_model.plan_digest != expected_digest or plan_model.plan_id != f"plan-{expected_digest[-24:]}":
        _fail("$.plan_digest", "plan_digest_mismatch")
    if (plan_model.networks != release_model.networks
            or plan_model.volumes != release_model.volumes
            or plan_model.configs != release_model.configs):
        _fail("$", "topology_changed")
    if set(plan_model.services) != set(release_model.services):
        _fail("$.services", "service_topology_changed")
    allowed = set(release_model.parameter_contract) | set(release_model.secret_reference_contract)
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
        expected_environment = dict(original_environment)
        for name in allowed:
            slot = release_model.parameter_contract.get(name) or release_model.secret_reference_contract.get(name)
            if slot and slot.service == service_name:
                value = actual_environment.get(name)
                if name in release_model.parameter_contract:
                    validate_parameter_value(
                        release_model.parameter_contract[name], value,
                        f"$.services.{service_name}.environment.{name}", _fail,
                    )
                if name in release_model.secret_reference_contract and (value is None or not SECRET_REF.fullmatch(value)):
                    _fail(f"$.services.{service_name}.environment.{name}", "versioned_secret_reference_required")
                expected_environment[name] = value
        if set(actual_environment) != set(expected_environment) or any(
            actual_environment[name] != expected_environment[name] for name in expected_environment
        ):
            _fail(f"$.services.{service_name}.environment", "environment_change_outside_contract")


# Friendly aliases for callers that use the domain wording.
parse_compose_source = parse_release_source
compile_deployment_plan = bind_environment_config
