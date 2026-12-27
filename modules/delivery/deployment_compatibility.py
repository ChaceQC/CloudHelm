"""部署配置兼容性分析：按普通参数、密钥槽位与托管配置文件拆分核对规则。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select

from database.json_access import json_int, json_path, json_text
from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError
from modules.compose.compose_fields import validate_parameter_value
from modules.delivery.deployment_store import plan_config_revision_id, plan_release_id, read_object
from modules.delivery.deployment_tables import deployment_plans, environment_configs
from modules.projects.tables import projects
from modules.releases.tables import releases
from modules.compose.validation_recipe import parameter_contract_digest
from packages.contracts.deployments.prepare import (
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
)
from packages.contracts.deployments.records import EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.deployments.secrets import EnvironmentConfigFileView, EnvironmentSecretView
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.releases.compose import (
    ComposeEnvConfigFileSlot,
    ComposeParameterSlot,
    ComposeSecretSlot,
    EnvironmentConfigFileRef,
)

PreviewStatus = Literal["reused", "defaulted", "missing", "invalid", "confirmation_required", "unmounted"]
PreviewSource = Literal["live_binding", "adopted_config", "declared_default", "compose_interpolation", "none"]


@dataclass(frozen=True, slots=True)
class SlotResolution:
    status: PreviewStatus
    value_source: PreviewSource
    next_value: str | None = None
    reason: str | None = None
    available_refs: tuple[str, ...] = ()
    new_services: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class CompatibilityAnalysis:
    parameters: dict[str, str]
    secret_refs: dict[str, str]
    secret_digests: dict[str, str]
    config_files: dict[str, EnvironmentConfigFileRef]
    missing_parameters: tuple[MissingParameterSlot, ...]
    missing_secret_slots: tuple[MissingSecretSlot, ...]
    missing_config_files: tuple[MissingConfigFileSlot, ...]
    parameter_resolutions: Mapping[str, SlotResolution] = field(default_factory=dict)
    secret_resolutions: Mapping[str, SlotResolution] = field(default_factory=dict)
    config_file_resolutions: Mapping[str, SlotResolution] = field(default_factory=dict)

    @property
    def compatible(self) -> bool:
        return not self.missing_parameters and not self.missing_secret_slots and not self.missing_config_files


@dataclass(frozen=True, slots=True)
class _CompatibilityContext:
    target_contract_digest: str
    adopted_source_label: PreviewSource
    adopted_config: EnvironmentConfigRevision | None
    live_config: EnvironmentConfigRevision | None
    adopted_manifest: ReleaseManifest | None
    live_manifest: ReleaseManifest | None


def adopted_binding_config(
    connection,
    project_id: str,
    binding_id: str,
    adopted_revision: int,
    *,
    config_revision_id: str | None = None,
) -> EnvironmentConfigRevision | None:
    """只读取环境当前已采用的配置修订记录，不拾取未采用草稿。"""
    if config_revision_id:
        return read_object(connection, project_id, "configuration", config_revision_id).value
    if not adopted_revision or adopted_revision <= 0:
        return None
    cfg = environment_configs.c
    config_id = connection.scalar(
        select(cfg.config_revision_id)
        .where(
            cfg.project_id == project_id,
            json_text(cfg.value_json, "binding_id") == binding_id,
            json_int(cfg.value_json, "revision") == adopted_revision,
        )
        .order_by(cfg.created_at.desc(), cfg.config_revision_id.desc())
        .limit(1)
    )
    return read_object(connection, project_id, "configuration", config_id).value if config_id else None


def live_binding_config(connection, project_id: str, live_config_id: str | None) -> EnvironmentConfigRevision | None:
    """读取环境线上当前绑定的配置修订。"""
    if not live_config_id:
        return None
    return read_object(connection, project_id, "configuration", live_config_id).value


def deployment_resources(connection, project_id, prev_config) -> ResourceVector | None:
    """优先沿用已有配置的资源配额，否则回退项目默认资源配额。"""
    if prev_config is not None:
        return prev_config.resources
    default = connection.scalar(
        select(json_path(projects.c.delivery_policy, "default_resources")).where(projects.c.project_id == project_id)
    )
    return ResourceVector.model_validate(default) if default is not None else None


def resolve_manifest_for_config(
    connection,
    project_id: str,
    config: EnvironmentConfigRevision | None,
    *,
    target_manifest: ReleaseManifest,
    live_release_id: str | None,
    live_config_id: str | None,
) -> ReleaseManifest | None:
    if config is None:
        return None
    if config.parameter_contract_digest == parameter_contract_digest(target_manifest.runtime):
        return target_manifest
    if live_release_id and live_config_id == config.configuration.config_revision_id:
        return read_object(connection, project_id, "release", live_release_id).value
    plan_release_id_val = connection.scalar(
        select(plan_release_id())
        .where(
            deployment_plans.c.project_id == project_id,
            plan_config_revision_id() == config.configuration.config_revision_id,
        )
        .order_by(deployment_plans.c.created_at.desc())
        .limit(1)
    )
    if plan_release_id_val:
        return read_object(connection, project_id, "release", plan_release_id_val).value
    release_rows = connection.execute(
        select(releases.c.release_id, releases.c.value_json)
        .where(releases.c.project_id == project_id)
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
        .limit(64)
    ).mappings().all()
    for row in release_rows:
        try:
            candidate = ReleaseManifest.model_validate(row["value_json"])
        except ValueError:
            continue
        if parameter_contract_digest(candidate.runtime) == config.parameter_contract_digest:
            return candidate
    if live_release_id:
        return read_object(connection, project_id, "release", live_release_id).value
    return None


def _fail_compose(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _parameter_error(slot: ComposeParameterSlot, value: str) -> str | None:
    try:
        validate_parameter_value(slot, value, f"$.parameters.{slot.target}", _fail_compose)
    except ComposeParseError as error:
        return error.code
    return None


def _missing_parameter(name: str, slot: ComposeParameterSlot, reason: str) -> MissingParameterSlot:
    return MissingParameterSlot(
        name=name, services=slot.services, kind=slot.kind, allowed_values=slot.allowed_values,
        pattern=slot.pattern, min_length=slot.min_length, max_length=slot.max_length,
        min_value=slot.min_value, max_value=slot.max_value, allowed_schemes=slot.allowed_schemes, reason=reason,
    )


def _matching_secret_refs(
    available_secrets: Mapping[str, EnvironmentSecretView], slot_name: str, slot: ComposeSecretSlot,
) -> tuple[str, ...]:
    preferred = {slot_name, slot.source_name} if slot.source_name else {slot_name}
    same_kind = [item for item in available_secrets.values() if item.kind == slot.kind]
    same_kind.sort(key=lambda item: (0 if item.name in preferred else 1, item.name, -item.version, item.secret_ref))
    return tuple(item.secret_ref for item in same_kind[:64])


def _matching_config_file_ids(
    config_file_map: Mapping[str, EnvironmentConfigFileView], slot_name: str, source_name: str | None,
) -> tuple[str, ...]:
    preferred = {slot_name, source_name} if source_name else {slot_name}
    items = sorted(
        config_file_map.values(),
        key=lambda item: (0 if item.slot_name in preferred else 1, item.slot_name, -item.version, item.file_version_id),
    )
    return tuple(item.file_version_id for item in items[:64])


def _authorized_secret_services(
    config: EnvironmentConfigRevision, source_manifest: ReleaseManifest, secret_ref: str,
) -> set[str]:
    services: set[str] = set()
    for slot_name, slot in source_manifest.runtime.secret_reference_contract.items():
        if config.configuration.secret_refs.get(slot_name) == secret_ref:
            services.update(slot.services)
    return services


def _resolve_single_parameter(
    name: str, slot: ComposeParameterSlot, req_params: Mapping[str, str], ctx: _CompatibilityContext,
) -> tuple[str | None, MissingParameterSlot | None, SlotResolution]:
    """按请求传值、已采用配置、线上绑定、声明默认值的顺序解析单个普通参数。"""
    if name in req_params:
        if _parameter_error(slot, req_params[name]) is not None:
            raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
        return req_params[name], None, SlotResolution("reused", "adopted_config", req_params[name])
    for cfg, source in ((ctx.adopted_config, ctx.adopted_source_label), (ctx.live_config, "live_binding")):
        if cfg is not None and name in cfg.configuration.parameters:
            prev_val = cfg.configuration.parameters[name]
            err = _parameter_error(slot, prev_val)
            if err is None:
                return prev_val, None, SlotResolution("reused", source, prev_val)
            return None, _missing_parameter(name, slot, err), SlotResolution("invalid", "none", None, err)
    if slot.default is not None:
        err = _parameter_error(slot, slot.default)
        if err is None:
            default_src: PreviewSource = (
                "compose_interpolation" if slot.default_source == "compose_interpolation" else "declared_default"
            )
            return slot.default, None, SlotResolution("defaulted", default_src, slot.default)
        return None, _missing_parameter(name, slot, err), SlotResolution("invalid", "none", None, err)
    return None, _missing_parameter(name, slot, "parameter_required"), SlotResolution(
        "missing", "none", None, "parameter_required",
    )


def _resolve_parameter_slots(
    param_contract: Mapping[str, ComposeParameterSlot], req_params: Mapping[str, str], ctx: _CompatibilityContext,
) -> tuple[dict[str, str], list[MissingParameterSlot], dict[str, SlotResolution]]:
    resolved: dict[str, str] = {}
    missing: list[MissingParameterSlot] = []
    resolutions: dict[str, SlotResolution] = {}
    for name in sorted(param_contract):
        value, miss, res = _resolve_single_parameter(name, param_contract[name], req_params, ctx)
        if value is not None:
            resolved[name] = value
        if miss is not None:
            missing.append(miss)
        resolutions[name] = res
    return resolved, missing, resolutions


def _missing_secret(
    name: str, slot: ComposeSecretSlot, available_refs: tuple[str, ...], reason: str,
) -> MissingSecretSlot:
    return MissingSecretSlot(
        name=name, services=slot.services, kind=slot.kind, target=slot.target,
        available_secret_refs=available_refs, reason=reason,
    )


def _check_secret_reuse_confirmation(
    name: str,
    slot: ComposeSecretSlot,
    src_label: PreviewSource,
    src_cfg: EnvironmentConfigRevision,
    src_manifest: ReleaseManifest | None,
    prev_ref: str,
    item: EnvironmentSecretView,
    available_refs: tuple[str, ...],
) -> tuple[tuple[str, str] | None, MissingSecretSlot | None, SlotResolution]:
    """跨配置声明变更时核对密钥读取服务与槽位属性，有新增服务或属性变更时转为待确认。"""
    if src_manifest is None:
        return None, _missing_secret(name, slot, available_refs, "secret_confirmation_required"), SlotResolution(
            "confirmation_required", src_label, prev_ref, "secret_confirmation_required",
            available_refs, frozenset(slot.services),
        )
    authorized_services = _authorized_secret_services(src_cfg, src_manifest, prev_ref)
    new_services = frozenset(set(slot.services) - authorized_services)
    if new_services:
        return None, _missing_secret(name, slot, available_refs, "secret_recipient_confirmation_required"), SlotResolution(
            "confirmation_required", src_label, prev_ref, "secret_recipient_confirmation_required",
            available_refs, new_services,
        )
    prev_slot = src_manifest.runtime.secret_reference_contract.get(name)
    if (
        prev_slot is None
        or prev_slot.kind != slot.kind
        or prev_slot.target != slot.target
        or prev_slot.mode != slot.mode
        or (prev_slot.purpose or "") != (slot.purpose or "")
    ):
        return None, _missing_secret(name, slot, available_refs, "secret_slot_changed_confirmation_required"), SlotResolution(
            "confirmation_required", src_label, prev_ref, "secret_slot_changed_confirmation_required",
            available_refs, frozenset(slot.services),
        )
    return (prev_ref, item.content_sha256), None, SlotResolution("reused", src_label, prev_ref, None, available_refs)


def _resolve_single_secret(
    name: str,
    slot: ComposeSecretSlot,
    available_secrets: Mapping[str, EnvironmentSecretView],
    req_secrets: Mapping[str, str],
    ctx: _CompatibilityContext,
) -> tuple[tuple[str, str] | None, MissingSecretSlot | None, SlotResolution]:
    """解析单个密钥槽位：只复用已选定、未撤销且授权范围匹配的版本，不自动顶替同名新版。"""
    available_refs = _matching_secret_refs(available_secrets, name, slot)
    if name in req_secrets:
        ref = req_secrets[name]
        item = available_secrets.get(ref)
        if item is None:
            return None, _missing_secret(name, slot, available_refs, "secret_reference_unavailable"), SlotResolution(
                "invalid", "none", None, "secret_reference_unavailable", available_refs,
            )
        if item.kind != slot.kind:
            raise TaskBoundaryError("deployment_secret_kind_mismatch", status_code=422)
        return (ref, item.content_sha256), None, SlotResolution("reused", "adopted_config", ref, None, available_refs)

    candidate: tuple[PreviewSource, EnvironmentConfigRevision, ReleaseManifest | None, str] | None = None
    if ctx.adopted_config is not None and name in ctx.adopted_config.configuration.secret_refs:
        candidate = (ctx.adopted_source_label, ctx.adopted_config, ctx.adopted_manifest, ctx.adopted_config.configuration.secret_refs[name])
    elif ctx.live_config is not None and name in ctx.live_config.configuration.secret_refs:
        candidate = ("live_binding", ctx.live_config, ctx.live_manifest, ctx.live_config.configuration.secret_refs[name])
    if candidate is None:
        return None, _missing_secret(name, slot, available_refs, "secret_slot_required"), SlotResolution(
            "missing", "none", None, "secret_slot_required", available_refs,
        )

    src_label, src_cfg, src_manifest, prev_ref = candidate
    item = available_secrets.get(prev_ref)
    if item is None:
        return None, _missing_secret(name, slot, available_refs, "secret_reference_revoked"), SlotResolution(
            "invalid", "none", None, "secret_reference_revoked", available_refs,
        )
    if item.kind != slot.kind:
        return None, _missing_secret(name, slot, available_refs, "deployment_secret_kind_mismatch"), SlotResolution(
            "invalid", "none", None, "deployment_secret_kind_mismatch", available_refs,
        )
    if src_cfg.parameter_contract_digest == ctx.target_contract_digest:
        return (prev_ref, item.content_sha256), None, SlotResolution("reused", src_label, prev_ref, None, available_refs)
    return _check_secret_reuse_confirmation(name, slot, src_label, src_cfg, src_manifest, prev_ref, item, available_refs)


def _resolve_secret_slots(
    secret_contract: Mapping[str, ComposeSecretSlot],
    available_secrets: Mapping[str, EnvironmentSecretView],
    req_secrets: Mapping[str, str],
    ctx: _CompatibilityContext,
) -> tuple[dict[str, str], dict[str, str], list[MissingSecretSlot], dict[str, SlotResolution]]:
    resolved: dict[str, str] = {}
    digests: dict[str, str] = {}
    missing: list[MissingSecretSlot] = []
    resolutions: dict[str, SlotResolution] = {}
    for name in sorted(secret_contract):
        pair, miss, res = _resolve_single_secret(name, secret_contract[name], available_secrets, req_secrets, ctx)
        if pair is not None:
            resolved[name], digests[name] = pair
        if miss is not None:
            missing.append(miss)
        resolutions[name] = res
    return resolved, digests, missing, resolutions


def _missing_config_file(
    name: str, slot: ComposeEnvConfigFileSlot, matching_ids: tuple[str, ...], reason: str,
) -> MissingConfigFileSlot:
    return MissingConfigFileSlot(
        name=name, services=slot.services, target=slot.target, mode=slot.mode,
        available_file_version_ids=matching_ids, reason=reason,
    )


def _check_config_file_reuse(
    name: str,
    slot: ComposeEnvConfigFileSlot,
    config_file_map: Mapping[str, EnvironmentConfigFileView],
    src_label: PreviewSource,
    src_cfg: EnvironmentConfigRevision,
    src_manifest: ReleaseManifest | None,
    prev_ref: EnvironmentConfigFileRef,
    matching_ids: tuple[str, ...],
    target_contract_digest: str,
) -> tuple[EnvironmentConfigFileRef | None, MissingConfigFileSlot | None, SlotResolution]:
    """核对候选托管配置文件的完整性、路径、权限与读取服务范围。"""
    item = config_file_map.get(prev_ref.file_version_id)
    if item is None or item.content_sha256 != prev_ref.content_sha256:
        return None, _missing_config_file(name, slot, matching_ids, "config_file_unavailable"), SlotResolution(
            "invalid", "none", None, "config_file_unavailable", matching_ids,
        )
    if src_cfg.parameter_contract_digest == target_contract_digest:
        return prev_ref, None, SlotResolution("reused", src_label, prev_ref.file_version_id, None, matching_ids)
    prev_slot = src_manifest.runtime.config_file_contract.get(name) if src_manifest is not None else None
    if (
        prev_slot is not None
        and prev_slot.target == slot.target
        and prev_slot.mode == slot.mode
        and (prev_slot.purpose or "") == (slot.purpose or "")
        and set(slot.services) <= set(prev_slot.services)
    ):
        return prev_ref, None, SlotResolution("reused", src_label, prev_ref.file_version_id, None, matching_ids)
    return None, _missing_config_file(name, slot, matching_ids, "config_file_confirmation_required"), SlotResolution(
        "confirmation_required", src_label, prev_ref.file_version_id, "config_file_confirmation_required",
        matching_ids, frozenset(slot.services),
    )


def _resolve_single_config_file(
    name: str,
    slot: ComposeEnvConfigFileSlot,
    config_file_map: Mapping[str, EnvironmentConfigFileView],
    req_configs: Mapping[str, EnvironmentConfigFileRef],
    cleared_files: set[str],
    ctx: _CompatibilityContext,
) -> tuple[EnvironmentConfigFileRef | None, MissingConfigFileSlot | None, SlotResolution]:
    """解析单个托管配置文件槽位：支持卸下可选项，只复用路径、权限和服务范围兼容的已选版本。"""
    matching_ids = _matching_config_file_ids(config_file_map, name, slot.source_name)
    if name in cleared_files:
        return None, None, SlotResolution("unmounted", "none", None, None, matching_ids)
    if name in req_configs:
        ref = req_configs[name]
        item = config_file_map.get(ref.file_version_id)
        if item is None or item.content_sha256 != ref.content_sha256:
            return None, _missing_config_file(name, slot, matching_ids, "config_file_unavailable"), SlotResolution(
                "invalid", "none", None, "config_file_unavailable", matching_ids,
            )
        return ref, None, SlotResolution("reused", "adopted_config", ref.file_version_id, None, matching_ids)

    adopted_unmounted = (
        not slot.required
        and ctx.adopted_config is not None
        and name not in ctx.adopted_config.configuration.config_files
        and (
            ctx.adopted_config.parameter_contract_digest == ctx.target_contract_digest
            or (ctx.adopted_manifest is not None and name in ctx.adopted_manifest.runtime.config_file_contract)
        )
    )
    if adopted_unmounted:
        return None, None, SlotResolution("unmounted", "none", None, None, matching_ids)

    candidate: tuple[PreviewSource, EnvironmentConfigRevision, ReleaseManifest | None, EnvironmentConfigFileRef] | None = None
    if ctx.adopted_config is not None and name in ctx.adopted_config.configuration.config_files:
        candidate = (ctx.adopted_source_label, ctx.adopted_config, ctx.adopted_manifest, ctx.adopted_config.configuration.config_files[name])
    elif ctx.live_config is not None and name in ctx.live_config.configuration.config_files:
        candidate = ("live_binding", ctx.live_config, ctx.live_manifest, ctx.live_config.configuration.config_files[name])
    if candidate is None:
        if slot.required:
            return None, _missing_config_file(name, slot, matching_ids, "config_file_required"), SlotResolution(
                "missing", "none", None, "config_file_required", matching_ids,
            )
        return None, None, SlotResolution("unmounted", "none", None, None, matching_ids)

    src_label, src_cfg, src_manifest, prev_ref = candidate
    return _check_config_file_reuse(
        name, slot, config_file_map, src_label, src_cfg, src_manifest, prev_ref, matching_ids, ctx.target_contract_digest,
    )


def _resolve_config_file_slots(
    config_contract: Mapping[str, ComposeEnvConfigFileSlot],
    config_file_map: Mapping[str, EnvironmentConfigFileView],
    req_configs: Mapping[str, EnvironmentConfigFileRef],
    cleared_files: set[str],
    ctx: _CompatibilityContext,
) -> tuple[dict[str, EnvironmentConfigFileRef], list[MissingConfigFileSlot], dict[str, SlotResolution]]:
    resolved: dict[str, EnvironmentConfigFileRef] = {}
    missing: list[MissingConfigFileSlot] = []
    resolutions: dict[str, SlotResolution] = {}
    for name in sorted(config_contract):
        ref, miss, res = _resolve_single_config_file(
            name, config_contract[name], config_file_map, req_configs, cleared_files, ctx,
        )
        if ref is not None:
            resolved[name] = ref
        if miss is not None:
            missing.append(miss)
        resolutions[name] = res
    return resolved, missing, resolutions


def analyze_config_compatibility(
    manifest: ReleaseManifest,
    adopted_config: EnvironmentConfigRevision | None,
    available_secrets: Mapping[str, EnvironmentSecretView],
    available_config_files: Mapping[str, EnvironmentConfigFileView] = (),
    *,
    live_config: EnvironmentConfigRevision | None = None,
    adopted_manifest: ReleaseManifest | None = None,
    live_manifest: ReleaseManifest | None = None,
    requested_parameters: Mapping[str, str] | None = None,
    requested_secret_refs: Mapping[str, str] | None = None,
    requested_config_files: Mapping[str, EnvironmentConfigFileRef] | None = None,
    clear_config_files: Sequence[str] = (),
) -> CompatibilityAnalysis:
    """对照 Release 声明、已采用与线上配置及环境凭据，计算兼容配置或待补待确认项。"""
    req_params = dict(requested_parameters or {})
    req_secrets = dict(requested_secret_refs or {})
    req_configs = dict(requested_config_files or {})
    cleared_files = set(clear_config_files or ())
    config_file_map = dict(available_config_files) if isinstance(available_config_files, Mapping) else {}
    param_contract = manifest.runtime.parameter_contract
    secret_contract = manifest.runtime.secret_reference_contract
    config_contract = manifest.runtime.config_file_contract

    if (
        set(req_params) - set(param_contract)
        or set(req_secrets) - set(secret_contract)
        or set(req_configs) - set(config_contract)
        or cleared_files - set(config_contract)
        or (cleared_files & set(req_configs))
        or any(config_contract[name].required for name in cleared_files)
    ):
        raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)

    same_adopted_and_live = (
        adopted_config is not None
        and live_config is not None
        and adopted_config.configuration.config_revision_id == live_config.configuration.config_revision_id
    )
    ctx = _CompatibilityContext(
        target_contract_digest=parameter_contract_digest(manifest.runtime),
        adopted_source_label="live_binding" if same_adopted_and_live else "adopted_config",
        adopted_config=adopted_config,
        live_config=live_config,
        adopted_manifest=adopted_manifest,
        live_manifest=live_manifest,
    )

    resolved_params, missing_params, param_resolutions = _resolve_parameter_slots(param_contract, req_params, ctx)
    resolved_secrets, resolved_secret_digests, missing_secrets, secret_resolutions = _resolve_secret_slots(
        secret_contract, available_secrets, req_secrets, ctx,
    )
    resolved_configs, missing_configs, config_resolutions = _resolve_config_file_slots(
        config_contract, config_file_map, req_configs, cleared_files, ctx,
    )

    return CompatibilityAnalysis(
        parameters=resolved_params,
        secret_refs=resolved_secrets,
        secret_digests=resolved_secret_digests,
        config_files=resolved_configs,
        missing_parameters=tuple(missing_params),
        missing_secret_slots=tuple(missing_secrets),
        missing_config_files=tuple(missing_configs),
        parameter_resolutions=param_resolutions,
        secret_resolutions=secret_resolutions,
        config_file_resolutions=config_resolutions,
    )
