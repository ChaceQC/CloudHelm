"""环境在线备份与数据恢复控制面：基于实际运行状态生成不可变计划并落实独立维护权限。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import _database_service_role
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_state import (
    confirmed_plan_record,
    require_live_source_ready,
    resolve_environment_runtime,
)
from modules.delivery.preauthorization import current_authorization
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor, AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.tables import device_sessions, role_bindings
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_backups, environment_restores
from modules.sync.events import append_event
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.backups import (
    ApproveBackupRequest,
    ApproveRestoreRequest,
    BackupArtifactEntry,
    BackupListView,
    BackupOperationView,
    BackupPlan,
    CreateBackupRequest,
    CreateRestoreRequest,
    DeleteBackupRequest,
    MaintenanceServiceSource,
    RestoreListView,
    RestoreOperationView,
    RestorePlan,
)

BACKUP_EVENT_SCHEMA = "backup-event-r2"
RESTORE_EVENT_SCHEMA = "restore-event-r2"
_APPROVAL_TTL = timedelta(minutes=30)

_PG_DUMP_CMD = ("sh", "-c", 'pg_dump -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"')
_PG_RESTORE_CMD = ("sh", "-c", 'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"')
_MYSQL_DUMP_CMD = (
    "sh", "-c",
    'mysqldump -u"${MYSQL_USER:-root}" -p"${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}" "${MYSQL_DATABASE}"',
)
_MYSQL_RESTORE_CMD = (
    "sh", "-c",
    'mysql -u"${MYSQL_USER:-root}" -p"${MYSQL_PASSWORD:-$MYSQL_ROOT_PASSWORD}" "${MYSQL_DATABASE}"',
)


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _deadline_from_payload(payload: Mapping[str, Any] | None) -> datetime | None:
    if not isinstance(payload, Mapping):
        return None
    plan = payload.get("plan") if isinstance(payload.get("plan"), Mapping) else {}
    candidates: list[datetime] = []
    for raw in (plan.get("start_before"), payload.get("start_before"), payload.get("expires_at")):
        if isinstance(raw, str):
            parsed = parse_ts(raw)
            if parsed is not None:
                candidates.append(parsed)
    return min(candidates) if candidates else None


def _ensure_binding_exists(db, project_id: str, binding_id: str) -> None:
    exists = db.scalar(select(environment_bindings.c.binding_id).where(
        environment_bindings.c.project_id == project_id,
        environment_bindings.c.binding_id == binding_id,
    ))
    if exists is None:
        raise TaskBoundaryError("environment_binding_not_found", status_code=404)


def _collect_init_services(db, project_id: str, runtime, confirmed_plan) -> set[str]:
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


def _build_service_sources(
    binding,
    observation,
    runtime,
    *,
    error_code: str,
) -> dict[str, MaintenanceServiceSource]:
    state = observation.state
    if state.unregistered_resources or not state.services:
        raise TaskBoundaryError(error_code, status_code=409)
    sources: dict[str, MaintenanceServiceSource] = {}
    for role in sorted(state.services):
        obs_svc = state.services[role]
        origin = runtime.services.get(role)
        if (
            origin is None
            or origin.state == "missing"
            or origin.status in {"drifted", "unverified", "transitioning"}
        ):
            raise TaskBoundaryError(error_code, status_code=409)
        op_id = origin.origin_operation_id or obs_svc.operation_id
        if not op_id:
            raise TaskBoundaryError(error_code, status_code=409)
        rel_id = origin.origin_release_id or obs_svc.release_id or runtime.effective_release_id
        cfg_id = origin.origin_config_revision_id or obs_svc.config_revision_id or runtime.effective_config_revision_id
        sources[role] = MaintenanceServiceSource(
            service=role,
            operation_id=op_id,
            release_id=rel_id,
            config_revision_id=cfg_id,
            container_name=f"{binding.namespace}-{role}",
            loaded_image_id=obs_svc.loaded_image_id,
        )
    return sources


def _infer_backup_spec(
    db,
    project_id: str,
    binding,
    observation,
    runtime,
    confirmed_plan,
    request: CreateBackupRequest,
):
    require_live_source_ready(runtime)
    if runtime.version_status in {"uninitialized", "unknown"} or not runtime.can_mutate_from_live_source:
        raise TaskBoundaryError("backup_environment_not_deployed", status_code=409)

    service_sources = _build_service_sources(binding, observation, runtime, error_code="backup_state_changed")

    services: dict[str, Any] = {}
    declared_volumes: set[str] = set()
    primary_release = None
    primary_release_id = runtime.effective_release_id or runtime.confirmed_release_id
    primary_config_id = runtime.effective_config_revision_id or runtime.confirmed_config_revision_id

    if confirmed_plan is not None:
        services.update(confirmed_plan.normalized_spec.services)
        declared_volumes.update(confirmed_plan.normalized_spec.volumes)
        primary_release = read_object(db, project_id, "release", confirmed_plan.release_id).value
        if primary_release_id is None:
            primary_release_id = confirmed_plan.release_id
        if primary_config_id is None:
            primary_config_id = confirmed_plan.configuration.configuration.config_revision_id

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
                if primary_release is None:
                    primary_release = rel_val
                if role not in services and role in rel_val.runtime.services:
                    services[role] = rel_val.runtime.services[role]
                declared_volumes.update(rel_val.runtime.volumes)
            except TaskBoundaryError:
                pass

    if primary_release is None and primary_release_id is not None:
        primary_release = read_object(db, project_id, "release", primary_release_id).value
        services.update(primary_release.runtime.services)
        declared_volumes.update(primary_release.runtime.volumes)

    sorted_volumes = tuple(sorted(declared_volumes))
    cfg = primary_release.definition.backup if primary_release is not None else None
    if cfg is not None:
        service = cfg.service
        dump_cmd = tuple(cfg.dump_command)
        restore_cmd = tuple(cfg.restore_command)
        volumes = tuple(cfg.volumes) if cfg.volumes else sorted_volumes
    else:
        service = (
            _database_service_role(primary_release.definition, services)
            if primary_release is not None
            else None
        )
        if service is None:
            for role, spec in services.items():
                env = spec.environment or {}
                if any(k in env for k in ("POSTGRES_DB", "POSTGRES_USER", "MYSQL_DATABASE", "MARIADB_DATABASE")):
                    service = role
                    break
            if service is None:
                for candidate in ("postgres", "postgresql", "mysql", "mariadb", "db", "database"):
                    if candidate in services:
                        service = candidate
                        break
        dump_cmd: tuple[str, ...] = ()
        restore_cmd: tuple[str, ...] = ()
        if service is not None and service in services:
            env = services[service].environment or {}
            image_lower = (services[service].image or "").lower()
            if "POSTGRES_DB" in env or "POSTGRES_USER" in env or "postgres" in image_lower:
                dump_cmd, restore_cmd = _PG_DUMP_CMD, _PG_RESTORE_CMD
            elif (
                "MYSQL_DATABASE" in env
                or "MARIADB_DATABASE" in env
                or "mysql" in image_lower
                or "mariadb" in image_lower
            ):
                dump_cmd, restore_cmd = _MYSQL_DUMP_CMD, _MYSQL_RESTORE_CMD
        volumes = sorted_volumes

    if not request.include_database:
        service, dump_cmd, restore_cmd = None, (), ()
    if not request.include_volumes:
        volumes = ()

    database_revision = observation.state.database_revision or runtime.database_revision
    return (
        service,
        dump_cmd,
        restore_cmd,
        volumes,
        service_sources,
        primary_release_id,
        primary_config_id,
        database_revision,
    )


def backup_view(row: Mapping[str, Any], *, now: datetime | None = None) -> BackupOperationView:
    manifest = row["manifest_json"] or {}
    plan = manifest.get("plan") if isinstance(manifest.get("plan"), Mapping) else {}
    entries = tuple(BackupArtifactEntry.model_validate(item) for item in (manifest.get("entries") or ()))
    start_before = parse_ts(plan.get("start_before") or manifest.get("start_before"))
    status = row["status"]
    if now is not None and status in ("pending", "approved"):
        deadline = _deadline_from_payload(manifest)
        if deadline is not None and now >= deadline:
            status = "expired"
    volumes = tuple(plan.get("volumes") if "volumes" in plan else (manifest.get("volumes") or ()))
    return BackupOperationView(
        backup_id=row["backup_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        environment_id=manifest["environment_id"],
        operation_id=row["operation_id"],
        release_id=row["release_id"],
        config_revision_id=plan.get("config_revision_id") or manifest.get("config_revision_id"),
        database_revision=row["database_revision"],
        status=status,
        plan_digest=row["plan_digest"],
        grant_id=row["grant_id"],
        preauthorization_revision=row["preauthorization_revision"],
        database_service=plan.get("database_service") if "database_service" in plan else manifest.get("service"),
        volumes=volumes,
        start_before=start_before,
        note=manifest.get("note"),
        size_bytes=row["size_bytes"],
        sha256_digest=row["sha256_digest"],
        encrypted=bool(manifest.get("encrypted", True)),
        entries=entries,
        reason_code=manifest.get("reason_code"),
        created_by=row["created_by"],
        approved_by=manifest.get("approved_by"),
        created_at=row["created_at"],
        completed_at=row["completed_at"],
    )


def restore_view(row: Mapping[str, Any], *, now: datetime | None = None) -> RestoreOperationView:
    plan_data = row["plan_json"] or {}
    plan = plan_data.get("plan") if isinstance(plan_data.get("plan"), Mapping) else {}
    result = row["result_json"] or {}
    start_before = parse_ts(plan.get("start_before") or plan_data.get("start_before"))
    status = row["status"]
    if now is not None and status in ("pending", "approved"):
        deadline = _deadline_from_payload(plan_data)
        if deadline is not None and now >= deadline:
            status = "expired"
    overwrite_volumes = tuple(
        plan.get("overwrite_volumes") if "overwrite_volumes" in plan else (plan_data.get("volumes") or ())
    )
    overwrite_db = (
        plan.get("overwrite_database_service")
        if "overwrite_database_service" in plan
        else plan_data.get("service")
    )
    return RestoreOperationView(
        restore_id=row["restore_id"],
        backup_id=row["backup_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        environment_id=plan_data["environment_id"],
        operation_id=row["operation_id"],
        expected_sha256=plan.get("expected_sha256") or plan_data["expected_sha256"],
        expected_environment_revision=plan.get("environment_revision")
        if "environment_revision" in plan
        else plan_data["expected_environment_revision"],
        target_release_id=plan.get("source_release_id") or plan_data.get("target_release_id"),
        target_database_revision=plan.get("expected_database_revision") or plan_data.get("target_database_revision"),
        status=status,
        plan_digest=row["plan_digest"],
        grant_id=row["grant_id"],
        overwrite_summary=plan_data.get("overwrite_summary"),
        overwrite_volumes=overwrite_volumes,
        overwrite_database_service=overwrite_db,
        downtime_services=tuple(plan.get("downtime_services") or ()),
        partial_overwrite=bool(result.get("partial_overwrite", False)),
        touched_volumes=tuple(result.get("touched_volumes") or ()),
        database_touched=bool(result.get("database_touched", False)),
        post_database_revision=result.get("post_database_revision"),
        start_before=start_before,
        reason_code=result.get("reason_code") or plan_data.get("reason_code"),
        created_by=plan_data["created_by"],
        approved_by=plan_data.get("approved_by"),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )


_backup_view = backup_view
_restore_view = restore_view


def _envelope(actor, auth, schema: str, target_id: str, request, idempotency_key: str) -> CommandEnvelope:
    intent = CommandIntent(
        request_schema_revision=schema,
        caller=actor.principal,
        scope=auth.scope,
        target=auth.target,
        action=auth.action,
        expected_resource_revision=0,
    )
    body = DeliveryCommandBody(target_id=target_id, request=request.model_dump(mode="json"))
    return CommandEnvelope(
        **intent.model_dump(),
        command_id=uuid4().hex,
        idempotency_key=idempotency_key,
        request_digest=request_digest(intent, body),
    )


def _resolve_backup_preauthorization(uow: UnitOfWork, project_id: str, binding_id: str, auth, now: datetime):
    grant = current_authorization(uow.connection, project_id, binding_id)
    if (
        grant.scope is None
        or grant.command_id is None
        or grant.updated_by is None
        or now >= grant.scope.expires_at
        or "backup" not in grant.scope.actions
    ):
        return None
    try:
        grantor = actor_for_command(uow, grant.command_id)
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, grantor, resource, "project.manage")
        authorize_current(uow, grantor, resource, "deployment.approve")
        maint_auth = authorize_current(uow, grantor, resource, "maintenance.approve").envelope
    except IdentityError:
        return None
    if (
        maint_auth.policy_revision != auth.policy_revision
        or maint_auth.permission_revision != auth.permission_revision
    ):
        return None
    return grant, maint_auth


def _restore_overwrite_summary(
    backup_id: str,
    database_service: str | None,
    volumes: tuple[str, ...],
    downtime_services: tuple[str, ...],
) -> str:
    targets: list[str] = []
    if database_service:
        targets.append(f"数据库服务 {database_service}")
    if volumes:
        targets.append("数据卷 " + "、".join(volumes))
    target_desc = "和".join(targets) if targets else "环境数据"
    if downtime_services:
        downtime_desc = "、".join(downtime_services)
        return f"使用备份 {backup_id} 覆盖{target_desc}，恢复期间服务 {downtime_desc} 将短暂中断。"
    return f"使用备份 {backup_id} 覆盖{target_desc}。"


def create_backup(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    request: CreateBackupRequest,
    *,
    idempotency_key: str,
) -> BackupOperationView:
    """生成不可变备份计划；若环境预授权允许 backup 且授权人权限有效则直接自动批准。"""
    if not request.include_database and not request.include_volumes:
        raise TaskBoundaryError("backup_target_empty", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = _envelope(actor, auth, "backup-create-r2", binding_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        if target_reconciliation_pending(db, binding.installation_id):
            raise TaskBoundaryError("backup_environment_busy", status_code=409)
        target, observation, now = fresh_target(db, binding)
        if environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
        ) is not None:
            raise TaskBoundaryError("backup_environment_busy", status_code=409)

        runtime = resolve_environment_runtime(db, project_id, row, now)
        confirmed_plan_obj = confirmed_plan_record(db, row)
        confirmed_plan = confirmed_plan_obj.value if confirmed_plan_obj is not None else None
        if observation.state.environment_revision != row["environment_revision"]:
            raise TaskBoundaryError("backup_state_changed", status_code=409)

        (
            service,
            dump_cmd,
            restore_cmd,
            volumes,
            service_sources,
            effective_release_id,
            effective_config_id,
            database_revision,
        ) = _infer_backup_spec(db, project_id, binding, observation, runtime, confirmed_plan, request)

        preauth = _resolve_backup_preauthorization(uow, project_id, binding_id, auth, now)
        start_before = (now + _APPROVAL_TTL).astimezone(UTC)
        if preauth is not None and preauth[0].scope.expires_at < start_before:
            start_before = preauth[0].scope.expires_at.astimezone(UTC)

        backup_id = "backup-" + uuid4().hex[:24]
        operation_id = "backup-" + uuid4().hex
        plan = BackupPlan(
            operation_id=operation_id,
            project_id=project_id,
            binding_id=binding_id,
            target_id=binding.target_id,
            installation_id=binding.installation_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            environment_revision=row["environment_revision"],
            release_id=effective_release_id,
            config_revision_id=effective_config_id,
            database_service=service,
            database_command=dump_cmd,
            volumes=volumes,
            service_sources=service_sources,
            start_before=start_before,
            expected_state_digest=delivery_digest(observation.state),
            policy_revision=auth.policy_revision,
            authorization_revision=auth.permission_revision,
        )
        plan_digest = plan.digest()

        if preauth is not None:
            grant, _ = preauth
            initial_status = "approved"
            preauth_rev = grant.revision
            approved_by = grant.updated_by
            approval_command_id = grant.command_id
            approved_at = now.astimezone(UTC).isoformat()
            expires_at = start_before.isoformat()
        else:
            initial_status = "pending"
            preauth_rev = None
            approved_by = None
            approval_command_id = None
            approved_at = None
            expires_at = None

        manifest = {
            "plan": plan.model_dump(mode="json"),
            "environment_id": binding.environment_id,
            "config_revision_id": effective_config_id,
            "environment_revision": row["environment_revision"],
            "note": request.note,
            "include_database": request.include_database,
            "include_volumes": request.include_volumes,
            "service": service,
            "dump_command": list(dump_cmd),
            "restore_command": list(restore_cmd),
            "volumes": list(volumes),
            "encrypted": True,
            "entries": [],
            "reason_code": None,
            "approved_by": approved_by,
            "approval_command_id": approval_command_id,
            "approved_at": approved_at,
            "expires_at": expires_at,
            "start_before": start_before.isoformat(),
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "revision": 1,
        }
        register_operation(
            db,
            operation_id=operation_id,
            project_id=project_id,
            kind="backup",
            owner_kind="environment",
            owner_id=binding_id,
            record_id=backup_id,
            command_id=envelope.command_id,
            request_digest=envelope.request_digest,
            authorization_action=envelope.action,
            input_version=plan_digest,
        )
        db.execute(insert(environment_backups).values(
            backup_id=backup_id,
            project_id=project_id,
            binding_id=binding_id,
            operation_id=operation_id,
            release_id=effective_release_id,
            database_revision=database_revision,
            status=initial_status,
            plan_digest=plan_digest,
            grant_id=None,
            preauthorization_revision=preauth_rev,
            size_bytes=None,
            sha256_digest=None,
            manifest_json=manifest,
            command_id=envelope.command_id,
            created_by=auth.caller.subject_id,
            created_at=now,
            completed_at=None,
        ))
        saved = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        )).mappings().one()
        view = backup_view(saved, now=now)
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_backup",
            aggregate_id=backup_id,
            aggregate_version=1,
            event_type="environment_backup." + initial_status,
            schema_version=BACKUP_EVENT_SCHEMA,
            payload=view,
        )
        save_result(db, envelope, view, status_code=201, authorization=auth)
        return view


def approve_backup(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    backup_id: str,
    request: ApproveBackupRequest,
    *,
    idempotency_key: str,
) -> BackupOperationView:
    """人工批准待审批的环境备份计划。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("backup_approval_requires_human", status_code=403)
    if request.backup_id is not None and request.backup_id != backup_id:
        raise TaskBoundaryError("backup_approval_mismatch", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        envelope = _envelope(actor, auth, "backup-approve-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        backup = db.execute(select(environment_backups).where(
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()).mappings().one_or_none()
        if backup is None:
            raise TaskBoundaryError("backup_not_found", status_code=404)
        if backup["status"] != "pending":
            raise TaskBoundaryError("backup_approval_mismatch", status_code=409)
        if request.plan_digest is not None and request.plan_digest != backup["plan_digest"]:
            raise TaskBoundaryError("backup_approval_mismatch", status_code=409)

        manifest = dict(backup["manifest_json"] or {})
        raw_plan = manifest.get("plan")
        if not isinstance(raw_plan, Mapping):
            raise TaskBoundaryError("backup_plan_invalid", status_code=409)
        plan = BackupPlan.model_validate(raw_plan)
        if plan.digest() != backup["plan_digest"]:
            raise TaskBoundaryError("backup_approval_mismatch", status_code=409)

        if target_reconciliation_pending(db, binding.installation_id):
            raise TaskBoundaryError("backup_environment_busy", status_code=409)
        target, observation, now = fresh_target(db, binding)
        if environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
            exclude_operation_id=backup["operation_id"],
        ) is not None:
            raise TaskBoundaryError("backup_environment_busy", status_code=409)
        if now >= plan.start_before:
            raise TaskBoundaryError("backup_plan_expired", status_code=409)
        if (
            row["environment_revision"] != plan.environment_revision
            or target.executor_instance != plan.executor_instance
            or target.generation != plan.generation
            or observation.state.unregistered_resources
            or delivery_digest(observation.state) != plan.expected_state_digest
        ):
            raise TaskBoundaryError("backup_state_changed", status_code=409)
        if auth.policy_revision != plan.policy_revision or auth.permission_revision != plan.authorization_revision:
            raise TaskBoundaryError("backup_policy_changed", status_code=409)

        runtime = resolve_environment_runtime(db, project_id, row, now)
        require_live_source_ready(runtime)

        sessions = device_sessions.c
        session_expires = db.scalar(select(sessions.expires_at).where(
            sessions.session_id == actor.audit_session_id,
            sessions.user_id == auth.caller.subject_id,
            sessions.revoked_at.is_(None),
            sessions.issued_at <= now,
        ))
        if session_expires is None or now >= session_expires:
            raise TaskBoundaryError("deployment_approval_credential_not_current", status_code=403)

        expires_at = min(plan.start_before, session_expires)
        next_rev = int(manifest.get("revision", 1)) + 1
        manifest.update({
            "approved_by": auth.caller.subject_id,
            "approval_command_id": envelope.command_id,
            "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": expires_at.astimezone(UTC).isoformat(),
            "revision": next_rev,
        })
        db.execute(update(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        ).values(status="approved", manifest_json=manifest))
        saved = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        )).mappings().one()
        view = backup_view(saved, now=now)
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_backup",
            aggregate_id=backup_id,
            aggregate_version=next_rev,
            event_type="environment_backup.approved",
            schema_version=BACKUP_EVENT_SCHEMA,
            payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


