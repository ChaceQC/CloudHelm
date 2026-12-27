"""两阶段 Compose 解析与环境配置绑定。

只接收文本输入，不读取宿主机文件、dotenv、进程环境、Docker Socket 或密钥明文。
第一阶段将 Compose 源码解析为不可变的 Release 规格；
第二阶段只把已声明的参数槽、密钥引用和环境配置文件绑定到该规格。
"""

from __future__ import annotations

import re
from typing import Any

from modules.compose.compose_fields import (
    CONTROLLED_VAR_MARKER,
    CONTROLLED_VAR_TOKEN,
    ENV_NAME,
    INTERPOLATION,
    NAME,
    extract_env_var_refs,
    is_secret_env_name,
    is_valid_env_interpolation,
    parse_configs_section,
    validate_parameter_value,
)
from modules.compose.compose_parse import (
    ComposeParseError,
    DENIED_FIELDS,
    EXTENSION_FIELDS,
    ROOT_FIELDS,
    SECRET_REF,
    SERVICE_FIELDS,
    _StrictLoader,
    _digest,
    _fail,
    _parse_yaml,
    _reject_unknown,
    _string,
    _text_digest,
    _validate_networks,
    _validate_services,
    _validate_volumes,
    service_start_order,
)
from modules.compose.compose_slots import _validate_slots, normalize_native_compose_slots
from packages.contracts.releases.compose import (
    COMPOSE_CONTRACT,
    ComposeBuildSpec,
    ComposeDeploymentPlan,
    ComposeEnvConfigFileMount,
    ComposeEnvironmentConfig,
    ComposeReleaseSpec,
    ComposeSecretFileMount,
    ComposeSecretSlot,
    ComposeService,
    PARSER_REVISION,
)

__all__ = [
    "ComposeParseError",
    "DENIED_FIELDS",
    "ENV_NAME",
    "EXTENSION_FIELDS",
    "INTERPOLATION",
    "NAME",
    "ROOT_FIELDS",
    "SECRET_REF",
    "SERVICE_FIELDS",
    "_StrictLoader",
    "_text_digest",
    "bind_environment_config",
    "extract_env_var_refs",
    "is_secret_env_name",
    "is_valid_env_interpolation",
    "normalize_native_compose_slots",
    "parse_release_source",
    "service_start_order",
    "validate_deployment_plan",
]


def parse_release_source(
    source_text: str,
    *,
    build_targets: tuple[ComposeBuildSpec, ...] = (),
) -> ComposeReleaseSpec:
    """第一阶段：把带固定镜像摘要的 Compose 文本解析成发布规格。"""
    document = _parse_yaml(source_text)
    normalize_native_compose_slots(document, _fail)
    _reject_unknown(document, ROOT_FIELDS, "$")
    project_name = _string(document.get("name"), "$.name")
    if not NAME.fullmatch(project_name):
        _fail("$.name", "invalid_project_name")
    networks = _validate_networks(document.get("networks", {}))
    volumes = _validate_volumes(document.get("volumes", {}))
    configs = parse_configs_section(document.get("configs"), _fail)
    raw_services = _validate_services(document.get("services"), networks, volumes, configs)
    services, parameters, secrets, config_files, workloads = _validate_slots(
        services=raw_services, document=document,
    )
    service_start_order(services, workloads=workloads)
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
    if workloads:
        payload["workloads"] = {key: value.model_dump(mode="json") for key, value in workloads.items()}
    if build_targets:
        payload["build_targets"] = [target.model_dump(mode="json") for target in build_targets]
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
        workloads=workloads,
        build_targets=build_targets,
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
    if plan.workloads:
        payload["workloads"] = {key: value.model_dump(mode="json") for key, value in plan.workloads.items()}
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
    if release_model.workloads:
        base["workloads"] = {key: value.model_dump(mode="json") for key, value in release_model.workloads.items()}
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
    exact_marker = CONTROLLED_VAR_MARKER.fullmatch(original_value)
    exact_secret_slot = (
        exact_marker.group(1)
        if exact_marker is not None
        and exact_marker.group(1) in env_secrets
        and service_name in env_secrets[exact_marker.group(1)].services
        else None
    )
    if actual_value.startswith("secret://") and exact_secret_slot is None:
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
        or plan_model.workloads != release_model.workloads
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
