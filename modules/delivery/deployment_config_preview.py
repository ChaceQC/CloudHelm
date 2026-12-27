"""缺配置待办持久化、事件记录与只读部署配置预览渲染。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_compatibility import (
    CompatibilityAnalysis,
    _authorized_secret_services,
    resolve_manifest_for_config,
    adopted_binding_config,
    analyze_config_compatibility,
    deployment_resources,
    live_binding_config,
)
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import delivery_config_todos, environment_bindings
from modules.delivery.environment_secrets import active_binding_secrets, binding_config_files
from modules.delivery.environment_state import resolve_environment_runtime
from modules.delivery.remote_capacity import (
    recommended_target_resources,
    resources_meet_hard_limits,
    target_capacity,
    target_hard_limits,
)
from modules.delivery.target_facts import read_target
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.deployments.prepare import (
    EnvironmentConfigPreview,
    MissingConfigFileSlot,
    MissingParameterSlot,
    MissingSecretSlot,
    PrepareDeploymentResult,
    ServiceConfigPreviewItem,
)
from packages.contracts.deployments.records import (
    EnvironmentBinding,
    EnvironmentConfigRevision,
    ReleaseManifest,
)

DEPLOYMENT_PREPARE_SCHEMA = "deployment-prepare-r1"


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
    """汇总缺失的资源配额、参数、密钥槽位和配置文件说明。"""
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


def append_config_needed_event(
    uow: UnitOfWork,
    project_id: str,
    binding_id: str,
    result: PrepareDeploymentResult,
) -> None:
    """记录一次缺配置事件，供通知与同步端感知待补配置状态。"""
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


def _live_source_for_service(
    svc: str,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None,
) -> tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]:
    if service_live_sources and svc in service_live_sources:
        return service_live_sources[svc]
    return live_config, live_manifest


def _parameter_preview_items(
    manifest: ReleaseManifest,
    analysis: CompatibilityAnalysis,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None,
) -> list[ServiceConfigPreviewItem]:
    runtime = manifest.runtime
    items: list[ServiceConfigPreviewItem] = []
    for slot_name, slot in sorted(runtime.parameter_contract.items()):
        res = analysis.parameter_resolutions[slot_name]
        for svc in slot.services:
            svc_live_cfg, _ = _live_source_for_service(svc, live_config, live_manifest, service_live_sources)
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
    return items


def _secret_preview_items(
    manifest: ReleaseManifest,
    analysis: CompatibilityAnalysis,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None,
) -> list[ServiceConfigPreviewItem]:
    runtime = manifest.runtime
    items: list[ServiceConfigPreviewItem] = []
    for slot_name, slot in sorted(runtime.secret_reference_contract.items()):
        res = analysis.secret_resolutions[slot_name]
        scope = "runtime_secret_file" if slot.kind == "file" else "runtime_secret_env"
        for svc in slot.services:
            svc_live_cfg, svc_live_manifest = _live_source_for_service(
                svc, live_config, live_manifest, service_live_sources,
            )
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
            targets = (
                [(env_name, None) for env_name, _ in runtime._service_secret_env_bindings(svc, slot_name, slot)]
                if slot.kind == "env"
                else [(slot.target, slot.target)]
            )
            for name, target in targets:
                items.append(ServiceConfigPreviewItem(
                    service=svc,
                    scope=scope,
                    name=name,
                    source_name=slot_name,
                    target=target,
                    purpose=(slot.purpose or "")[:256],
                    required=True,
                    status=svc_status,
                    value_source=res.value_source,
                    current_value=svc_current,
                    next_value=res.next_value,
                    reason=svc_reason,
                    available_refs=res.available_refs,
                ))
    return items


def _config_file_preview_items(
    manifest: ReleaseManifest,
    analysis: CompatibilityAnalysis,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None,
) -> list[ServiceConfigPreviewItem]:
    items: list[ServiceConfigPreviewItem] = []
    for slot_name, slot in sorted(manifest.runtime.config_file_contract.items()):
        res = analysis.config_file_resolutions[slot_name]
        for svc in slot.services:
            svc_live_cfg, _ = _live_source_for_service(svc, live_config, live_manifest, service_live_sources)
            live_file = svc_live_cfg.configuration.config_files.get(slot_name) if svc_live_cfg is not None else None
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
                current_value=live_file.file_version_id if live_file is not None else None,
                next_value=res.next_value,
                reason=res.reason,
                available_refs=res.available_refs,
            ))
    return items


def _preview_items(
    manifest: ReleaseManifest,
    analysis: CompatibilityAnalysis,
    live_config: EnvironmentConfigRevision | None,
    live_manifest: ReleaseManifest | None,
    *,
    service_live_sources: Mapping[str, tuple[EnvironmentConfigRevision | None, ReleaseManifest | None]] | None = None,
) -> tuple[ServiceConfigPreviewItem, ...]:
    """按逐服务配置清单展开只读预览条目，混合态按各服务实际线上来源展示当前值，密钥和文件仅展示引用。"""
    items = [
        *_parameter_preview_items(manifest, analysis, live_config, live_manifest, service_live_sources),
        *_secret_preview_items(manifest, analysis, live_config, live_manifest, service_live_sources),
        *_config_file_preview_items(manifest, analysis, live_config, live_manifest, service_live_sources),
    ]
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
    """从逐服务运行态加载各服务实际生效的配置修订与发布清单，支持混合版本环境。"""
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


def _load_preview_config_inputs(
    connection,
    project_id: str,
    binding_id: str,
    row,
    manifest: ReleaseManifest,
    runtime,
    config_revision_id: str | None,
) -> tuple[
    EnvironmentConfigRevision | None,
    EnvironmentConfigRevision | None,
    ReleaseManifest | None,
    ReleaseManifest | None,
]:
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
    adopted_manifest = resolve_manifest_for_config(
        connection,
        project_id,
        adopted_cfg,
        target_manifest=manifest,
        live_release_id=confirmed_release_id,
        live_config_id=confirmed_config_id,
    )
    return adopted_cfg, live_cfg, live_manifest, adopted_manifest


def _latest_open_config_todo_id(
    connection, project_id: str, binding_id: str, release_id: str, delivery_id: str | None,
) -> str | None:
    todo_query = select(delivery_config_todos.c.todo_id).where(
        delivery_config_todos.c.project_id == project_id,
        delivery_config_todos.c.binding_id == binding_id,
        delivery_config_todos.c.release_id == release_id,
        delivery_config_todos.c.state == "open",
    )
    if delivery_id is not None:
        todo_query = todo_query.where(delivery_config_todos.c.delivery_id == delivery_id)
    return connection.scalar(todo_query.order_by(delivery_config_todos.c.updated_at.desc()).limit(1))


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

    adopted_cfg, live_cfg, live_manifest, adopted_manifest = _load_preview_config_inputs(
        connection, project_id, binding_id, row, manifest, runtime, config_revision_id,
    )
    service_live_sources = _service_live_sources_from_runtime(connection, project_id, runtime)
    analysis = analyze_config_compatibility(
        manifest,
        adopted_cfg,
        active_binding_secrets(connection, project_id, binding_id),
        binding_config_files(connection, project_id, binding_id),
        live_config=live_cfg,
        adopted_manifest=adopted_manifest,
        live_manifest=live_manifest,
    )
    resources = deployment_resources(connection, project_id, adopted_cfg or live_cfg)
    available_cap = None
    recommended_res = None
    minimum_res = None
    try:
        target = read_target(connection, project_id, binding.target_id, binding.installation_id)
        try:
            _, available_cap = target_capacity(connection, target, exclude_binding_id=binding_id)
        except TaskBoundaryError:
            available_cap = None
        minimum_res = target_hard_limits(connection, target)
        recommended_res = recommended_target_resources(connection, target, available=available_cap)
    except TaskBoundaryError:
        available_cap = None

    resources_ready = resources_meet_hard_limits(resources, minimum_res)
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
        compatible=bool(analysis.compatible and resources_ready),
        missing_resources=not resources_ready,
        items=_preview_items(
            manifest, analysis, live_cfg, live_manifest, service_live_sources=service_live_sources,
        ),
        missing_parameters=analysis.missing_parameters,
        missing_secret_slots=analysis.missing_secret_slots,
        missing_config_files=analysis.missing_config_files,
        resources=resources,
        available_capacity=available_cap,
        recommended_resources=recommended_res,
        minimum_resources=minimum_res,
        todo_id=_latest_open_config_todo_id(connection, project_id, binding_id, release_id, delivery_id),
    )
