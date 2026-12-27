"""Compose 严格 YAML 加载、基础字段解析与服务拓扑排序。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath
from typing import Any

import rfc8785
import yaml
from yaml.nodes import MappingNode
from yaml.tokens import AliasToken, AnchorToken, TagToken

from modules.compose.compose_fields import (
    DNS_OPT_ALLOWED,
    DURATION,
    INTERPOLATION,
    NAME,
    STOP_SIGNALS,
    is_valid_env_interpolation,
    parse_command,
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
)
from packages.contracts.releases.compose import (
    ComposeConfigObject,
    ComposeHealthcheck,
    ComposeNetwork,
    ComposePort,
    ComposeService,
    ComposeVolume,
    ComposeVolumeMount,
    ComposeWorkloadSpec,
)

SECRET_REF = re.compile(r"^secret://[A-Za-z0-9._/-]+@v[0-9]+$")

ROOT_FIELDS = {"name", "services", "networks", "volumes", "configs", "x-cloudhelm"}
SERVICE_FIELDS = {
    "image", "environment", "networks", "volumes", "ports", "expose", "command", "restart",
    "healthcheck", "depends_on", "read_only", "tmpfs", "mem_limit", "cpus", "pids_limit",
    "deploy", "shm_size", "user", "working_dir", "entrypoint", "dns_opt", "extra_hosts",
    "labels", "init", "ulimits", "stop_grace_period", "stop_signal", "configs", "logging",
}
EXTENSION_FIELDS = {"contract", "parameters", "secret_refs", "secrets", "config_files", "workloads"}
DENIED_FIELDS = {
    "include", "extends", "profiles", "build", "privileged", "devices", "network_mode",
    "volumes_from", "external_links", "pid", "ipc",
    "cap_add", "cap_drop", "security_opt",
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


def _merge_resource_limit(extras: dict[str, Any], key: str, value: int, path: str) -> None:
    if key in extras and extras[key] != value:
        _fail(path, "resource_limit_conflict")
    extras[key] = value


def _parse_service_extras(
    spec: dict[str, Any],
    service_path: str,
    configs: dict[str, ComposeConfigObject] | None,
) -> dict[str, Any]:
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
    return extras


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
        mounts = tuple(
            _validate_mount(item, f"{service_path}.volumes[{index}]", volumes)
            for index, item in enumerate(mount_raw)
        )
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
        extras = _parse_service_extras(spec, service_path, configs)
        result[name] = ComposeService(
            image=image, environment=environment, networks=network_names, volumes=mounts,
            ports=ports, command=command, restart=restart, healthcheck=healthcheck, **extras,
        )
    service_start_order(result)
    return result


def _transitive_dependencies(graph: Mapping[str, set[str]], start: str) -> set[str]:
    visited: set[str] = set()
    stack = list(graph.get(start, ()))
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        stack.extend(graph.get(current, ()))
    return visited


def service_start_order(
    services: dict[str, ComposeService],
    *,
    workloads: Mapping[str, ComposeWorkloadSpec] | None = None,
) -> tuple[str, ...]:
    """逐层启动服务，同一层按服务名排序；声明 queue 与 worker 时确保队列先于关联消费者启动。"""
    explicit_deps: dict[str, set[str]] = {name: set(service.depends_on or {}) for name, service in services.items()}
    graph = TopologicalSorter(explicit_deps)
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

    effective_deps = {name: set(deps) for name, deps in explicit_deps.items()}
    if workloads:
        queue_roles = {name for name, spec in workloads.items() if spec.kind == "queue" and name in services}
        worker_roles = {name for name, spec in workloads.items() if spec.kind == "worker" and name in services}
        for worker in worker_roles:
            if not (effective_deps[worker] & queue_roles):
                for queue_role in queue_roles:
                    if worker not in _transitive_dependencies(effective_deps, queue_role):
                        effective_deps[worker].add(queue_role)

    sorter = TopologicalSorter(effective_deps)
    sorter.prepare()
    order: list[str] = []
    while sorter.is_active():
        layer = sorted(sorter.get_ready())
        order.extend(layer)
        sorter.done(*layer)
    return tuple(order)
