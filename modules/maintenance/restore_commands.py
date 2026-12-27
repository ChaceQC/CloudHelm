"""环境数据恢复申请、人工审批、查询视图及备份恢复共用校验逻辑。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import (
    confirmed_plan_record, require_live_source_ready, resolve_environment_runtime,
)
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor
from modules.identity.tables import device_sessions
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_backups, environment_restores
from modules.sync.events import append_event
from modules.workflow.hooks import require_hook
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.backups import (
    ApproveRestoreRequest, CreateRestoreRequest, MaintenanceServiceSource,
    RestoreListView, RestoreOperationView, RestorePlan,
)

RESTORE_EVENT_SCHEMA = "restore-event-r2"
APPROVAL_TTL = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class _RestorePrepared:
    restore_id: str
    operation_id: str
    plan_digest: str
    plan_data: dict[str, Any]
    overwrite_volumes: tuple[str, ...]
    overwrite_db_service: str | None


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def deadline_from_payload(payload: Mapping[str, Any] | None) -> datetime | None:
    if not isinstance(payload, Mapping):
        return None
    plan = payload.get("plan") if isinstance(payload.get("plan"), Mapping) else {}
    candidates = [
        parsed
        for raw in (plan.get("start_before"), payload.get("start_before"), payload.get("expires_at"))
        if isinstance(raw, str) and (parsed := parse_ts(raw)) is not None
    ]
    return min(candidates) if candidates else None


def ensure_binding_exists(db, project_id: str, binding_id: str) -> None:
    exists = db.scalar(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.project_id == project_id, environment_bindings.c.binding_id == binding_id,
    ))
    if exists is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)


def make_envelope(actor, auth, schema: str, target_id: str, request, idempotency_key: str) -> CommandEnvelope:
    intent = CommandIntent(
        request_schema_revision=schema, caller=actor.principal, scope=auth.scope,
        target=auth.target, action=auth.action, expected_resource_revision=0,
    )
    body = DeliveryCommandBody(target_id=target_id, request=request.model_dump(mode="json"))
    return CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex,
        idempotency_key=idempotency_key, request_digest=request_digest(intent, body),
    )


def verify_human_approval_session(db, actor: AuthenticatedActor, auth, now: datetime) -> datetime:
    """校验审批人的设备会话仍有效且未过期，返回会话失效时间。"""
    sessions = device_sessions.c
    session_expires = db.scalar(select(sessions.expires_at).where(
        sessions.session_id == actor.audit_session_id, sessions.user_id == auth.caller.subject_id,
        sessions.revoked_at.is_(None), sessions.issued_at <= now,
    ))
    if session_expires is None or now >= session_expires:
        raise TaskBoundaryError("deployment_approval_credential_not_current", status_code=403)
    return session_expires


def verify_maintenance_approval_state(
    db, project_id: str, binding_id: str, row: Mapping[str, Any], binding,
    plan, operation_id: str, auth, *, error_prefix: str,
) -> datetime:
    """校验待审批维护计划在审批时刻的目标状态、有效期和策略版本未漂移。"""
    if target_reconciliation_pending(db, binding.installation_id):
        raise TaskBoundaryError(f"{error_prefix}_environment_busy", status_code=409)
    target, observation, now = fresh_target(db, binding)
    if environment_operation_conflict(
        db, binding_id, active_deployment_operation_id=row["active_operation_id"],
        now=now, exclude_operation_id=operation_id,
    ) is not None:
        raise TaskBoundaryError(f"{error_prefix}_environment_busy", status_code=409)
    if now >= plan.start_before:
        raise TaskBoundaryError(f"{error_prefix}_plan_expired", status_code=409)
    if (
        row["environment_revision"] != plan.environment_revision
        or target.executor_instance != plan.executor_instance
        or target.generation != plan.generation
        or observation.state.unregistered_resources
        or delivery_digest(observation.state) != plan.expected_state_digest
    ):
        raise TaskBoundaryError(f"{error_prefix}_state_changed", status_code=409)
    if auth.policy_revision != plan.policy_revision or auth.permission_revision != plan.authorization_revision:
        raise TaskBoundaryError(f"{error_prefix}_policy_changed", status_code=409)
    runtime = resolve_environment_runtime(db, project_id, row, now)
    require_live_source_ready(runtime)
    return now


def collect_init_services(db, project_id: str, runtime, confirmed_plan) -> set[str]:
    init_set: set[str] = set()
    seen_plans: set[str] = set()
    seen_releases: set[str] = set()
    if confirmed_plan is not None:
        seen_plans.add(confirmed_plan.plan_id)
        init_set.update(confirmed_plan.step_inputs.get("health_verify", {}).get("init_services") or ())
    for origin in runtime.services.values():
        if origin.origin_plan_id and origin.origin_plan_id not in seen_plans:
            seen_plans.add(origin.origin_plan_id)
            try:
                plan = read_object(db, project_id, "plan", origin.origin_plan_id).value
                init_set.update(plan.step_inputs.get("health_verify", {}).get("init_services") or ())
            except TaskBoundaryError:
                pass
        if origin.origin_release_id and origin.origin_release_id not in seen_releases:
            seen_releases.add(origin.origin_release_id)
            try:
                release = read_object(db, project_id, "release", origin.origin_release_id).value
                for svc in release.runtime.services.values():
                    for dep_role, dep in (svc.depends_on or {}).items():
                        if dep.condition == "service_completed_successfully":
                            init_set.add(dep_role)
            except TaskBoundaryError:
                pass
    return init_set


def build_service_sources(binding, observation, runtime, *, error_code: str) -> dict[str, MaintenanceServiceSource]:
    state = observation.state
    if state.unregistered_resources or not state.services:
        raise TaskBoundaryError(error_code, status_code=409)
    sources: dict[str, MaintenanceServiceSource] = {}
    for role in sorted(state.services):
        obs_svc = state.services[role]
        origin = runtime.services.get(role)
        if origin is None or origin.state == "missing" or origin.status in {"drifted", "unverified", "transitioning"}:
            raise TaskBoundaryError(error_code, status_code=409)
        op_id = origin.origin_operation_id or obs_svc.operation_id
        if not op_id:
            raise TaskBoundaryError(error_code, status_code=409)
        sources[role] = MaintenanceServiceSource(
            service=role, operation_id=op_id,
            release_id=origin.origin_release_id or obs_svc.release_id or runtime.effective_release_id,
            config_revision_id=origin.origin_config_revision_id or obs_svc.config_revision_id or runtime.effective_config_revision_id,
            container_name=f"{binding.namespace}-{role}", loaded_image_id=obs_svc.loaded_image_id,
        )
    return sources


def restore_view(row: Mapping[str, Any], *, now: datetime | None = None) -> RestoreOperationView:
    plan_data = row["plan_json"] or {}
    plan = plan_data.get("plan") if isinstance(plan_data.get("plan"), Mapping) else {}
    result = row["result_json"] or {}
    start_before = parse_ts(plan.get("start_before") or plan_data.get("start_before"))
    status = row["status"]
    if now is not None and status in ("pending", "approved"):
        deadline = deadline_from_payload(plan_data)
        if deadline is not None and now >= deadline:
            status = "expired"
    overwrite_volumes = tuple(plan.get("overwrite_volumes") if "overwrite_volumes" in plan else (plan_data.get("volumes") or ()))
    overwrite_db = plan.get("overwrite_database_service") if "overwrite_database_service" in plan else plan_data.get("service")
    return RestoreOperationView(
        restore_id=row["restore_id"], backup_id=row["backup_id"], project_id=row["project_id"],
        binding_id=row["binding_id"], environment_id=plan_data["environment_id"], operation_id=row["operation_id"],
        expected_sha256=plan.get("expected_sha256") or plan_data["expected_sha256"],
        expected_environment_revision=plan.get("environment_revision") if "environment_revision" in plan else plan_data["expected_environment_revision"],
        target_release_id=plan.get("source_release_id") or plan_data.get("target_release_id"),
        target_database_revision=plan.get("expected_database_revision") or plan_data.get("target_database_revision"),
        status=status, plan_digest=row["plan_digest"], grant_id=row["grant_id"],
        overwrite_summary=plan_data.get("overwrite_summary"), overwrite_volumes=overwrite_volumes,
        overwrite_database_service=overwrite_db, downtime_services=tuple(plan.get("downtime_services") or ()),
        partial_overwrite=bool(result.get("partial_overwrite", False)),
        touched_volumes=tuple(result.get("touched_volumes") or ()),
        database_touched=bool(result.get("database_touched", False)),
        post_database_revision=result.get("post_database_revision"), start_before=start_before,
        reason_code=result.get("reason_code") or plan_data.get("reason_code"),
        created_by=plan_data["created_by"], approved_by=plan_data.get("approved_by"),
        created_at=row["created_at"], finished_at=row["finished_at"],
    )


def _restore_overwrite_summary(
    backup_id: str, database_service: str | None, volumes: tuple[str, ...], downtime_services: tuple[str, ...],
) -> str:
    targets: list[str] = []
    if database_service:
        targets.append(f"数据库服务 {database_service}")
    if volumes:
        targets.append("数据卷 " + "、".join(volumes))
    target_desc = "和".join(targets) if targets else "环境数据"
    if downtime_services:
        return f"使用备份 {backup_id} 覆盖{target_desc}，恢复期间服务 {'、'.join(downtime_services)} 将短暂中断。"
    return f"使用备份 {backup_id} 覆盖{target_desc}。"


def _validate_restore_preconditions(db, project_id: str, binding_id: str, backup_id: str, request: CreateRestoreRequest):
    row, binding = lock_binding(db, project_id, binding_id)
    if request.incident_id is not None:
        if require_hook("operations.read_incident")(db, project_id, request.incident_id).binding_id != binding_id:
            raise TaskBoundaryError("restore_incident_mismatch", status_code=409)
    if target_reconciliation_pending(db, binding.installation_id):
        raise TaskBoundaryError("restore_environment_busy", status_code=409)
    target, observation, now = fresh_target(db, binding)
    if environment_operation_conflict(db, binding_id, active_deployment_operation_id=row["active_operation_id"], now=now) is not None:
        raise TaskBoundaryError("restore_environment_busy", status_code=409)

    backup = db.execute(
        select(environment_backups).where(
            environment_backups.c.project_id == project_id, environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()
    ).mappings().one_or_none()
    if backup is None:
        raise TaskBoundaryError("backup_not_found", status_code=404)
    if backup["status"] != "succeeded":
        raise TaskBoundaryError("backup_not_succeeded", status_code=409)
    if not backup["sha256_digest"] or request.expected_sha256 != backup["sha256_digest"]:
        raise TaskBoundaryError("restore_digest_mismatch", status_code=409)
    if request.expected_environment_revision != row["environment_revision"]:
        raise TaskBoundaryError("restore_environment_revision_mismatch", status_code=409)

    runtime = resolve_environment_runtime(db, project_id, row, now)
    require_live_source_ready(runtime)
    confirmed_plan_obj = confirmed_plan_record(db, row)
    confirmed_plan = confirmed_plan_obj.value if confirmed_plan_obj is not None else None
    if observation.state.environment_revision != row["environment_revision"] or runtime.version_status in {"uninitialized", "unknown"} or not runtime.can_mutate_from_live_source:
        raise TaskBoundaryError("restore_state_changed", status_code=409)
    return row, binding, target, observation, now, backup, runtime, confirmed_plan


def _build_restore_plan_and_payload(
    db, project_id: str, binding_id: str, backup_id: str, pre: tuple[Any, ...],
    request: CreateRestoreRequest, auth,
) -> _RestorePrepared:
    row, binding, target, observation, now, backup, runtime, confirmed_plan = pre
    service_sources = build_service_sources(binding, observation, runtime, error_code="restore_state_changed")
    init_services = collect_init_services(db, project_id, runtime, confirmed_plan)
    downtime_services = tuple(role for role in sorted(service_sources) if role not in init_services)

    backup_manifest = backup["manifest_json"] or {}
    backup_plan = backup_manifest.get("plan") if isinstance(backup_manifest.get("plan"), Mapping) else {}
    overwrite_volumes = tuple(backup_plan.get("volumes") if "volumes" in backup_plan else (backup_manifest.get("volumes") or ()))
    overwrite_db_service = backup_plan.get("database_service") if "database_service" in backup_plan else backup_manifest.get("service")
    restore_command = tuple(backup_manifest.get("restore_command") or ())
    source_config_rev = backup_plan.get("config_revision_id") or backup_manifest.get("config_revision_id")

    restore_id, operation_id = "restore-" + uuid4().hex[:24], "restore-" + uuid4().hex
    start_before = (now + APPROVAL_TTL).astimezone(UTC)
    plan = RestorePlan(
        operation_id=operation_id, project_id=project_id, binding_id=binding_id,
        target_id=binding.target_id, installation_id=binding.installation_id,
        executor_instance=target.executor_instance, generation=target.generation,
        environment_revision=row["environment_revision"], backup_id=backup_id,
        source_release_id=backup["release_id"], source_config_revision_id=source_config_rev,
        expected_sha256=request.expected_sha256, expected_database_revision=backup["database_revision"],
        overwrite_volumes=overwrite_volumes, overwrite_database_service=overwrite_db_service,
        restore_command=restore_command, downtime_services=downtime_services,
        service_sources=service_sources, start_before=start_before,
        expected_state_digest=delivery_digest(observation.state),
        policy_revision=auth.policy_revision, authorization_revision=auth.permission_revision,
    )
    plan_data = {
        "plan": plan.model_dump(mode="json"), "environment_id": binding.environment_id,
        "incident_id": request.incident_id, "expected_sha256": request.expected_sha256,
        "expected_environment_revision": request.expected_environment_revision,
        "acknowledge_downtime": request.acknowledge_downtime, "note": request.note,
        "overwrite_summary": _restore_overwrite_summary(backup_id, overwrite_db_service, overwrite_volumes, downtime_services),
        "target_release_id": backup["release_id"], "target_database_revision": backup["database_revision"],
        "service": overwrite_db_service, "restore_command": list(restore_command), "volumes": list(overwrite_volumes),
        "created_by": auth.caller.subject_id, "approved_by": None, "approved_at": None, "expires_at": None,
        "start_before": start_before.isoformat(), "executor_instance": target.executor_instance,
        "generation": target.generation, "reason_code": None, "revision": 1,
    }
    return _RestorePrepared(restore_id, operation_id, plan.digest(), plan_data, overwrite_volumes, overwrite_db_service)


def _persist_restore_record(
    db, project_id: str, binding_id: str, backup_id: str, prepared: _RestorePrepared,
    pre: tuple[Any, ...], request: CreateRestoreRequest, envelope: CommandEnvelope, auth,
) -> RestoreOperationView:
    row, _, _, observation, now, backup, _, _ = pre
    register_operation(
        db, operation_id=prepared.operation_id, project_id=project_id, kind="restore",
        owner_kind="environment", owner_id=binding_id, record_id=prepared.restore_id,
        command_id=envelope.command_id, request_digest=envelope.request_digest,
        authorization_action=envelope.action, input_version=prepared.plan_digest,
    )
    db.execute(insert(environment_restores).values(
        restore_id=prepared.restore_id, backup_id=backup_id, project_id=project_id, binding_id=binding_id,
        operation_id=prepared.operation_id, status="pending", plan_digest=prepared.plan_digest,
        grant_id=None, plan_json=prepared.plan_data, result_json=None,
        command_id=envelope.command_id, approval_command_id=None, created_at=now, finished_at=None,
    ))
    saved = db.execute(select(environment_restores).where(environment_restores.c.restore_id == prepared.restore_id)).mappings().one()
    view = restore_view(saved, now=now)
    if request.incident_id is not None:
        require_hook("operations.record_incident_response")(
            db, incident_id=request.incident_id, project_id=project_id, binding_id=binding_id,
            kind="restore", origin="manual", target_kind="restore_operation", target_id=prepared.restore_id,
            observation_id=observation.observation_id, observed_at=observation.observed_at,
            environment_revision=int(row["environment_revision"]), release_id=backup["release_id"],
            created_by=auth.caller.subject_id, command_id=envelope.command_id,
            metadata={
                "backup_id": backup_id, "operation_id": prepared.operation_id,
                "overwrite_volumes": list(prepared.overwrite_volumes),
                "overwrite_database_service": prepared.overwrite_db_service,
            },
            created_at=now,
        )
    append_event(
        db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="environment_restore",
        aggregate_id=prepared.restore_id, aggregate_version=1,
        event_type="environment_restore.pending", schema_version=RESTORE_EVENT_SCHEMA, payload=view,
    )
    save_result(db, envelope, view, status_code=201, authorization=auth)
    return view


def create_restore(
    engine, actor, project_id: str, binding_id: str, backup_id: str,
    request: CreateRestoreRequest, *, idempotency_key: str,
) -> RestoreOperationView:
    """生成数据恢复计划并停在待人工审批状态，覆盖数据不走预授权自动批准。"""
    if not request.acknowledge_downtime:
        raise TaskBoundaryError("restore_downtime_acknowledgement_required", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = make_envelope(actor, auth, "restore-create-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return RestoreOperationView.model_validate(replay.result)
        pre = _validate_restore_preconditions(db, project_id, binding_id, backup_id, request)
        prepared = _build_restore_plan_and_payload(db, project_id, binding_id, backup_id, pre, request, auth)
        return _persist_restore_record(db, project_id, binding_id, backup_id, prepared, pre, request, envelope, auth)


def _validate_pending_restore_for_approval(
    db, project_id: str, binding_id: str, restore_id: str, request: ApproveRestoreRequest, auth,
):
    row, binding = lock_binding(db, project_id, binding_id)
    restore = db.execute(
        select(environment_restores).where(
            environment_restores.c.project_id == project_id, environment_restores.c.binding_id == binding_id,
            environment_restores.c.restore_id == restore_id,
        ).with_for_update()
    ).mappings().one_or_none()
    if restore is None:
        raise TaskBoundaryError("restore_not_found", status_code=404)
    if restore["status"] != "pending" or (request.plan_digest is not None and request.plan_digest != restore["plan_digest"]):
        raise TaskBoundaryError("restore_approval_mismatch", status_code=409)

    plan_data = dict(restore["plan_json"] or {})
    raw_plan = plan_data.get("plan")
    if not isinstance(raw_plan, Mapping):
        raise TaskBoundaryError("restore_plan_invalid", status_code=409)
    plan = RestorePlan.model_validate(raw_plan)
    if plan.digest() != restore["plan_digest"]:
        raise TaskBoundaryError("restore_approval_mismatch", status_code=409)
    if request.expected_sha256 != plan.expected_sha256:
        raise TaskBoundaryError("restore_digest_mismatch", status_code=409)
    if row["environment_revision"] != plan.environment_revision:
        raise TaskBoundaryError("restore_environment_revision_mismatch", status_code=409)

    now = verify_maintenance_approval_state(
        db, project_id, binding_id, row, binding, plan, restore["operation_id"], auth, error_prefix="restore",
    )
    backup = db.execute(select(environment_backups).where(
        environment_backups.c.backup_id == restore["backup_id"],
        environment_backups.c.project_id == project_id, environment_backups.c.binding_id == binding_id,
    )).mappings().one_or_none()
    if backup is None or backup["status"] != "succeeded" or backup["sha256_digest"] != plan.expected_sha256:
        raise TaskBoundaryError("restore_digest_mismatch", status_code=409)
    return plan, plan_data, now


def approve_restore(
    engine, actor, project_id: str, binding_id: str, restore_id: str,
    request: ApproveRestoreRequest, *, idempotency_key: str,
) -> RestoreOperationView:
    """数据恢复必须由已登录且有维护审批权限的用户人工批准，不能预授权或由 Agent 代批。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restore_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        envelope = make_envelope(actor, auth, "restore-approve-r2", restore_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return RestoreOperationView.model_validate(replay.result)

        plan, plan_data, now = _validate_pending_restore_for_approval(db, project_id, binding_id, restore_id, request, auth)
        session_expires = verify_human_approval_session(db, actor, auth, now)
        expires_at = min(plan.start_before, session_expires)
        next_rev = int(plan_data.get("revision", 1)) + 1
        plan_data.update({
            "approved_by": auth.caller.subject_id, "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": expires_at.astimezone(UTC).isoformat(), "revision": next_rev,
        })
        db.execute(
            update(environment_restores).where(environment_restores.c.restore_id == restore_id)
            .values(status="approved", approval_command_id=envelope.command_id, plan_json=plan_data)
        )
        saved = db.execute(select(environment_restores).where(environment_restores.c.restore_id == restore_id)).mappings().one()
        view = restore_view(saved, now=now)
        append_event(
            db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="environment_restore",
            aggregate_id=restore_id, aggregate_version=next_rev,
            event_type="environment_restore.approved", schema_version=RESTORE_EVENT_SCHEMA, payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


def list_restores(engine, actor, project_id: str, binding_id: str) -> RestoreListView:
    """列出环境数据恢复记录。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        delivery_context(uow, actor, project_id, "resource.read")
        ensure_binding_exists(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        rows = db.execute(
            select(environment_restores)
            .where(environment_restores.c.project_id == project_id, environment_restores.c.binding_id == binding_id)
            .order_by(environment_restores.c.created_at.desc(), environment_restores.c.restore_id.desc()).limit(128)
        ).mappings().all()
        return RestoreListView(items=tuple(restore_view(row, now=now) for row in rows))