def list_backups(engine, actor, project_id: str, binding_id: str) -> BackupListView:
    """列出环境备份记录与当前用户维护权限。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        _ensure_binding_exists(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        role = role_bindings.c
        actions = {
            action
            for granted in db.scalars(select(role.actions).where(
                role.project_id == project_id,
                role.user_id == actor.principal.subject_id,
                role.revoked_at.is_(None),
            ))
            for action in granted
        }
        rows = db.execute(
            select(environment_backups)
            .where(
                environment_backups.c.project_id == project_id,
                environment_backups.c.binding_id == binding_id,
            )
            .order_by(environment_backups.c.created_at.desc(), environment_backups.c.backup_id.desc())
            .limit(128)
        ).mappings().all()
        return BackupListView(
            items=tuple(backup_view(row, now=now) for row in rows),
            can_manage=auth.role == "project_owner" or "maintenance.request" in actions,
            can_approve=auth.role == "project_owner" or "maintenance.approve" in actions,
        )


def delete_backup(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    backup_id: str,
    request: DeleteBackupRequest,
    *,
    idempotency_key: str,
) -> BackupOperationView:
    """删除无活跃恢复依赖的环境备份记录。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = _envelope(actor, auth, "backup-delete-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        backup = db.execute(select(environment_backups).where(
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()).mappings().one_or_none()
        if backup is None:
            raise TaskBoundaryError("backup_not_found", status_code=404)
        now = db.scalar(select(func.clock_timestamp()))
        if backup["status"] == "deleted":
            view = backup_view(backup, now=now)
            save_result(db, envelope, view, status_code=200, authorization=auth)
            return view

        if backup["status"] in {"issued", "running", "unknown"}:
            raise TaskBoundaryError("backup_in_progress", status_code=409)
        if backup["status"] == "approved":
            deadline = _deadline_from_payload(backup["manifest_json"])
            if deadline is None or now < deadline:
                raise TaskBoundaryError("backup_in_progress", status_code=409)

        restore_rows = db.execute(select(environment_restores.c.status, environment_restores.c.plan_json).where(
            environment_restores.c.backup_id == backup_id,
            environment_restores.c.status.in_(("pending", "approved", "issued", "running", "unknown")),
        )).mappings().all()
        for rrow in restore_rows:
            if rrow["status"] in {"issued", "running", "unknown"}:
                raise TaskBoundaryError("backup_restore_active", status_code=409)
            deadline = _deadline_from_payload(rrow["plan_json"])
            if deadline is None or now < deadline:
                raise TaskBoundaryError("backup_restore_active", status_code=409)

        if target_reconciliation_pending(db, binding.installation_id) or environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
            exclude_operation_id=backup["operation_id"],
        ) is not None:
            raise TaskBoundaryError("backup_environment_busy", status_code=409)

        manifest = dict(backup["manifest_json"] or {})
        next_rev = int(manifest.get("revision", 1)) + 1
        manifest.update({
            "delete_reason": request.reason,
            "deleted_by": auth.caller.subject_id,
            "deleted_at": now.astimezone(UTC).isoformat(),
            "revision": next_rev,
        })
        db.execute(update(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        ).values(status="deleted", manifest_json=manifest))
        saved = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        )).mappings().one()
        view = backup_view(saved, now=now)
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_backup",
            aggregate_id=backup_id,
            aggregate_version=next_rev,
            event_type="environment_backup.deleted",
            schema_version=BACKUP_EVENT_SCHEMA,
            payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


