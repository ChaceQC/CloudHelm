"""一步式部署计划准备、只读配置预览、缺配置待办持久化与部署预检。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, timedelta
import hashlib
from typing import Literal
from uuid import uuid4

from sqlalchemy import BigInteger, cast, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.artifacts.locations import resolve_artifact_delivery_routes
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError
from modules.delivery.compose_fields import validate_parameter_value
from modules.delivery.deployment_planning import create_plan
from modules.delivery.deployment_readiness import inspect_delivery, review_readiness
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
    environment_configs,
)
from modules.delivery.environment_commands import create_config
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.environment_state import resolve_environment_runtime
from modules.maintenance.conflicts import environment_operation_conflict
from modules.releases.validation_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.remote_capacity import remaining_target_capacity, target_capacity
from modules.delivery.target_facts import fresh_target, read_target, target_reconciliation_pending
from modules.projects.tables import project_deliveries, projects
from modules.releases.tables import releases
from modules.releases.validity import require_release_valid
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.prepare import (
    EnvironmentConfigPreview,
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
    PrepareDeploymentHttpResult,
    PrepareDeploymentRequest,
    PrepareDeploymentResult,
    ServiceConfigPreviewItem,
)
from packages.contracts.deployments.readiness import DeploymentReadiness
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentConfigRevision, ReleaseManifest
from packages.contracts.deployments.requests import (
    CreateDeploymentPlanRequest,
    CreateEnvironmentConfigRequest,
    DeliveryCommandBody,
    DeliveryCommandResult,
)
from packages.contracts.deployments.secrets import EnvironmentConfigFileView, EnvironmentSecretView
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.releases.compose import (
    ComposeEnvironmentConfig,
    ComposeParameterSlot,
    ComposeSecretSlot,
    EnvironmentConfigFileRef,
)

DEPLOYMENT_PREPARE_SCHEMA = "deployment-prepare-r1"
_READINESS_EVENT = "deployment.readiness_checked"
_READINESS_SCHEMA = "deployment-readiness-r1"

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


def make_config_todo_id(delivery_id: str | None, binding_id: str, release_id: str) -> str:
    """按交付、环境和发布版本生成确定的缺配置待办 ID。"""
    key = f"{delivery_id or 'manual'}:{binding_id}:{release_id}"
    return "cfg-todo-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def format_missing_config_summary(
    environment_id: str,
    release_id: str,
    *,
    missing_resources: bool,
    missing_parameters: Sequence[MissingParameterSlot],
    missing_secret_slots: Sequence[MissingSecretSlot],
    missing_config_files: Sequence[MissingConfigFileSlot],
) -> str:
    parts: list[str] = []
    if missing_resources:
        parts.append("资源配额")
    if missing_parameters:
        parts.append(f"{len(missing_parameters)} 个必填参数")
    if missing_secret_slots:
        parts.append(f"{len(missing_secret_slots)} 个密钥槽位")
    if missing_config_files:
        parts.append(f"{len(missing_config_files)} 个环境配置文件")
    detail = "、".join(parts) if parts else "运行配置"
    text = f"环境 {environment_id} 准备版本 {release_id} 缺少或需确认{detail}，补齐并采用后将继续部署。"
    return text if len(text) <= 512 else text[:511] + "…"


def upsert_config_todo_in_uow(
    connection,
    *,
    project_id: str,
    delivery_id: str | None,
    binding_id: str,
    release_id: str,
    config_revision_id: str | None,
    source_command_id: str | None,
    missing_resources: bool,
    missing_parameters: Sequence[MissingParameterSlot],
    missing_secret_slots: Sequence[MissingSecretSlot],
    missing_config_files: Sequence[MissingConfigFileSlot],
    summary: str,
) -> str:
    """幂等写入或刷新打开中的缺配置待办，避免被后续新版本覆盖或隐藏。"""
    todo_id = make_config_todo_id(delivery_id, binding_id, release_id)
    missing_payload = {
        "missing_resources": bool(missing_resources),
        "missing_parameters": [item.model_dump(mode="json") for item in missing_parameters],
        "missing_secret_slots": [item.model_dump(mode="json") for item in missing_secret_slots],
        "missing_config_files": [item.model_dump(mode="json") for item in missing_config_files],
        "summary": summary[:512],
    }
    now = connection.scalar(select(func.clock_timestamp()))
    stmt = pg_insert(delivery_config_todos).values(
        todo_id=todo_id,
        project_id=project_id,
        delivery_id=delivery_id,
        binding_id=binding_id,
        release_id=release_id,
        state="open",
        config_revision_id=config_revision_id,
        resolved_config_revision_id=None,
        missing_json=missing_payload,
        source_command_id=source_command_id,
        created_at=now,
        updated_at=now,
        resolved_at=None,
    ).on_conflict_do_update(
        index_elements=[delivery_config_todos.c.todo_id],
        set_={
            "state": "open",
            "config_revision_id": config_revision_id,
            "resolved_config_revision_id": None,
            "missing_json": missing_payload,
            "source_command_id": source_command_id,
            "updated_at": now,
            "resolved_at": None,
        },
    )
    connection.execute(stmt)
    return todo_id


def resolve_config_todos_in_uow(
    connection,
    *,
    project_id: str,
    delivery_id: str | None,
    binding_id: str,
    release_id: str,
    resolved_config_revision_id: str,
) -> None:
    """部署计划生成后，将同交付、环境和版本下打开中的缺配置待办置为 resolved。"""
    todo_id = make_config_todo_id(delivery_id, binding_id, release_id)
    now = connection.scalar(select(func.clock_timestamp()))
    connection.execute(
        update(delivery_config_todos)
        .where(
            delivery_config_todos.c.project_id == project_id,
            delivery_config_todos.c.todo_id == todo_id,
            delivery_config_todos.c.state == "open",
        )
        .values(
            state="resolved",
            resolved_config_revision_id=resolved_config_revision_id,
            resolved_at=now,
            updated_at=now,
        )
    )


def latest_plan_readiness(connection, project_id: str, plan_id: str) -> DeploymentReadiness | None:
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
        event_log.c.event_type == _READINESS_EVENT,
    ).order_by(event_log.c.aggregate_version.desc(), event_log.c.created_at.desc()).limit(1))
    return DeploymentReadiness.model_validate(payload) if payload is not None else None


def record_plan_readiness(
    uow: UnitOfWork, project_id: str, plan_id: str, command_id: str, readiness: DeploymentReadiness,
) -> None:
    current = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "deployment_plan",
        event_log.c.aggregate_id == plan_id,
    ))
    append_event(
        uow.connection,
        event_id="readiness-" + uuid4().hex,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="deployment_plan",
        aggregate_id=plan_id,
        aggregate_version=(current or 0) + 1,
        event_type=_READINESS_EVENT,
        schema_version=_READINESS_SCHEMA,
        payload=readiness,
    )


def adopted_binding_config(
    connection,
    project_id: str,
    binding_id: str,
    adopted_revision: int,
    *,
    config_revision_id: str | None = None,
) -> EnvironmentConfigRevision | None:
    """只读取环境当前已采用的配置修订号对应记录，不拾取未采用草稿。"""
    if config_revision_id:
        return read_object(connection, project_id, "configuration", config_revision_id).value
    if not adopted_revision or adopted_revision <= 0:
        return None
    cfg = environment_configs.c
    config_id = connection.scalar(
        select(cfg.config_revision_id)
        .where(
            cfg.project_id == project_id,
            cfg.value_json["binding_id"].astext == binding_id,
            cast(cfg.value_json["revision"].astext, BigInteger) == adopted_revision,
        )
        .order_by(cfg.created_at.desc(), cfg.config_revision_id.desc())
        .limit(1)
    )
    if not config_id:
        return None
    return read_object(connection, project_id, "configuration", config_id).value


def live_binding_config(
    connection, project_id: str, live_config_id: str | None,
) -> EnvironmentConfigRevision | None:
    """读取环境线上当前绑定的配置修订。"""
    if not live_config_id:
        return None
    return read_object(connection, project_id, "configuration", live_config_id).value


def _resolve_manifest_for_config(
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
    # 优先从使用过该配置修订的部署计划反查其绑定 Release。
    plan_release_id = connection.scalar(
        select(deployment_plans.c.value_json["release_id"].astext)
        .where(
            deployment_plans.c.project_id == project_id,
            deployment_plans.c.value_json["configuration"]["configuration"]["config_revision_id"].astext
            == config.configuration.config_revision_id,
        )
        .order_by(deployment_plans.c.created_at.desc())
        .limit(1)
    )
    if plan_release_id:
        return read_object(connection, project_id, "release", plan_release_id).value
    # 回退在近期 Release 中匹配同一参数契约摘要，用于核对旧配置授权过哪些服务读取密钥。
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
        name=name,
        services=slot.services,
        kind=slot.kind,
        allowed_values=slot.allowed_values,
        pattern=slot.pattern,
        min_length=slot.min_length,
        max_length=slot.max_length,
        min_value=slot.min_value,
        max_value=slot.max_value,
        allowed_schemes=slot.allowed_schemes,
        reason=reason,
    )


def _matching_secret_refs(
    available_secrets: Mapping[str, EnvironmentSecretView],
    slot_name: str,
    slot: ComposeSecretSlot,
) -> tuple[str, ...]:
    preferred_names = {slot_name}
    if slot.source_name:
        preferred_names.add(slot.source_name)
    same_kind = [item for item in available_secrets.values() if item.kind == slot.kind]
    same_kind.sort(
        key=lambda item: (0 if item.name in preferred_names else 1, item.name, -item.version, item.secret_ref),
    )
    return tuple(item.secret_ref for item in same_kind[:64])


def _matching_config_file_ids(
    config_file_map: Mapping[str, EnvironmentConfigFileView],
    slot_name: str,
    source_name: str | None,
) -> tuple[str, ...]:
    preferred_names = {slot_name}
    if source_name:
        preferred_names.add(source_name)
    items = list(config_file_map.values())
    items.sort(
        key=lambda item: (
            0 if item.slot_name in preferred_names else 1,
            item.slot_name,
            -item.version,
            item.file_version_id,
        ),
    )
    return tuple(item.file_version_id for item in items[:64])


def _authorized_secret_services(
    config: EnvironmentConfigRevision,
    source_manifest: ReleaseManifest,
    secret_ref: str,
) -> set[str]:
    services: set[str] = set()
    for slot_name, slot in source_manifest.runtime.secret_reference_contract.items():
        if config.configuration.secret_refs.get(slot_name) == secret_ref:
            services.update(slot.services)
    return services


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
    """对照 Release 声明、已采用/线上配置与环境凭据计算兼容配置或待补/待确认项。

    严格规则：
    1. 绝不从 manifest.verification_configuration 借用隔离测试参数；
    2. 绝不自动拿同名同类型最新版本顶替缺失或已撤销的密钥、配置文件；
    3. 若新版本让原未授权的新服务开始读取某密钥，标为待确认而非自动沿用。
    """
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

    target_contract_digest = parameter_contract_digest(manifest.runtime)
    same_adopted_and_live = (
        adopted_config is not None
        and live_config is not None
        and adopted_config.configuration.config_revision_id == live_config.configuration.config_revision_id
    )
    adopted_source_label: PreviewSource = "live_binding" if same_adopted_and_live else "adopted_config"

    # 1. 普通参数：请求显式值 -> 已采用配置修订 -> 线上绑定 -> 声明允许的默认值（不再借用验证配置）
    resolved_params: dict[str, str] = {}
    missing_params: list[MissingParameterSlot] = []
    param_resolutions: dict[str, SlotResolution] = {}
    for name in sorted(param_contract):
        slot = param_contract[name]
        if name in req_params:
            if _parameter_error(slot, req_params[name]) is not None:
                raise TaskBoundaryError("deployment_configuration_invalid", status_code=422)
            resolved_params[name] = req_params[name]
            param_resolutions[name] = SlotResolution(
                status="reused", value_source="adopted_config", next_value=req_params[name],
            )
            continue
        if adopted_config is not None and name in adopted_config.configuration.parameters:
            prev_val = adopted_config.configuration.parameters[name]
            err = _parameter_error(slot, prev_val)
            if err is None:
                resolved_params[name] = prev_val
                param_resolutions[name] = SlotResolution(
                    status="reused", value_source=adopted_source_label, next_value=prev_val,
                )
            else:
                missing_params.append(_missing_parameter(name, slot, err))
                param_resolutions[name] = SlotResolution(
                    status="invalid", value_source="none", next_value=None, reason=err,
                )
            continue
        if live_config is not None and name in live_config.configuration.parameters:
            live_val = live_config.configuration.parameters[name]
            err = _parameter_error(slot, live_val)
            if err is None:
                resolved_params[name] = live_val
                param_resolutions[name] = SlotResolution(
                    status="reused", value_source="live_binding", next_value=live_val,
                )
            else:
                missing_params.append(_missing_parameter(name, slot, err))
                param_resolutions[name] = SlotResolution(
                    status="invalid", value_source="none", next_value=None, reason=err,
                )
            continue
        if slot.default is not None:
            err = _parameter_error(slot, slot.default)
            if err is None:
                resolved_params[name] = slot.default
                default_src: PreviewSource = (
                    "compose_interpolation" if slot.default_source == "compose_interpolation" else "declared_default"
                )
                param_resolutions[name] = SlotResolution(
                    status="defaulted", value_source=default_src, next_value=slot.default,
                )
            else:
                missing_params.append(_missing_parameter(name, slot, err))
                param_resolutions[name] = SlotResolution(
                    status="invalid", value_source="none", next_value=None, reason=err,
                )
            continue
        missing_params.append(_missing_parameter(name, slot, "parameter_required"))
        param_resolutions[name] = SlotResolution(
            status="missing", value_source="none", next_value=None, reason="parameter_required",
        )

    # 2. 密钥槽位：只复用已选定、未撤销且用途/服务/路径/权限匹配的版本，绝不自动顶替同名新版
    resolved_secrets: dict[str, str] = {}
    resolved_secret_digests: dict[str, str] = {}
    missing_secrets: list[MissingSecretSlot] = []
    secret_resolutions: dict[str, SlotResolution] = {}

    for name in sorted(secret_contract):
        slot = secret_contract[name]
        available_refs = _matching_secret_refs(available_secrets, name, slot)
        if name in req_secrets:
            ref = req_secrets[name]
            item = available_secrets.get(ref)
            if item is None:
                missing_secrets.append(MissingSecretSlot(
                    name=name, services=slot.services, kind=slot.kind, target=slot.target,
                    available_secret_refs=available_refs, reason="secret_reference_unavailable",
                ))
                secret_resolutions[name] = SlotResolution(
                    status="invalid", value_source="none", next_value=None,
                    reason="secret_reference_unavailable", available_refs=available_refs,
                )
                continue
            if item.kind != slot.kind:
                raise TaskBoundaryError("deployment_secret_kind_mismatch", status_code=422)
            resolved_secrets[name] = ref
            resolved_secret_digests[name] = item.content_sha256
            secret_resolutions[name] = SlotResolution(
                status="reused", value_source="adopted_config", next_value=ref, available_refs=available_refs,
            )
            continue

        candidate_source: tuple[PreviewSource, EnvironmentConfigRevision, ReleaseManifest | None, str] | None = None
        if adopted_config is not None and name in adopted_config.configuration.secret_refs:
            candidate_source = (
                adopted_source_label, adopted_config, adopted_manifest, adopted_config.configuration.secret_refs[name],
            )
        elif live_config is not None and name in live_config.configuration.secret_refs:
            candidate_source = (
                "live_binding", live_config, live_manifest, live_config.configuration.secret_refs[name],
            )

        if candidate_source is None:
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="secret_slot_required",
            ))
            secret_resolutions[name] = SlotResolution(
                status="missing", value_source="none", next_value=None,
                reason="secret_slot_required", available_refs=available_refs,
            )
            continue

        src_label, src_cfg, src_manifest, prev_ref = candidate_source
        item = available_secrets.get(prev_ref)
        if item is None:
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="secret_reference_revoked",
            ))
            secret_resolutions[name] = SlotResolution(
                status="invalid", value_source="none", next_value=None,
                reason="secret_reference_revoked", available_refs=available_refs,
            )
            continue
        if item.kind != slot.kind:
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="deployment_secret_kind_mismatch",
            ))
            secret_resolutions[name] = SlotResolution(
                status="invalid", value_source="none", next_value=None,
                reason="deployment_secret_kind_mismatch", available_refs=available_refs,
            )
            continue

        if src_cfg.parameter_contract_digest == target_contract_digest:
            resolved_secrets[name] = prev_ref
            resolved_secret_digests[name] = item.content_sha256
            secret_resolutions[name] = SlotResolution(
                status="reused", value_source=src_label, next_value=prev_ref, available_refs=available_refs,
            )
            continue

        if src_manifest is None:
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="secret_confirmation_required",
            ))
            secret_resolutions[name] = SlotResolution(
                status="confirmation_required", value_source=src_label, next_value=prev_ref,
                reason="secret_confirmation_required", available_refs=available_refs,
                new_services=frozenset(slot.services),
            )
            continue

        authorized_services = _authorized_secret_services(src_cfg, src_manifest, prev_ref)
        new_services = frozenset(set(slot.services) - authorized_services)
        prev_slot = src_manifest.runtime.secret_reference_contract.get(name)
        if new_services:
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="secret_recipient_confirmation_required",
            ))
            secret_resolutions[name] = SlotResolution(
                status="confirmation_required", value_source=src_label, next_value=prev_ref,
                reason="secret_recipient_confirmation_required", available_refs=available_refs,
                new_services=new_services,
            )
            continue
        if (
            prev_slot is None
            or prev_slot.kind != slot.kind
            or prev_slot.target != slot.target
            or prev_slot.mode != slot.mode
            or (prev_slot.purpose or "") != (slot.purpose or "")
        ):
            missing_secrets.append(MissingSecretSlot(
                name=name, services=slot.services, kind=slot.kind, target=slot.target,
                available_secret_refs=available_refs, reason="secret_slot_changed_confirmation_required",
            ))
            secret_resolutions[name] = SlotResolution(
                status="confirmation_required", value_source=src_label, next_value=prev_ref,
                reason="secret_slot_changed_confirmation_required", available_refs=available_refs,
                new_services=frozenset(slot.services),
            )
            continue

        resolved_secrets[name] = prev_ref
        resolved_secret_digests[name] = item.content_sha256
        secret_resolutions[name] = SlotResolution(
            status="reused", value_source=src_label, next_value=prev_ref, available_refs=available_refs,
        )

    # 3. 托管配置文件：只复用已选定且路径/权限/服务/用途匹配的版本，支持显式卸下可选项
    resolved_configs: dict[str, EnvironmentConfigFileRef] = {}
    missing_configs: list[MissingConfigFileSlot] = []
    config_resolutions: dict[str, SlotResolution] = {}
    for name in sorted(config_contract):
        slot = config_contract[name]
        matching_ids = _matching_config_file_ids(config_file_map, name, slot.source_name)
        if name in cleared_files:
            config_resolutions[name] = SlotResolution(
                status="unmounted", value_source="none", next_value=None, available_refs=matching_ids,
            )
            continue
        if name in req_configs:
            ref = req_configs[name]
            item = config_file_map.get(ref.file_version_id)
            if item is None or item.content_sha256 != ref.content_sha256:
                missing_configs.append(MissingConfigFileSlot(
                    name=name, services=slot.services, target=slot.target, mode=slot.mode,
                    available_file_version_ids=matching_ids, reason="config_file_unavailable",
                ))
                config_resolutions[name] = SlotResolution(
                    status="invalid", value_source="none", next_value=None,
                    reason="config_file_unavailable", available_refs=matching_ids,
                )
                continue
            resolved_configs[name] = ref
            config_resolutions[name] = SlotResolution(
                status="reused", value_source="adopted_config", next_value=ref.file_version_id,
                available_refs=matching_ids,
            )
            continue

        # 已采用配置修订已了解该可选槽位且明确未挂载时，不再从旧线上配置偷偷填回。
        adopted_explicitly_unmounted = (
            not slot.required
            and adopted_config is not None
            and name not in adopted_config.configuration.config_files
            and (
                adopted_config.parameter_contract_digest == target_contract_digest
                or (adopted_manifest is not None and name in adopted_manifest.runtime.config_file_contract)
            )
        )
        if adopted_explicitly_unmounted:
            config_resolutions[name] = SlotResolution(
                status="unmounted", value_source="none", next_value=None, available_refs=matching_ids,
            )
            continue

        candidate_file: tuple[PreviewSource, EnvironmentConfigRevision, ReleaseManifest | None, EnvironmentConfigFileRef] | None = None
        if adopted_config is not None and name in adopted_config.configuration.config_files:
            candidate_file = (
                adopted_source_label, adopted_config, adopted_manifest, adopted_config.configuration.config_files[name],
            )
        elif live_config is not None and name in live_config.configuration.config_files:
            candidate_file = (
                "live_binding", live_config, live_manifest, live_config.configuration.config_files[name],
            )

        if candidate_file is None:
            if slot.required:
                missing_configs.append(MissingConfigFileSlot(
                    name=name, services=slot.services, target=slot.target, mode=slot.mode,
                    available_file_version_ids=matching_ids, reason="config_file_required",
                ))
                config_resolutions[name] = SlotResolution(
                    status="missing", value_source="none", next_value=None,
                    reason="config_file_required", available_refs=matching_ids,
                )
            else:
                config_resolutions[name] = SlotResolution(
                    status="unmounted", value_source="none", next_value=None, available_refs=matching_ids,
                )
            continue

        src_label, src_cfg, src_manifest, prev_ref = candidate_file
        item = config_file_map.get(prev_ref.file_version_id)
        if item is None or item.content_sha256 != prev_ref.content_sha256:
            missing_configs.append(MissingConfigFileSlot(
                name=name, services=slot.services, target=slot.target, mode=slot.mode,
                available_file_version_ids=matching_ids, reason="config_file_unavailable",
            ))
            config_resolutions[name] = SlotResolution(
                status="invalid", value_source="none", next_value=None,
                reason="config_file_unavailable", available_refs=matching_ids,
            )
            continue

        if src_cfg.parameter_contract_digest == target_contract_digest:
            resolved_configs[name] = prev_ref
            config_resolutions[name] = SlotResolution(
                status="reused", value_source=src_label, next_value=prev_ref.file_version_id,
                available_refs=matching_ids,
            )
            continue

        prev_slot = src_manifest.runtime.config_file_contract.get(name) if src_manifest is not None else None
        if (
            prev_slot is not None
            and prev_slot.target == slot.target
            and prev_slot.mode == slot.mode
            and (prev_slot.purpose or "") == (slot.purpose or "")
            and set(slot.services) <= set(prev_slot.services)
        ):
            resolved_configs[name] = prev_ref
            config_resolutions[name] = SlotResolution(
                status="reused", value_source=src_label, next_value=prev_ref.file_version_id,
                available_refs=matching_ids,
            )
            continue

        missing_configs.append(MissingConfigFileSlot(
            name=name, services=slot.services, target=slot.target, mode=slot.mode,
            available_file_version_ids=matching_ids, reason="config_file_confirmation_required",
        ))
        config_resolutions[name] = SlotResolution(
            status="confirmation_required", value_source=src_label, next_value=prev_ref.file_version_id,
            reason="config_file_confirmation_required", available_refs=matching_ids,
            new_services=frozenset(slot.services),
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


def _preview_items(
    manifest: ReleaseManifest,
    analysis: CompatibilityAnalysis,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    *,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None = None,
) -> tuple[ServiceConfigPreviewItem, ...]:
    """按逐服务配置清单展开只读预览条目，混合态按各服务实际线上来源展示当前值，密钥和文件仅展示引用。"""
    runtime = manifest.runtime
    items: list[ServiceConfigPreviewItem] = []

    def _live_for_service(svc: str) -> tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]:
        if service_live_sources and svc in service_live_sources:
            return service_live_sources[svc]
        return live_config, live_manifest

    for slot_name, slot in sorted(runtime.parameter_contract.items()):
        res = analysis.parameter_resolutions[slot_name]
        for svc in slot.services:
            svc_live_cfg, _ = _live_for_service(svc)
            live_val = svc_live_cfg.configuration.parameters.get(slot_name) if svc_live_cfg is not None else None
            for env_name, _ in runtime._service_param_bindings(svc, slot_name, slot):
                items.append(ServiceConfigPreviewItem(
                    service=svc,
                    scope="runtime_parameter",
                    name=env_name,
                    source_name=slot_name,
                    target=None,
                    purpose=(slot.purpose or "")[:256],
                    required=slot.default is None,
                    status=res.status,
                    value_source=res.value_source,
                    current_value=live_val,
                    next_value=res.next_value,
                    reason=res.reason,
                    available_refs=(),
                ))

    for slot_name, slot in sorted(runtime.secret_reference_contract.items()):
        res = analysis.secret_resolutions[slot_name]
        scope = "runtime_secret_file" if slot.kind == "file" else "runtime_secret_env"
        for svc in slot.services:
            svc_live_cfg, svc_live_manifest = _live_for_service(svc)
            live_ref = svc_live_cfg.configuration.secret_refs.get(slot_name) if svc_live_cfg is not None else None
            live_authorized = (
                _authorized_secret_services(svc_live_cfg, svc_live_manifest, live_ref)
                if (svc_live_cfg is not None and svc_live_manifest is not None and live_ref is not None)
                else set()
            )
            svc_current = live_ref if (live_ref is not None and (not live_authorized or svc in live_authorized)) else None
            svc_status = res.status
            svc_reason = res.reason
            if (
                res.status == "confirmation_required"
                and res.reason == "secret_recipient_confirmation_required"
                and svc not in res.new_services
            ):
                svc_status = "reused"
                svc_reason = None
            if slot.kind == "env":
                for env_name, _ in runtime._service_secret_env_bindings(svc, slot_name, slot):
                    items.append(ServiceConfigPreviewItem(
                        service=svc,
                        scope=scope,
                        name=env_name,
                        source_name=slot_name,
                        target=None,
                        purpose=(slot.purpose or "")[:256],
                        required=True,
                        status=svc_status,
                        value_source=res.value_source,
                        current_value=svc_current,
                        next_value=res.next_value,
                        reason=svc_reason,
                        available_refs=res.available_refs,
                    ))
            else:
                items.append(ServiceConfigPreviewItem(
                    service=svc,
                    scope=scope,
                    name=slot.target,
                    source_name=slot_name,
                    target=slot.target,
                    purpose=(slot.purpose or "")[:256],
                    required=True,
                    status=svc_status,
                    value_source=res.value_source,
                    current_value=svc_current,
                    next_value=res.next_value,
                    reason=svc_reason,
                    available_refs=res.available_refs,
                ))

    for slot_name, slot in sorted(runtime.config_file_contract.items()):
        res = analysis.config_file_resolutions[slot_name]
        for svc in slot.services:
            svc_live_cfg, _ = _live_for_service(svc)
            live_file = svc_live_cfg.configuration.config_files.get(slot_name) if svc_live_cfg is not None else None
            live_file_id = live_file.file_version_id if live_file is not None else None
            items.append(ServiceConfigPreviewItem(
                service=svc,
                scope="runtime_config_file",
                name=slot.target,
                source_name=slot_name,
                target=slot.target,
                purpose=(slot.purpose or "")[:256],
                required=slot.required,
                status=res.status,
                value_source=res.value_source,
                current_value=live_file_id,
                next_value=res.next_value,
                reason=res.reason,
                available_refs=res.available_refs,
            ))

    scope_order = {
        "runtime_parameter": 0,
        "runtime_secret_env": 1,
        "runtime_secret_file": 2,
        "runtime_config_file": 3,
    }
    items.sort(key=lambda item: (item.service, scope_order[item.scope], item.name, item.source_name))
    return tuple(items[:256])


def _service_live_sources_from_runtime(
    connection,
    project_id: str,
    runtime,
) -> dict[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]]:
    """从 ENV-01 逐服务运行态加载各服务实际生效的配置修订与发布清单（支持混合态）。"""
    cfg_cache: dict[str, EnvironmentConfigRevision | None] = {}
    rel_cache: dict[str, ReleaseManifest | None] = {}
    result: dict[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] = {}
    for role, svc in runtime.services.items():
        if svc.status == "unverified" or svc.state == "missing":
            continue
        cfg = None
        if svc.origin_config_revision_id:
            if svc.origin_config_revision_id not in cfg_cache:
                try:
                    cfg_cache[svc.origin_config_revision_id] = read_object(
                        connection, project_id, "configuration", svc.origin_config_revision_id,
                    ).value
                except TaskBoundaryError:
                    cfg_cache[svc.origin_config_revision_id] = None
            cfg = cfg_cache[svc.origin_config_revision_id]
        rel = None
        if svc.origin_release_id:
            if svc.origin_release_id not in rel_cache:
                try:
                    rel_cache[svc.origin_release_id] = read_object(
                        connection, project_id, "release", svc.origin_release_id,
                    ).value
                except TaskBoundaryError:
                    rel_cache[svc.origin_release_id] = None
            rel = rel_cache[svc.origin_release_id]
        result[role] = (cfg, rel)
    return result


def preview_environment_config(
    connection,
    project_id: str,
    binding_id: str,
    release_id: str,
    *,
    delivery_id: str | None = None,
    config_revision_id: str | None = None,
) -> EnvironmentConfigPreview:
    """只读配置预览：不写库、不建计划或配置修订，目标节点离线时也可提前核对配置。"""
    row = connection.execute(
        select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)
    binding = EnvironmentBinding.model_validate(row["value_json"])
    manifest = read_object(connection, project_id, "release", release_id).value
    now = connection.scalar(select(func.clock_timestamp()))
    runtime = resolve_environment_runtime(connection, project_id, row, now)

    if config_revision_id is not None:
        adopted_cfg = read_object(connection, project_id, "configuration", config_revision_id).value
        if adopted_cfg.binding_id != binding_id:
            raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    else:
        adopted_cfg = adopted_binding_config(
            connection,
            project_id,
            binding_id,
            int(row["config_revision"]),
            config_revision_id=row["adopted_config_revision_id"],
        )

    confirmed_release_id = runtime.effective_release_id or row["confirmed_release_id"]
    confirmed_config_id = runtime.effective_config_revision_id or row["confirmed_config_revision_id"]
    live_cfg = live_binding_config(connection, project_id, confirmed_config_id)
    live_manifest = (
        read_object(connection, project_id, "release", confirmed_release_id).value
        if confirmed_release_id
        else None
    )
    service_live_sources = _service_live_sources_from_runtime(connection, project_id, runtime)
    adopted_manifest = _resolve_manifest_for_config(
        connection,
        project_id,
        adopted_cfg,
        target_manifest=manifest,
        live_release_id=confirmed_release_id,
        live_config_id=confirmed_config_id,
    )
    hub_secrets = active_binding_secrets(connection, project_id, binding_id)
    hub_config_files = binding_config_files(connection, project_id, binding_id)
    analysis = analyze_config_compatibility(
        manifest,
        adopted_cfg,
        hub_secrets,
        hub_config_files,
        live_config=live_cfg,
        adopted_manifest=adopted_manifest,
        live_manifest=live_manifest,
    )
    resources = deployment_resources(connection, project_id, adopted_cfg or live_cfg)
    available_cap = None
    try:
        target = read_target(connection, project_id, binding.target_id, binding.installation_id)
        _, available_cap = target_capacity(connection, target, exclude_binding_id=binding_id)
    except TaskBoundaryError:
        available_cap = None

    todo_query = select(delivery_config_todos.c.todo_id).where(
        delivery_config_todos.c.project_id == project_id,
        delivery_config_todos.c.binding_id == binding_id,
        delivery_config_todos.c.release_id == release_id,
        delivery_config_todos.c.state == "open",
    )
    if delivery_id is not None:
        todo_query = todo_query.where(delivery_config_todos.c.delivery_id == delivery_id)
    open_todo_id = connection.scalar(todo_query.order_by(delivery_config_todos.c.updated_at.desc()).limit(1))

    return EnvironmentConfigPreview(
        project_id=project_id,
        binding_id=binding_id,
        environment_id=binding.environment_id,
        release_id=release_id,
        delivery_id=delivery_id,
        live_release_id=runtime.effective_release_id,
        live_config_revision_id=runtime.effective_config_revision_id,
        adopted_config_revision_id=adopted_cfg.configuration.config_revision_id if adopted_cfg is not None else None,
        expected_config_revision=int(row["config_revision"]),
        compatible=bool(analysis.compatible and resources is not None),
        missing_resources=resources is None,
        items=_preview_items(
            manifest,
            analysis,
            live_cfg,
            live_manifest,
            service_live_sources=service_live_sources,
        ),
        missing_parameters=analysis.missing_parameters,
        missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
        resources=resources,
        available_capacity=available_cap,
        todo_id=open_todo_id,
    )


def _find_reusable_plan(
    connection,
    project_id: str,
    binding_id: str,
    release_id: str,
    config_revision_id: str,
    expected_state_digest: str,
    target,
    authorization,
    now,
    *,
    delivery_id: str | None = None,
    recovery_of,
    registry_sources,
    allow_database_restart: bool,
):
    plans, approvals = deployment_plans.c, deployment_approvals.c
    delivery_filter = (
        plans.delivery_id == delivery_id
        if delivery_id is not None
        else plans.delivery_id.is_(None)
    )
    plan_ids = connection.scalars(
        select(plans.plan_id)
        .outerjoin(deployment_approvals, approvals.plan_id == plans.plan_id)
        .where(
            plans.project_id == project_id,
            approvals.plan_id.is_(None),
            delivery_filter,
            plans.value_json["binding"]["binding_id"].astext == binding_id,
            plans.value_json["release_id"].astext == release_id,
        )
        .order_by(plans.created_at.desc(), plans.plan_id.desc())
        .limit(8)
    ).all()
    for plan_id in plan_ids:
        plan_obj = read_object(connection, project_id, "plan", plan_id)
        plan = plan_obj.value
        if (
            plan.configuration.configuration.config_revision_id == config_revision_id
            and plan.expected_state_digest == expected_state_digest
            and plan.executor_instance == target.executor_instance
            and plan.generation == target.generation
            and plan.platform == target.platform
            and plan.docker_identity_kind == target.docker_identity_kind
            and plan.policy_revision == authorization.policy_revision
            and plan.authorization_revision == authorization.permission_revision
            and plan.recovery_of == recovery_of
            and not plan.rollback_skip_migrations
            and plan.rollback_source_deployment_id is None
            and plan.registry_sources == registry_sources
            and plan.allow_database_restart == allow_database_restart
            and plan.start_before > now + timedelta(minutes=15)
        ):
            return plan_obj
    return None


def _prepare_envelope(context, binding_id: str, request: PrepareDeploymentRequest, idempotency_key: str):
    from modules.identity.actors import AuthoritativeResource

    resource = AuthoritativeResource(context.project_id, "project", context.project_id)
    intent = CommandIntent(
        request_schema_revision=DEPLOYMENT_PREPARE_SCHEMA,
        caller=context.actor.principal,
        scope=resource.scope,
        target=resource.target_scope,
        action=context.authorization.envelope.action,
        expected_resource_revision=0,
    )
    context.envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(
            intent,
            DeliveryCommandBody(target_id=binding_id, request=request.model_dump(mode="json")),
        ),
    )
    existing = lock_and_get(context.uow.connection, context.envelope)
    if existing is not None:
        return PrepareDeploymentHttpResult(
            status_code=existing.status_code,
            body=PrepareDeploymentResult.model_validate(existing.result),
        )
    return None


def deployment_resources(connection, project_id, prev_config) -> ResourceVector | None:
    if prev_config is not None:
        return prev_config.resources
    default = connection.scalar(select(projects.c.delivery_policy["default_resources"]).where(
        projects.c.project_id == project_id,
    ))
    return ResourceVector.model_validate(default) if default is not None else None


def _ensure_config_revision(
    context,
    row,
    binding_id: str,
    manifest: ReleaseManifest,
    adopted_config: EnvironmentConfigRevision | None,
    analysis: CompatibilityAnalysis,
    resources: ResourceVector,
    *,
    clear_config_files: tuple[str, ...] = (),
) -> str:
    contract_digest = parameter_contract_digest(manifest.runtime)
    if (
        adopted_config is not None
        and adopted_config.revision == row["config_revision"]
        and adopted_config.parameter_contract_digest == contract_digest
        and adopted_config.configuration.parameters == analysis.parameters
        and adopted_config.configuration.secret_refs == analysis.secret_refs
        and adopted_config.configuration.config_files == analysis.config_files
        and adopted_config.secret_digests == analysis.secret_digests
        and adopted_config.resources == resources
    ):
        return adopted_config.configuration.config_revision_id
    sig = delivery_digest({
        "binding_id": binding_id,
        "revision": row["config_revision"] + 1,
        "contract": contract_digest,
        "parameters": analysis.parameters,
        "secret_refs": analysis.secret_refs,
        "secret_digests": analysis.secret_digests,
        "config_files": {k: v.model_dump(mode="json") for k, v in analysis.config_files.items()},
        "resources": resources.model_dump(mode="json"),
    })
    cfg_id = "cfg-" + sig[7:31]
    created = create_config(
        context,
        binding_id,
        CreateEnvironmentConfigRequest(
            release_id=manifest.release_id,
            expected_config_revision=row["config_revision"],
            configuration=ComposeEnvironmentConfig(
                config_revision_id=cfg_id,
                parameters=analysis.parameters,
                secret_refs=analysis.secret_refs,
                config_files=analysis.config_files,
            ),
            resources=resources,
            clear_config_files=clear_config_files,
        ),
        resume_todos=False,
    )
    return created.object_id


def append_config_needed_event(
    uow: UnitOfWork,
    project_id: str,
    binding_id: str,
    result: PrepareDeploymentResult,
) -> None:
    current = uow.connection.scalar(select(func.max(event_log.c.aggregate_version)).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "delivery_config",
        event_log.c.aggregate_id == binding_id,
    ))
    append_event(
        uow.connection,
        command_id=result.command_id,
        project_id=project_id,
        aggregate_kind="delivery_config",
        aggregate_id=binding_id,
        aggregate_version=(current or 0) + 1,
        event_type="delivery.config_needed",
        schema_version=DEPLOYMENT_PREPARE_SCHEMA,
        payload=result,
    )


_append_config_needed_event = append_config_needed_event


def prepare_deployment(
    engine, control_engine, actor, project_id: str, binding_id: str,
    request: PrepareDeploymentRequest, *, idempotency_key: str,
) -> PrepareDeploymentHttpResult:
    """按已采用/线上配置与环境凭据计算兼容配置，缺项时写入持久化待办，齐全时生成部署计划。"""
    from modules.delivery.deployment_application import DELIVERY_EVENT_SCHEMA, delivery_context

    if type(request) is not PrepareDeploymentRequest:
        raise TaskBoundaryError("delivery_request_invalid", status_code=422)

    with UnitOfWork(control_engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        manifest = read_object(uow.connection, project_id, "release", request.release_id).value
        binding_json = uow.connection.scalar(select(environment_bindings.c.value_json).where(
            environment_bindings.c.binding_id == binding_id,
            environment_bindings.c.project_id == project_id,
        ))
        if binding_json is None:
            raise TaskBoundaryError("environment_binding_not_found", status_code=404)
        binding_preview = EnvironmentBinding.model_validate(binding_json)
        target_preview = read_target(
            uow.connection, project_id, binding_preview.target_id, binding_preview.installation_id,
        )
        registry_roles = {item.role for item in request.registry_sources}
        archive_artifacts = tuple(item for item in manifest.artifacts if item.role not in registry_roles)
        resolved_routes = ()
        if archive_artifacts:
            resolution = resolve_artifact_delivery_routes(
                uow.connection,
                project_id,
                archive_artifacts,
                installation_id=binding_preview.installation_id,
                target_platform=target_preview.platform,
            )
            if resolution.ok:
                resolved_routes = resolution.routes

    checks = inspect_delivery(
        manifest,
        request.registry_sources,
        artifact_routes=resolved_routes,
        target_platform=target_preview.platform,
    )

    with UnitOfWork(engine) as uow:
        context = delivery_context(uow, actor, project_id, "project.manage")
        if replay := _prepare_envelope(context, binding_id, request, idempotency_key):
            return replay
        try:
            with uow.connection.begin_nested():
                if request.delivery_id is not None:
                    delivery_exists = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
                        project_deliveries.c.project_id == project_id,
                        project_deliveries.c.delivery_id == request.delivery_id,
                    ))
                    if delivery_exists is None:
                        raise TaskBoundaryError("delivery_not_found", status_code=404)
                manifest = read_object(uow.connection, project_id, "release", request.release_id).value
                require_release_valid(uow.connection, project_id, request.release_id)
                row, binding = lock_binding(uow.connection, project_id, binding_id)
                if request.recovery_of and target_reconciliation_pending(uow.connection, binding.installation_id):
                    raise TaskBoundaryError("target_executor_reconciliation_pending")
                target, observed, now = fresh_target(uow.connection, binding)
                if environment_operation_conflict(
                    uow.connection,
                    binding_id,
                    active_deployment_operation_id=None if request.recovery_of else row["active_operation_id"],
                    now=now,
                ) is not None:
                    raise TaskBoundaryError("environment_execution_pending")
                runtime = resolve_environment_runtime(uow.connection, project_id, row, now)
                if request.config_revision_id is not None:
                    adopted_cfg = read_object(
                        uow.connection, project_id, "configuration", request.config_revision_id,
                    ).value
                    if adopted_cfg.binding_id != binding_id:
                        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
                else:
                    adopted_cfg = adopted_binding_config(
                        uow.connection,
                        project_id,
                        binding_id,
                        int(row["config_revision"]),
                        config_revision_id=row["adopted_config_revision_id"],
                    )
                confirmed_release_id = runtime.effective_release_id or row["confirmed_release_id"]
                confirmed_config_id = runtime.effective_config_revision_id or row["confirmed_config_revision_id"]
                live_cfg = live_binding_config(uow.connection, project_id, confirmed_config_id)
                live_manifest = (
                    read_object(uow.connection, project_id, "release", confirmed_release_id).value
                    if confirmed_release_id
                    else None
                )
                adopted_manifest = _resolve_manifest_for_config(
                    uow.connection,
                    project_id,
                    adopted_cfg,
                    target_manifest=manifest,
                    live_release_id=confirmed_release_id,
                    live_config_id=confirmed_config_id,
                )
                hub_secrets = active_binding_secrets(uow.connection, project_id, binding_id)
                hub_config_files = binding_config_files(uow.connection, project_id, binding_id)
                analysis = analyze_config_compatibility(
                    manifest,
                    adopted_cfg,
                    hub_secrets,
                    hub_config_files,
                    live_config=live_cfg,
                    adopted_manifest=adopted_manifest,
                    live_manifest=live_manifest,
                    requested_parameters=request.parameters,
                    requested_secret_refs=request.secret_refs,
                    requested_config_files=request.config_files,
                    clear_config_files=request.clear_config_files,
                )
                resources = request.resources or deployment_resources(uow.connection, project_id, adopted_cfg or live_cfg)
                if not analysis.compatible or resources is None:
                    summary = format_missing_config_summary(
                        binding.environment_id,
                        request.release_id,
                        missing_resources=resources is None,
                        missing_parameters=analysis.missing_parameters,
                        missing_secret_slots=analysis.missing_secret_slots,
                        missing_config_files=analysis.missing_config_files,
                    )
                    todo_id = upsert_config_todo_in_uow(
                        uow.connection,
                        project_id=project_id,
                        delivery_id=request.delivery_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        config_revision_id=(
                            adopted_cfg.configuration.config_revision_id
                            if adopted_cfg is not None
                            else confirmed_config_id
                        ),
                        source_command_id=context.envelope.command_id,
                        missing_resources=resources is None,
                        missing_parameters=analysis.missing_parameters,
                        missing_secret_slots=analysis.missing_secret_slots,
                        missing_config_files=analysis.missing_config_files,
                        summary=summary,
                    )
                    result = PrepareDeploymentResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        delivery_id=request.delivery_id,
                        todo_id=todo_id,
                        outcome="config_needed",
                        code="deployment_configuration_required",
                        resources=resources,
                        missing_resources=resources is None,
                        available_capacity=remaining_target_capacity(
                            uow.connection, target=target, exclude_binding_id=binding_id,
                        ),
                        missing_parameters=analysis.missing_parameters,
                        missing_secret_slots=analysis.missing_secret_slots,
                        missing_config_files=analysis.missing_config_files,
                    )
                    _append_config_needed_event(uow, project_id, binding_id, result)
                    status = 200
                else:
                    config_revision_id = _ensure_config_revision(
                        context,
                        row,
                        binding_id,
                        manifest,
                        adopted_cfg,
                        analysis,
                        resources,
                        clear_config_files=request.clear_config_files,
                    )
                    state_digest = delivery_digest(observed.state)
                    plan_obj = None
                    if request.start_before is None:
                        plan_obj = _find_reusable_plan(
                            uow.connection,
                            project_id,
                            binding_id,
                            request.release_id,
                            config_revision_id,
                            state_digest,
                            target,
                            context.authorization.envelope,
                            now,
                            delivery_id=request.delivery_id,
                            recovery_of=request.recovery_of,
                            registry_sources=request.registry_sources,
                            allow_database_restart=request.allow_database_restart,
                        )
                    created_new = plan_obj is None
                    if created_new:
                        plan_obj = create_plan(context, binding_id, CreateDeploymentPlanRequest(
                            release_id=request.release_id,
                            delivery_id=request.delivery_id,
                            registry_sources=request.registry_sources,
                            allow_database_restart=request.allow_database_restart,
                            recovery_of=request.recovery_of,
                            config_revision_id=config_revision_id,
                            expected_environment_revision=row["environment_revision"],
                            expected_state_digest=state_digest,
                            start_before=request.start_before or (now + timedelta(hours=4)).astimezone(UTC),
                        ))
                        event_payload = DeliveryCommandResult(
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            outcome="created",
                            code="delivery_object_created",
                            object_id=plan_obj.object_id,
                            digest=plan_obj.digest,
                        )
                        append_event(
                            uow.connection,
                            command_id=context.envelope.command_id,
                            project_id=project_id,
                            aggregate_kind="delivery",
                            aggregate_id=plan_obj.object_id,
                            aggregate_version=1,
                            event_type="delivery.created",
                            schema_version=DELIVERY_EVENT_SCHEMA,
                            payload=event_payload,
                        )
                    resolve_config_todos_in_uow(
                        uow.connection,
                        project_id=project_id,
                        delivery_id=request.delivery_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        resolved_config_revision_id=config_revision_id,
                    )
                    readiness = review_readiness(context, plan_obj, checks)
                    record_plan_readiness(uow, project_id, plan_obj.object_id, context.envelope.command_id, readiness)
                    result = PrepareDeploymentResult(
                        command_id=context.envelope.command_id,
                        project_id=project_id,
                        binding_id=binding_id,
                        release_id=request.release_id,
                        delivery_id=request.delivery_id,
                        outcome="planned",
                        code="deployment_plan_prepared",
                        resources=resources,
                        config_revision_id=config_revision_id,
                        plan_id=plan_obj.object_id,
                        plan_digest=plan_obj.digest,
                        readiness=readiness,
                    )
                    status = 201 if created_new else 200
        except ComposeParseError:
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                release_id=request.release_id,
                delivery_id=request.delivery_id,
                outcome="rejected",
                code="deployment_configuration_invalid",
            )
            status = 422
        except TaskBoundaryError as error:
            if error.status_code not in {409, 422}:
                raise
            result = PrepareDeploymentResult(
                command_id=context.envelope.command_id,
                project_id=project_id,
                binding_id=binding_id,
                release_id=request.release_id,
                delivery_id=request.delivery_id,
                outcome="rejected",
                code=error.code,
            )
            status = error.status_code
        save_result(uow.connection, context.envelope, result, status_code=status,
                    authorization=context.authorization.envelope)
        return PrepareDeploymentHttpResult(status_code=status, body=result)
