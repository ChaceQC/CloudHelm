"""环境在线备份控制面与查询视图，并重导出数据恢复命令入口。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.compose.step_planning import database_service_role
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.environment_state import (
    confirmed_plan_record, require_live_source_ready, resolve_environment_runtime,
)
from modules.delivery.preauthorization import current_authorization
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.identity.tables import role_bindings
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.restore_commands import (
    APPROVAL_TTL, RESTORE_EVENT_SCHEMA, approve_restore, build_service_sources, create_restore,
    deadline_from_payload, ensure_binding_exists, list_restores, make_envelope, parse_ts,
    restore_view, verify_human_approval_session, verify_maintenance_approval_state,
)
from modules.maintenance.tables import environment_backups, environment_restores
from modules.sync.events import append_event
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.maintenance.backups import (
    ApproveBackupRequest, BackupArtifactEntry, BackupListView, BackupOperationView,
    BackupPlan, CreateBackupRequest, DeleteBackupRequest,
)

BACKUP_EVENT_SCHEMA = "backup-event-r2"

_PG_DUMP_CMD = ("sh", "-c", 'pg_dump -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"')
_PG_RESTORE_CMD = ("sh", "-c", 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"')
_MYSQL_DUMP_CMD = ("sh", "-c", 'mysqldump -u"${MYSQL_USER:-root}" -p"${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}" "${MYSQL_DATABASE}"')
_MYSQL_RESTORE_CMD = ("sh", "-c", 'mysql -u"${MYSQL_USER:-root}" -p"${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}" "${MYSQL_DATABASE}"')


@dataclass(frozen=True, slots=True)
class _BackupPrepared:
    backup_id: str
    operation_id: str
    plan_digest: str
    initial_status: str
    preauth_rev: int | None
    manifest: dict[str, Any]


def _collect_backup_service_metadata(
    db, project_id: str, runtime, confirmed_plan, service_sources: Mapping[str, Any],
) -> tuple[dict[str, Any], set[str], Any, str | None, str | None]:
    services: dict[str, Any] = {}
    declared_volumes: set[str] = set()
    primary_release = None
    primary_release_id = runtime.effective_release_id or runtime.confirmed_release_id
    primary_config_id = runtime.effective_config_revision_id or runtime.confirmed_config_revision_id

    if confirmed_plan is not None:
        services.update(confirmed_plan.normalized_spec.services)
        declared_volumes.update(confirmed_plan.normalized_spec.volumes)
        primary_release = read_object(db, project_id, "release", confirmed_plan.release_id).value
        primary_release_id = primary_release_id or confirmed_plan.release_id
        primary_config_id = primary_config_id or confirmed_plan.configuration.configuration.config_revision_id

    seen_plans = {confirmed_plan.plan_id} if confirmed_plan is not None else set()
    seen_releases = {primary_release.release_id} if primary_release is not None else set()
    for role, source in service_sources.items():
        origin = runtime.services.get(role)
        if origin is not None and origin.origin_plan_id and origin.origin_plan_id not in seen_plans:
            seen_plans.add(origin.origin_plan_id)
            try:
                plan_val = read_object(db, project_id, "plan", origin.origin_plan_id).value
                if role in plan_val.normalized_spec.services:
                    services[role] = plan_val.normalized_spec.services[role]
                declared_volumes.update(plan_val.normalized_spec.volumes)
            except TaskBoundaryError:
                pass
        if source.release_id and source.release_id not in seen_releases:
            seen_releases.add(source.release_id)
            try:
                rel_val = read_object(db, project_id, "release", source.release_id).value
                primary_release = primary_release or rel_val
                if role not in services and role in rel_val.runtime.services:
                    services[role] = rel_val.runtime.services[role]
                declared_volumes.update(rel_val.runtime.volumes)
            except TaskBoundaryError:
                pass

    if primary_release is None and primary_release_id is not None:
        primary_release = read_object(db, project_id, "release", primary_release_id).value
        services.update(primary_release.runtime.services)
        declared_volumes.update(primary_release.runtime.volumes)
    return services, declared_volumes, primary_release, primary_release_id, primary_config_id


def _resolve_backup_db_commands(
    primary_release, services: Mapping[str, Any], sorted_volumes: tuple[str, ...],
) -> tuple[str | None, tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    cfg = primary_release.definition.backup if primary_release is not None else None
    if cfg is not None:
        return cfg.service, tuple(cfg.dump_command), tuple(cfg.restore_command), tuple(cfg.volumes) if cfg.volumes else sorted_volumes

    service = database_service_role(primary_release.definition, services) if primary_release is not None else None
    if service is None:
        for role, spec in services.items():
            if any(k in (spec.environment or {}) for k in ("POSTGRES_DB", "POSTGRES_USER", "MYSQL_DATABASE", "MARIADB_DATABASE")):
                service = role
                break
        if service is None:
            service = next((c for c in ("postgres", "postgresql", "mysql", "mariadb", "db", "database") if c in services), None)
    dump_cmd: tuple[str, ...] = ()
    restore_cmd: tuple[str, ...] = ()
    if service is not None and service in services:
        env = services[service].environment or {}
        image_lower = (services[service].image or "").lower()
        if "POSTGRES_DB" in env or "POSTGRES_USER" in env or "postgres" in image_lower:
            dump_cmd, restore_cmd = _PG_DUMP_CMD, _PG_RESTORE_CMD
        elif "MYSQL_DATABASE" in env or "MARIADB_DATABASE" in env or "mysql" in image_lower or "mariadb" in image_lower:
            dump_cmd, restore_cmd = _MYSQL_DUMP_CMD, _MYSQL_RESTORE_CMD
    return service, dump_cmd, restore_cmd, sorted_volumes


def _infer_backup_spec(db, project_id: str, binding, observation, runtime, confirmed_plan, request: CreateBackupRequest):
    require_live_source_ready(runtime)
    if runtime.version_status in {"uninitialized", "unknown"} or not runtime.can_mutate_from_live_source:
        raise TaskBoundaryError("backup_environment_not_deployed", status_code=409)
    service_sources = build_service_sources(binding, observation, runtime, error_code="backup_state_changed")
    services, declared_volumes, primary_release, primary_release_id, primary_config_id = (
        _collect_backup_service_metadata(db, project_id, runtime, confirmed_plan, service_sources)
    )
    service, dump_cmd, restore_cmd, volumes = _resolve_backup_db_commands(primary_release, services, tuple(sorted(declared_volumes)))
    if not request.include_database:
        service, dump_cmd, restore_cmd = None, (), ()
    if not request.include_volumes:
        volumes = ()
    database_revision = observation.state.database_revision or runtime.database_revision
    return service, dump_cmd, restore_cmd, volumes, service_sources, primary_release_id, primary_config_id, database_revision


def backup_view(row: Mapping[str, Any], *, now: datetime | None = None) -> BackupOperationView:
    manifest = row["manifest_json"] or {}
    plan = manifest.get("plan") if isinstance(manifest.get("plan"), Mapping) else {}
    entries = tuple(BackupArtifactEntry.model_validate(item) for item in (manifest.get("entries") or ()))
    start_before = parse_ts(plan.get("start_before") or manifest.get("start_before"))
    status = row["status"]
    if now is not None and status in ("pending", "approved"):
        deadline = deadline_from_payload(manifest)
        if deadline is not None and now >= deadline:
            status = "expired"
    volumes = tuple(plan.get("volumes") if "volumes" in plan else (manifest.get("volumes") or ()))
    return BackupOperationView(
        backup_id=row["backup_id"], project_id=row["project_id"], binding_id=row["binding_id"],
        environment_id=manifest["environment_id"], operation_id=row["operation_id"], release_id=row["release_id"],
        config_revision_id=plan.get("config_revision_id") or manifest.get("config_revision_id"),
        database_revision=row["database_revision"], status=status, plan_digest=row["plan_digest"],
        grant_id=row["grant_id"], preauthorization_revision=row["preauthorization_revision"],
        database_service=plan.get("database_service") if "database_service" in plan else manifest.get("service"),
        volumes=volumes, start_before=start_before, note=manifest.get("note"), size_bytes=row["size_bytes"],
        sha256_digest=row["sha256_digest"], encrypted=bool(manifest.get("encrypted", True)),
        entries=entries, reason_code=manifest.get("reason_code"), created_by=row["created_by"],
        approved_by=manifest.get("approved_by"), created_at=row["created_at"], completed_at=row["completed_at"],
    )


_backup_view = backup_view
_restore_view = restore_view


def _resolve_backup_preauthorization(uow: UnitOfWork, project_id: str, binding_id: str, auth, now: datetime):
    grant = current_authorization(uow.connection, project_id, binding_id)
    if grant.scope is None or grant.command_id is None or grant.updated_by is None or now >= grant.scope.expires_at or "backup" not in grant.scope.actions:
        return None
    try:
        grantor = actor_for_command(uow, grant.command_id)
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, grantor, resource, "project.manage")
        authorize_current(uow, grantor, resource, "deployment.approve")
        maint_auth = authorize_current(uow, grantor, resource, "maintenance.approve").envelope
    except IdentityError:
        return None
    if maint_auth.policy_revision != auth.policy_revision or maint_auth.permission_revision != auth.permission_revision:
        return None
    return grant, maint_auth


def _build_backup_plan_and_manifest(
    project_id: str, binding_id: str, row: Mapping[str, Any], binding, target, observation,
    now: datetime, request: CreateBackupRequest, auth, preauth, spec: tuple[Any, ...],
) -> _BackupPrepared:
    service, dump_cmd, restore_cmd, volumes, service_sources, effective_release_id, effective_config_id, _ = spec
    start_before = (now + APPROVAL_TTL).astimezone(UTC)
    if preauth is not None and preauth[0].scope.expires_at < start_before:
        start_before = preauth[0].scope.expires_at.astimezone(UTC)

    backup_id, operation_id = "backup-" + uuid4().hex[:24], "backup-" + uuid4().hex
    plan = BackupPlan(
        operation_id=operation_id, project_id=project_id, binding_id=binding_id,
        target_id=binding.target_id, installation_id=binding.installation_id,
        executor_instance=target.executor_instance, generation=target.generation,
        environment_revision=row["environment_revision"], release_id=effective_release_id,
        config_revision_id=effective_config_id, database_service=service, database_command=dump_cmd,
        volumes=volumes, service_sources=service_sources, start_before=start_before,
        expected_state_digest=delivery_digest(observation.state),
        policy_revision=auth.policy_revision, authorization_revision=auth.permission_revision,
    )
    if preauth is not None:
        grant, _ = preauth
        initial_status, preauth_rev = "approved", grant.revision
        approved_by, approval_command_id = grant.updated_by, grant.command_id
        approved_at, expires_at = now.astimezone(UTC).isoformat(), start_before.isoformat()
    else:
        initial_status, preauth_rev = "pending", None
        approved_by = approval_command_id = approved_at = expires_at = None

    manifest = {
        "plan": plan.model_dump(mode="json"), "environment_id": binding.environment_id,
        "config_revision_id": effective_config_id, "environment_revision": row["environment_revision"],
        "note": request.note, "include_database": request.include_database, "include_volumes": request.include_volumes,
        "service": service, "dump_command": list(dump_cmd), "restore_command": list(restore_cmd),
        "volumes": list(volumes), "encrypted": True, "entries": [], "reason_code": None,
        "approved_by": approved_by, "approval_command_id": approval_command_id,
        "approved_at": approved_at, "expires_at": expires_at, "start_before": start_before.isoformat(),
        "executor_instance": target.executor_instance, "generation": target.generation, "revision": 1,
    }
    return _BackupPrepared(backup_id, operation_id, plan.digest(), initial_status, preauth_rev, manifest)


def _persist_backup_record(
    db, project_id: str, binding_id: str, prepared: _BackupPrepared,
    effective_release_id: str | None, database_revision: str | None,
    now: datetime, envelope, auth,
) -> BackupOperationView:
    register_operation(
        db, operation_id=prepared.operation_id, project_id=project_id, kind="backup",
        owner_kind="environment", owner_id=binding_id, record_id=prepared.backup_id,
        command_id=envelope.command_id, request_digest=envelope.request_digest,
        authorization_action=envelope.action, input_version=prepared.plan_digest,
    )
    db.execute(insert(environment_backups).values(
        backup_id=prepared.backup_id, project_id=project_id, binding_id=binding_id,
        operation_id=prepared.operation_id, release_id=effective_release_id,
        database_revision=database_revision, status=prepared.initial_status,
        plan_digest=prepared.plan_digest, grant_id=None, preauthorization_revision=prepared.preauth_rev,
        size_bytes=None, sha256_digest=None, manifest_json=prepared.manifest,
        command_id=envelope.command_id, created_by=auth.caller.subject_id, created_at=now, completed_at=None,
    ))
    saved = db.execute(select(environment_backups).where(environment_backups.c.backup_id == prepared.backup_id)).mappings().one()
    view = backup_view(saved, now=now)
    append_event(
        db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="environment_backup",
        aggregate_id=prepared.backup_id, aggregate_version=1,
        event_type="environment_backup." + prepared.initial_status, schema_version=BACKUP_EVENT_SCHEMA, payload=view,
    )
    save_result(db, envelope, view, status_code=201, authorization=auth)
    return view


def create_backup(
    engine, actor, project_id: str, binding_id: str, request: CreateBackupRequest, *, idempotency_key: str,
) -> BackupOperationView:
    """生成不可变备份计划；若环境预授权允许 backup 且授权人权限有效则直接批准。"""
    if not request.include_database and not request.include_volumes:
        raise TaskBoundaryError("backup_target_empty", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = make_envelope(actor, auth, "backup-create-r2", binding_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        if target_reconciliation_pending(db, binding.installation_id):
            raise TaskBoundaryError("backup_environment_busy", status_code=409)
        target, observation, now = fresh_target(db, binding)
        if environment_operation_conflict(db, binding_id, active_deployment_operation_id=row["active_operation_id"], now=now) is not None:
            raise TaskBoundaryError("backup_environment_busy", status_code=409)

        runtime = resolve_environment_runtime(db, project_id, row, now)
        confirmed_plan_obj = confirmed_plan_record(db, row)
        confirmed_plan = confirmed_plan_obj.value if confirmed_plan_obj is not None else None
        if observation.state.environment_revision != row["environment_revision"]:
            raise TaskBoundaryError("backup_state_changed", status_code=409)

        spec = _infer_backup_spec(db, project_id, binding, observation, runtime, confirmed_plan, request)
        preauth = _resolve_backup_preauthorization(uow, project_id, binding_id, auth, now)
        prepared = _build_backup_plan_and_manifest(
            project_id, binding_id, row, binding, target, observation, now, request, auth, preauth, spec,
        )
        return _persist_backup_record(db, project_id, binding_id, prepared, spec[5], spec[7], now, envelope, auth)


def _validate_pending_backup_for_approval(
    db, project_id: str, binding_id: str, backup_id: str, request: ApproveBackupRequest, auth,
):
    row, binding = lock_binding(db, project_id, binding_id)
    backup = db.execute(
        select(environment_backups).where(
            environment_backups.c.project_id == project_id, environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()
    ).mappings().one_or_none()
    if backup is None:
        raise TaskBoundaryError("backup_not_found", status_code=404)
    if backup["status"] != "pending" or (request.plan_digest is not None and request.plan_digest != backup["plan_digest"]):
        raise TaskBoundaryError("backup_approval_mismatch", status_code=409)

    manifest = dict(backup["manifest_json"] or {})
    raw_plan = manifest.get("plan")
    if not isinstance(raw_plan, Mapping):
        raise TaskBoundaryError("backup_plan_invalid", status_code=409)
    plan = BackupPlan.model_validate(raw_plan)
    if plan.digest() != backup["plan_digest"]:
        raise TaskBoundaryError("backup_approval_mismatch", status_code=409)
    now = verify_maintenance_approval_state(
        db, project_id, binding_id, row, binding, plan, backup["operation_id"], auth, error_prefix="backup",
    )
    return plan, manifest, now


def approve_backup(
    engine, actor, project_id: str, binding_id: str, backup_id: str,
    request: ApproveBackupRequest, *, idempotency_key: str,
) -> BackupOperationView:
    """人工批准待审批的环境备份计划。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("backup_approval_requires_human", status_code=403)
    if request.backup_id is not None and request.backup_id != backup_id:
        raise TaskBoundaryError("backup_approval_mismatch", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        envelope = make_envelope(actor, auth, "backup-approve-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        plan, manifest, now = _validate_pending_backup_for_approval(db, project_id, binding_id, backup_id, request, auth)
        session_expires = verify_human_approval_session(db, actor, auth, now)
        expires_at = min(plan.start_before, session_expires)
        next_rev = int(manifest.get("revision", 1)) + 1
        manifest.update({
            "approved_by": auth.caller.subject_id, "approval_command_id": envelope.command_id,
            "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": expires_at.astimezone(UTC).isoformat(), "revision": next_rev,
        })
        db.execute(
            update(environment_backups).where(environment_backups.c.backup_id == backup_id)
            .values(status="approved", manifest_json=manifest)
        )
        saved = db.execute(select(environment_backups).where(environment_backups.c.backup_id == backup_id)).mappings().one()
        view = backup_view(saved, now=now)
        append_event(
            db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="environment_backup",
            aggregate_id=backup_id, aggregate_version=next_rev,
            event_type="environment_backup.approved", schema_version=BACKUP_EVENT_SCHEMA, payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


def list_backups(engine, actor, project_id: str, binding_id: str) -> BackupListView:
    """列出环境备份记录与当前用户维护权限。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        ensure_binding_exists(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        role = role_bindings.c
        actions = {
            action
            for granted in db.scalars(select(role.actions).where(
                role.project_id == project_id, role.user_id == actor.principal.subject_id, role.revoked_at.is_(None),
            ))
            for action in granted
        }
        rows = db.execute(
            select(environment_backups)
            .where(environment_backups.c.project_id == project_id, environment_backups.c.binding_id == binding_id)
            .order_by(environment_backups.c.created_at.desc(), environment_backups.c.backup_id.desc()).limit(128)
        ).mappings().all()
        return BackupListView(
            items=tuple(backup_view(row, now=now) for row in rows),
            can_manage=auth.role == "project_owner" or "maintenance.request" in actions,
            can_approve=auth.role == "project_owner" or "maintenance.approve" in actions,
        )


def _ensure_backup_deletable(db, row, binding, binding_id: str, backup: Mapping[str, Any], backup_id: str, now) -> None:
    if backup["status"] in {"issued", "running", "unknown"}:
        raise TaskBoundaryError("backup_in_progress", status_code=409)
    if backup["status"] == "approved":
        deadline = deadline_from_payload(backup["manifest_json"])
        if deadline is None or now < deadline:
            raise TaskBoundaryError("backup_in_progress", status_code=409)

    restore_rows = db.execute(select(environment_restores.c.status, environment_restores.c.plan_json).where(
        environment_restores.c.backup_id == backup_id,
        environment_restores.c.status.in_(("pending", "approved", "issued", "running", "unknown")),
    )).mappings().all()
    for rrow in restore_rows:
        if rrow["status"] in {"issued", "running", "unknown"}:
            raise TaskBoundaryError("backup_restore_active", status_code=409)
        deadline = deadline_from_payload(rrow["plan_json"])
        if deadline is None or now < deadline:
            raise TaskBoundaryError("backup_restore_active", status_code=409)

    if target_reconciliation_pending(db, binding.installation_id) or environment_operation_conflict(
        db, binding_id, active_deployment_operation_id=row["active_operation_id"],
        now=now, exclude_operation_id=backup["operation_id"],
    ) is not None:
        raise TaskBoundaryError("backup_environment_busy", status_code=409)


def delete_backup(
    engine, actor, project_id: str, binding_id: str, backup_id: str,
    request: DeleteBackupRequest, *, idempotency_key: str,
) -> BackupOperationView:
    """删除无活跃恢复依赖的环境备份记录。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = make_envelope(actor, auth, "backup-delete-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        backup = db.execute(
            select(environment_backups).where(
                environment_backups.c.project_id == project_id, environment_backups.c.binding_id == binding_id,
                environment_backups.c.backup_id == backup_id,
            ).with_for_update()
        ).mappings().one_or_none()
        if backup is None:
            raise TaskBoundaryError("backup_not_found", status_code=404)
        now = db.scalar(select(func.clock_timestamp()))
        if backup["status"] == "deleted":
            view = backup_view(backup, now=now)
            save_result(db, envelope, view, status_code=200, authorization=auth)
            return view

        _ensure_backup_deletable(db, row, binding, binding_id, backup, backup_id, now)
        manifest = dict(backup["manifest_json"] or {})
        next_rev = int(manifest.get("revision", 1)) + 1
        manifest.update({
            "delete_reason": request.reason, "deleted_by": auth.caller.subject_id,
            "deleted_at": now.astimezone(UTC).isoformat(), "revision": next_rev,
        })
        db.execute(
            update(environment_backups).where(environment_backups.c.backup_id == backup_id)
            .values(status="deleted", manifest_json=manifest)
        )
        saved = db.execute(select(environment_backups).where(environment_backups.c.backup_id == backup_id)).mappings().one()
        view = backup_view(saved, now=now)
        append_event(
            db, command_id=envelope.command_id, project_id=project_id, aggregate_kind="environment_backup",
            aggregate_id=backup_id, aggregate_version=next_rev,
            event_type="environment_backup.deleted", schema_version=BACKUP_EVENT_SCHEMA, payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


__all__ = [
    "BACKUP_EVENT_SCHEMA", "RESTORE_EVENT_SCHEMA", "approve_backup", "approve_restore",
    "backup_view", "create_backup", "create_restore", "delete_backup",
    "list_backups", "list_restores", "parse_ts", "restore_view",
]