def create_restore(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    backup_id: str,
    request: CreateRestoreRequest,
    *,
    idempotency_key: str,
) -> RestoreOperationView:
    """生成数据恢复计划并停在待人工审批状态，覆盖数据绝不走预授权自动批准。"""
    if not request.acknowledge_downtime:
        raise TaskBoundaryError("restore_downtime_acknowledgement_required", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.request").authorization.envelope
        envelope = _envelope(actor, auth, "restore-create-r2", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return RestoreOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        if request.incident_id is not None:
            from modules.operations.application import read_incident

            incident = read_incident(db, project_id, request.incident_id)
            if incident.binding_id != binding_id:
                raise TaskBoundaryError("restore_incident_mismatch", status_code=409)
        if target_reconciliation_pending(db, binding.installation_id):
            raise TaskBoundaryError("restore_environment_busy", status_code=409)
        target, observation, now = fresh_target(db, binding)
        if environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
        ) is not None:
            raise TaskBoundaryError("restore_environment_busy", status_code=409)

        backup = db.execute(select(environment_backups).where(
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()).mappings().one_or_none()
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
        if (
            observation.state.environment_revision != row["environment_revision"]
            or runtime.version_status in {"uninitialized", "unknown"}
            or not runtime.can_mutate_from_live_source
        ):
            raise TaskBoundaryError("restore_state_changed", status_code=409)

        service_sources = _build_service_sources(binding, observation, runtime, error_code="restore_state_changed")
        init_services = _collect_init_services(db, project_id, runtime, confirmed_plan)
        downtime_services = tuple(role for role in sorted(service_sources) if role not in init_services)

        backup_manifest = backup["manifest_json"] or {}
        backup_plan = backup_manifest.get("plan") if isinstance(backup_manifest.get("plan"), Mapping) else {}
        overwrite_volumes = tuple(
            backup_plan.get("volumes")
            if "volumes" in backup_plan
            else (backup_manifest.get("volumes") or ())
        )
        overwrite_db_service = (
            backup_plan.get("database_service")
            if "database_service" in backup_plan
            else backup_manifest.get("service")
        )
        restore_command = tuple(backup_manifest.get("restore_command") or ())
        source_config_rev = backup_plan.get("config_revision_id") or backup_manifest.get("config_revision_id")

        restore_id = "restore-" + uuid4().hex[:24]
        operation_id = "restore-" + uuid4().hex
        start_before = (now + _APPROVAL_TTL).astimezone(UTC)
        plan = RestorePlan(
            operation_id=operation_id,
            project_id=project_id,
            binding_id=binding_id,
            target_id=binding.target_id,
            installation_id=binding.installation_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            environment_revision=row["environment_revision"],
            backup_id=backup_id,
            source_release_id=backup["release_id"],
            source_config_revision_id=source_config_rev,
            expected_sha256=request.expected_sha256,
            expected_database_revision=backup["database_revision"],
            overwrite_volumes=overwrite_volumes,
            overwrite_database_service=overwrite_db_service,
            restore_command=restore_command,
            downtime_services=downtime_services,
            service_sources=service_sources,
            start_before=start_before,
            expected_state_digest=delivery_digest(observation.state),
            policy_revision=auth.policy_revision,
            authorization_revision=auth.permission_revision,
        )
        plan_digest = plan.digest()
        overwrite_summary = _restore_overwrite_summary(
            backup_id, overwrite_db_service, overwrite_volumes, downtime_services,
        )
        plan_data = {
            "plan": plan.model_dump(mode="json"),
            "environment_id": binding.environment_id,
            "incident_id": request.incident_id,
            "expected_sha256": request.expected_sha256,
            "expected_environment_revision": request.expected_environment_revision,
            "acknowledge_downtime": request.acknowledge_downtime,
            "note": request.note,
            "overwrite_summary": overwrite_summary,
            "target_release_id": backup["release_id"],
            "target_database_revision": backup["database_revision"],
            "service": overwrite_db_service,
            "restore_command": list(restore_command),
            "volumes": list(overwrite_volumes),
            "created_by": auth.caller.subject_id,
            "approved_by": None,
            "approved_at": None,
            "expires_at": None,
            "start_before": start_before.isoformat(),
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "reason_code": None,
            "revision": 1,
        }
        register_operation(
            db,
            operation_id=operation_id,
            project_id=project_id,
            kind="restore",
            owner_kind="environment",
            owner_id=binding_id,
            record_id=restore_id,
            command_id=envelope.command_id,
            request_digest=envelope.request_digest,
            authorization_action=envelope.action,
            input_version=plan_digest,
        )
        db.execute(insert(environment_restores).values(
            restore_id=restore_id,
            backup_id=backup_id,
            project_id=project_id,
            binding_id=binding_id,
            operation_id=operation_id,
            status="pending",
            plan_digest=plan_digest,
            grant_id=None,
            plan_json=plan_data,
            result_json=None,
            command_id=envelope.command_id,
            approval_command_id=None,
            created_at=now,
            finished_at=None,
        ))
        saved = db.execute(select(environment_restores).where(
            environment_restores.c.restore_id == restore_id,
        )).mappings().one()
        view = restore_view(saved, now=now)
        if request.incident_id is not None:
            from modules.operations.responses import record_incident_response

            record_incident_response(
                db,
                incident_id=request.incident_id,
                project_id=project_id,
                binding_id=binding_id,
                kind="restore",
                origin="manual",
                target_kind="restore_operation",
                target_id=restore_id,
                observation_id=observation.observation_id,
                observed_at=observation.observed_at,
                environment_revision=int(row["environment_revision"]),
                release_id=backup["release_id"],
                created_by=auth.caller.subject_id,
                command_id=envelope.command_id,
                metadata={
                    "backup_id": backup_id,
                    "operation_id": operation_id,
                    "overwrite_volumes": list(overwrite_volumes),
                    "overwrite_database_service": overwrite_db_service,
                },
                created_at=now,
            )
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_restore",
            aggregate_id=restore_id,
            aggregate_version=1,
            event_type="environment_restore.pending",
            schema_version=RESTORE_EVENT_SCHEMA,
            payload=view,
        )
        save_result(db, envelope, view, status_code=201, authorization=auth)
        return view


def approve_restore(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    restore_id: str,
    request: ApproveRestoreRequest,
    *,
    idempotency_key: str,
) -> RestoreOperationView:
    """数据恢复必须由已登录且有维护审批权限的用户单独人工批准，严禁预授权或 Agent 代批。"""
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restore_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "maintenance.approve").authorization.envelope
        envelope = _envelope(actor, auth, "restore-approve-r2", restore_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return RestoreOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        restore = db.execute(select(environment_restores).where(
            environment_restores.c.project_id == project_id,
            environment_restores.c.binding_id == binding_id,
            environment_restores.c.restore_id == restore_id,
        ).with_for_update()).mappings().one_or_none()
        if restore is None:
            raise TaskBoundaryError("restore_not_found", status_code=404)
        if restore["status"] != "pending":
            raise TaskBoundaryError("restore_approval_mismatch", status_code=409)
        if request.plan_digest is not None and request.plan_digest != restore["plan_digest"]:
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

        if target_reconciliation_pending(db, binding.installation_id):
            raise TaskBoundaryError("restore_environment_busy", status_code=409)
        target, observation, now = fresh_target(db, binding)
        if environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
            exclude_operation_id=restore["operation_id"],
        ) is not None:
            raise TaskBoundaryError("restore_environment_busy", status_code=409)
        if now >= plan.start_before:
            raise TaskBoundaryError("restore_plan_expired", status_code=409)
        if (
            target.executor_instance != plan.executor_instance
            or target.generation != plan.generation
            or observation.state.unregistered_resources
            or delivery_digest(observation.state) != plan.expected_state_digest
        ):
            raise TaskBoundaryError("restore_state_changed", status_code=409)
        if auth.policy_revision != plan.policy_revision or auth.permission_revision != plan.authorization_revision:
            raise TaskBoundaryError("restore_policy_changed", status_code=409)

        runtime = resolve_environment_runtime(db, project_id, row, now)
        require_live_source_ready(runtime)

        backup = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == restore["backup_id"],
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
        )).mappings().one_or_none()
        if backup is None or backup["status"] != "succeeded" or backup["sha256_digest"] != plan.expected_sha256:
            raise TaskBoundaryError("restore_digest_mismatch", status_code=409)

        sessions = device_sessions.c
        session_expires = db.scalar(select(sessions.expires_at).where(
            sessions.session_id == actor.audit_session_id,
            sessions.user_id == auth.caller.subject_id,
            sessions.revoked_at.is_(None),
            sessions.issued_at <= now,
        ))
        if session_expires is None or now >= session_expires:
            raise TaskBoundaryError("deployment_approval_credential_not_current", status_code=403)

        expires_at = min(plan.start_before, session_expires)
        next_rev = int(plan_data.get("revision", 1)) + 1
        plan_data.update({
            "approved_by": auth.caller.subject_id,
            "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": expires_at.astimezone(UTC).isoformat(),
            "revision": next_rev,
        })
        db.execute(update(environment_restores).where(
            environment_restores.c.restore_id == restore_id,
        ).values(status="approved", approval_command_id=envelope.command_id, plan_json=plan_data))
        saved = db.execute(select(environment_restores).where(
            environment_restores.c.restore_id == restore_id,
        )).mappings().one()
        view = restore_view(saved, now=now)
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_restore",
            aggregate_id=restore_id,
            aggregate_version=next_rev,
            event_type="environment_restore.approved",
            schema_version=RESTORE_EVENT_SCHEMA,
            payload=view,
        )
        save_result(db, envelope, view, status_code=200, authorization=auth)
        return view


def list_restores(engine, actor, project_id: str, binding_id: str) -> RestoreListView:
    """列出环境数据恢复记录。"""
    with UnitOfWork(engine) as uow:
        db = uow.connection
        delivery_context(uow, actor, project_id, "resource.read")
        _ensure_binding_exists(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        rows = db.execute(
            select(environment_restores)
            .where(
                environment_restores.c.project_id == project_id,
                environment_restores.c.binding_id == binding_id,
            )
            .order_by(environment_restores.c.created_at.desc(), environment_restores.c.restore_id.desc())
            .limit(128)
        ).mappings().all()
        return RestoreListView(items=tuple(restore_view(row, now=now) for row in rows))
