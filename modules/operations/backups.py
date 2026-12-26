"""环境在线备份与还原控制面及 Remote Agent 通道对接。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import _database_service_role
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_bindings
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.target_facts import latest_observation, read_target, target_reconciliation_pending
from modules.execution.operation_index import register_operation
from modules.identity.actors import AuthenticatedActor
from modules.identity.tables import role_bindings
from modules.operations.backup_tables import environment_backups, environment_restores
from modules.operations.drift import effective_plan_id
from modules.operations.restart_tables import restart_unconfirmed
from modules.sync.events import append_event
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.backups import (
    ApproveBackupRequest,
    ApproveRestoreRequest,
    BackupArtifactEntry,
    BackupListView,
    BackupOperationView,
    CreateBackupRequest,
    CreateRestoreRequest,
    DeleteBackupRequest,
    RemoteBackupJob,
    RemoteBackupResult,
    RemoteRestoreJob,
    RemoteRestoreResult,
    RestoreListView,
    RestoreOperationView,
)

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


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _active_backup_or_restore(db, binding_id: str, now: datetime) -> bool:
    b = environment_backups.c
    backup_rows = db.execute(select(b.status, b.manifest_json).where(
        b.binding_id == binding_id,
        b.status.in_(("pending", "approved", "running", "unknown")),
    )).mappings().all()
    for row in backup_rows:
        if row["status"] == "approved":
            expires = _parse_ts((row["manifest_json"] or {}).get("expires_at"))
            if expires is not None and now >= expires:
                continue
        return True
    r = environment_restores.c
    restore_rows = db.execute(select(r.status, r.plan_json).where(
        r.binding_id == binding_id,
        r.status.in_(("pending", "approved", "running", "unknown")),
    )).mappings().all()
    for row in restore_rows:
        if row["status"] == "approved":
            expires = _parse_ts((row["plan_json"] or {}).get("expires_at"))
            if expires is not None and now >= expires:
                continue
        return True
    return False


def _infer_backup_spec(db, project_id: str, binding_id: str, env_revision: int, release, request: CreateBackupRequest):
    plan_id = db.scalar(select(effective_plan_id(binding_id, env_revision)))
    normalized = read_object(db, project_id, "plan", plan_id).value.normalized_spec if plan_id else None
    services = normalized.services if normalized is not None else release.runtime.services
    declared_volumes = tuple(sorted(normalized.volumes if normalized is not None else release.runtime.volumes))

    cfg = release.definition.backup
    if cfg is not None:
        service = cfg.service
        dump_cmd = tuple(cfg.dump_command)
        restore_cmd = tuple(cfg.restore_command)
        volumes = tuple(cfg.volumes) if cfg.volumes else declared_volumes
    else:
        service = _database_service_role(release.definition, services)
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
            elif "MYSQL_DATABASE" in env or "MARIADB_DATABASE" in env or "mysql" in image_lower or "mariadb" in image_lower:
                dump_cmd, restore_cmd = _MYSQL_DUMP_CMD, _MYSQL_RESTORE_CMD
        volumes = declared_volumes

    if not request.include_database:
        service, dump_cmd, restore_cmd = None, (), ()
    if not request.include_volumes:
        volumes = ()
    return service, dump_cmd, restore_cmd, volumes


def _backup_view(row) -> BackupOperationView:
    manifest = row["manifest_json"] or {}
    entries = tuple(BackupArtifactEntry.model_validate(item) for item in (manifest.get("entries") or ()))
    return BackupOperationView(
        backup_id=row["backup_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        environment_id=manifest["environment_id"],
        operation_id=row["operation_id"],
        release_id=row["release_id"],
        config_revision_id=manifest.get("config_revision_id"),
        database_revision=row["database_revision"],
        status=row["status"],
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


def _restore_view(row) -> RestoreOperationView:
    plan = row["plan_json"] or {}
    result = row["result_json"] or {}
    return RestoreOperationView(
        restore_id=row["restore_id"],
        backup_id=row["backup_id"],
        project_id=row["project_id"],
        binding_id=row["binding_id"],
        environment_id=plan["environment_id"],
        operation_id=row["operation_id"],
        expected_sha256=plan["expected_sha256"],
        expected_environment_revision=plan["expected_environment_revision"],
        target_release_id=plan.get("target_release_id"),
        target_database_revision=plan.get("target_database_revision"),
        status=row["status"],
        reason_code=result.get("reason_code") or plan.get("reason_code"),
        created_by=plan["created_by"],
        approved_by=plan.get("approved_by"),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )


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


BACKUP_EVENT_SCHEMA = "backup-event-r1"
RESTORE_EVENT_SCHEMA = "restore-event-r1"


def create_backup(
    engine,
    actor,
    project_id: str,
    binding_id: str,
    request: CreateBackupRequest,
    *,
    idempotency_key: str,
) -> BackupOperationView:
    if not request.include_database and not request.include_volumes:
        raise TaskBoundaryError("backup_target_empty", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "project.manage").authorization.envelope
        envelope = _envelope(actor, auth, "backup-create-r1", binding_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        if not row["release_id"]:
            raise TaskBoundaryError("backup_environment_not_deployed", status_code=409)
        now = db.scalar(select(func.clock_timestamp()))
        if (
            row["active_operation_id"]
            or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding_id)
            or _active_backup_or_restore(db, binding_id, now)
        ):
            raise TaskBoundaryError("backup_environment_busy", status_code=409)

        target = read_target(db, project_id, binding.target_id, binding.installation_id)
        release = read_object(db, project_id, "release", row["release_id"]).value
        observation = latest_observation(db, binding, current_only=True)
        migrations = release.definition.deployment_migrations()
        database_revision = (
            observation.state.database_revision
            if observation is not None
            else (migrations[-1].revision if migrations else None)
        )
        service, dump_cmd, restore_cmd, volumes = _infer_backup_spec(
            db, project_id, binding_id, row["environment_revision"], release, request,
        )
        backup_id = "backup-" + uuid4().hex[:24]
        operation_id = "backup-" + uuid4().hex
        manifest = {
            "environment_id": binding.environment_id,
            "config_revision_id": row["config_revision_id"],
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
            "approved_by": None,
            "approval_command_id": None,
            "approved_at": None,
            "expires_at": None,
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "revision": 1,
        }
        register_operation(
            db, operation_id=operation_id, project_id=project_id, kind="backup",
            owner_kind="environment", owner_id=binding_id, record_id=backup_id,
            command_id=envelope.command_id, request_digest=envelope.request_digest,
            authorization_action=envelope.action, input_version=str(row["environment_revision"]),
        )
        db.execute(insert(environment_backups).values(
            backup_id=backup_id,
            project_id=project_id,
            binding_id=binding_id,
            operation_id=operation_id,
            release_id=row["release_id"],
            database_revision=database_revision,
            status="pending",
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
        view = _backup_view(saved)
        append_event(
            db,
            command_id=envelope.command_id,
            project_id=project_id,
            aggregate_kind="environment_backup",
            aggregate_id=backup_id,
            aggregate_version=1,
            event_type="environment_backup.pending",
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
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("backup_approval_requires_human", status_code=403)
    if request.backup_id != backup_id:
        raise TaskBoundaryError("backup_approval_mismatch", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "deployment.approve").authorization.envelope
        envelope = _envelope(actor, auth, "backup-approve-r1", backup_id, request, idempotency_key)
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
        if (
            row["active_operation_id"]
            or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding_id)
        ):
            raise TaskBoundaryError("backup_environment_busy", status_code=409)

        target = read_target(db, project_id, binding.target_id, binding.installation_id)
        now = db.scalar(select(func.clock_timestamp()))
        manifest = dict(backup["manifest_json"] or {})
        next_rev = int(manifest.get("revision", 1)) + 1
        manifest.update({
            "approved_by": auth.caller.subject_id,
            "approval_command_id": envelope.command_id,
            "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": (now + _APPROVAL_TTL).astimezone(UTC).isoformat(),
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "revision": next_rev,
        })
        db.execute(update(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        ).values(status="approved", manifest_json=manifest))
        saved = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == backup_id,
        )).mappings().one()
        view = _backup_view(saved)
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
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "resource.read").authorization.envelope
        lock_binding(db, project_id, binding_id)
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
            items=tuple(_backup_view(row) for row in rows),
            can_manage=auth.role == "project_owner" or "project.manage" in actions,
            can_approve=auth.role == "project_owner" or "deployment.approve" in actions,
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
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "project.manage").authorization.envelope
        envelope = _envelope(actor, auth, "backup-delete-r1", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return BackupOperationView.model_validate(replay.result)

        lock_binding(db, project_id, binding_id)
        backup = db.execute(select(environment_backups).where(
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
            environment_backups.c.backup_id == backup_id,
        ).with_for_update()).mappings().one_or_none()
        if backup is None:
            raise TaskBoundaryError("backup_not_found", status_code=404)
        if backup["status"] == "deleted":
            view = _backup_view(backup)
            save_result(db, envelope, view, status_code=200, authorization=auth)
            return view
        if backup["status"] in {"approved", "running", "unknown"}:
            raise TaskBoundaryError("backup_in_progress", status_code=409)
        active_restore = db.scalar(select(select(environment_restores.c.restore_id).where(
            environment_restores.c.backup_id == backup_id,
            environment_restores.c.status.in_(("pending", "approved", "running", "unknown")),
        ).exists()))
        if active_restore:
            raise TaskBoundaryError("backup_restore_active", status_code=409)

        now = db.scalar(select(func.clock_timestamp()))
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
        view = _backup_view(saved)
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
    if not request.acknowledge_downtime:
        raise TaskBoundaryError("restore_downtime_acknowledgement_required", status_code=422)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "project.manage").authorization.envelope
        envelope = _envelope(actor, auth, "restore-create-r1", backup_id, request, idempotency_key)
        if replay := lock_and_get(db, envelope):
            return RestoreOperationView.model_validate(replay.result)

        row, binding = lock_binding(db, project_id, binding_id)
        now = db.scalar(select(func.clock_timestamp()))
        if (
            row["active_operation_id"]
            or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding_id)
            or _active_backup_or_restore(db, binding_id, now)
        ):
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

        target = read_target(db, project_id, binding.target_id, binding.installation_id)
        backup_manifest = backup["manifest_json"] or {}
        restore_id = "restore-" + uuid4().hex[:24]
        operation_id = "restore-" + uuid4().hex
        plan_data = {
            "environment_id": binding.environment_id,
            "expected_sha256": request.expected_sha256,
            "expected_environment_revision": request.expected_environment_revision,
            "acknowledge_downtime": request.acknowledge_downtime,
            "note": request.note,
            "target_release_id": backup["release_id"],
            "target_database_revision": backup["database_revision"],
            "service": backup_manifest.get("service"),
            "restore_command": list(backup_manifest.get("restore_command") or ()),
            "volumes": list(backup_manifest.get("volumes") or ()),
            "created_by": auth.caller.subject_id,
            "approved_by": None,
            "approved_at": None,
            "expires_at": None,
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "reason_code": None,
            "revision": 1,
        }
        register_operation(
            db, operation_id=operation_id, project_id=project_id, kind="restore",
            owner_kind="environment", owner_id=binding_id, record_id=restore_id,
            command_id=envelope.command_id, request_digest=envelope.request_digest,
            authorization_action=envelope.action, input_version=str(request.expected_environment_revision),
        )
        db.execute(insert(environment_restores).values(
            restore_id=restore_id,
            backup_id=backup_id,
            project_id=project_id,
            binding_id=binding_id,
            operation_id=operation_id,
            status="pending",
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
        view = _restore_view(saved)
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
    if not isinstance(actor, AuthenticatedActor):
        raise TaskBoundaryError("restore_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        auth = delivery_context(uow, actor, project_id, "deployment.approve").authorization.envelope
        envelope = _envelope(actor, auth, "restore-approve-r1", restore_id, request, idempotency_key)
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
        if (
            row["active_operation_id"]
            or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding_id)
        ):
            raise TaskBoundaryError("restore_environment_busy", status_code=409)

        plan_data = dict(restore["plan_json"] or {})
        if request.expected_sha256 != plan_data.get("expected_sha256"):
            raise TaskBoundaryError("restore_digest_mismatch", status_code=409)
        if row["environment_revision"] != plan_data.get("expected_environment_revision"):
            raise TaskBoundaryError("restore_environment_revision_mismatch", status_code=409)
        backup = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == restore["backup_id"],
            environment_backups.c.project_id == project_id,
            environment_backups.c.binding_id == binding_id,
        )).mappings().one_or_none()
        if backup is None or backup["status"] != "succeeded" or backup["sha256_digest"] != request.expected_sha256:
            raise TaskBoundaryError("restore_digest_mismatch", status_code=409)

        target = read_target(db, project_id, binding.target_id, binding.installation_id)
        now = db.scalar(select(func.clock_timestamp()))
        next_rev = int(plan_data.get("revision", 1)) + 1
        plan_data.update({
            "approved_by": auth.caller.subject_id,
            "approved_at": now.astimezone(UTC).isoformat(),
            "expires_at": (now + _APPROVAL_TTL).astimezone(UTC).isoformat(),
            "executor_instance": target.executor_instance,
            "generation": target.generation,
            "revision": next_rev,
        })
        db.execute(update(environment_restores).where(
            environment_restores.c.restore_id == restore_id,
        ).values(status="approved", approval_command_id=envelope.command_id, plan_json=plan_data))
        saved = db.execute(select(environment_restores).where(
            environment_restores.c.restore_id == restore_id,
        )).mappings().one()
        view = _restore_view(saved)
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
    with UnitOfWork(engine) as uow:
        db = uow.connection
        delivery_context(uow, actor, project_id, "resource.read")
        lock_binding(db, project_id, binding_id)
        rows = db.execute(
            select(environment_restores)
            .where(
                environment_restores.c.project_id == project_id,
                environment_restores.c.binding_id == binding_id,
            )
            .order_by(environment_restores.c.created_at.desc(), environment_restores.c.restore_id.desc())
            .limit(128)
        ).mappings().all()
        return RestoreListView(items=tuple(_restore_view(row) for row in rows))


def _load_bindings_map(connection, binding_ids) -> dict[str, EnvironmentBinding]:
    if not binding_ids:
        return {}
    rows = connection.execute(select(
        environment_bindings.c.binding_id, environment_bindings.c.value_json,
    ).where(environment_bindings.c.binding_id.in_(binding_ids))).all()
    return {row.binding_id: EnvironmentBinding.model_validate(row.value_json) for row in rows}


def poll_backup_or_restore(
    connection,
    binding_ids,
    target,
) -> tuple[RemoteBackupJob | None, RemoteRestoreJob | None]:
    """查询目标机当前待领取或待核对的已审批备份与还原任务。"""
    ids = tuple(binding_ids)
    if not ids:
        return None, None
    now = connection.scalar(select(func.clock_timestamp()))
    bindings = _load_bindings_map(connection, ids)

    restore_job: RemoteRestoreJob | None = None
    r = environment_restores.c
    restore_rows = connection.execute(
        select(environment_restores)
        .where(r.binding_id.in_(ids), r.status.in_(("approved", "running", "unknown")))
        .order_by(r.created_at.asc())
        .limit(16)
    ).mappings().all()
    for row in restore_rows:
        plan = row["plan_json"] or {}
        if (
            plan.get("executor_instance") != target.executor_instance
            or plan.get("generation") != target.generation
        ):
            continue
        expires_at = _parse_ts(plan.get("expires_at"))
        if expires_at is None or (row["status"] == "approved" and now >= expires_at):
            continue
        binding = bindings.get(row["binding_id"])
        if binding is None:
            continue
        restore_job = RemoteRestoreJob(
            restore_id=row["restore_id"],
            backup_id=row["backup_id"],
            operation_id=row["operation_id"],
            binding=binding,
            expected_sha256=plan["expected_sha256"],
            expected_environment_revision=plan["expected_environment_revision"],
            service=plan.get("service"),
            restore_command=tuple(plan.get("restore_command") or ()),
            volumes=tuple(plan.get("volumes") or ()),
            executor_instance=target.executor_instance,
            generation=target.generation,
            expires_at=expires_at,
        )
        break

    backup_job: RemoteBackupJob | None = None
    b = environment_backups.c
    backup_rows = connection.execute(
        select(environment_backups)
        .where(b.binding_id.in_(ids), b.status.in_(("approved", "running", "unknown")))
        .order_by(b.created_at.asc())
        .limit(16)
    ).mappings().all()
    for row in backup_rows:
        manifest = row["manifest_json"] or {}
        if (
            manifest.get("executor_instance") != target.executor_instance
            or manifest.get("generation") != target.generation
        ):
            continue
        expires_at = _parse_ts(manifest.get("expires_at"))
        if expires_at is None or (row["status"] == "approved" and now >= expires_at):
            continue
        binding = bindings.get(row["binding_id"])
        if binding is None:
            continue
        backup_job = RemoteBackupJob(
            backup_id=row["backup_id"],
            operation_id=row["operation_id"],
            binding=binding,
            release_id=row["release_id"],
            database_revision=row["database_revision"],
            service=manifest.get("service"),
            dump_command=tuple(manifest.get("dump_command") or ()),
            volumes=tuple(manifest.get("volumes") or ()),
            include_database=bool(manifest.get("include_database", True)),
            include_volumes=bool(manifest.get("include_volumes", True)),
            executor_instance=target.executor_instance,
            generation=target.generation,
            expires_at=expires_at,
        )
        break

    return backup_job, restore_job


def _verify_target_scope(connection, binding_id: str, target) -> None:
    raw = connection.scalar(select(environment_bindings.c.value_json).where(
        environment_bindings.c.binding_id == binding_id,
    ))
    if raw is None:
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    binding = EnvironmentBinding.model_validate(raw)
    if binding.target_id != target.target_id or binding.installation_id != target.installation_id:
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)


def record_backup_result(connection, target, result: RemoteBackupResult) -> dict[str, str]:
    b = environment_backups.c
    row = connection.execute(select(environment_backups).where(
        b.backup_id == result.backup_id,
        b.operation_id == result.operation_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("remote_backup_not_found", status_code=404)
    _verify_target_scope(connection, row["binding_id"], target)
    manifest = dict(row["manifest_json"] or {})
    if (
        result.executor_instance != target.executor_instance
        or result.generation != target.generation
        or manifest.get("executor_instance") != result.executor_instance
        or manifest.get("generation") != result.generation
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    digest = delivery_digest(result)
    response = {"digest": digest, "status": result.status}
    if manifest.get("last_result_digest") == digest and row["status"] == result.status:
        return response
    if row["status"] not in {"approved", "running", "unknown"}:
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    if result.status == "succeeded" and (result.sha256_digest is None or result.size_bytes is None):
        raise TaskBoundaryError("remote_result_binding_invalid")

    next_rev = int(manifest.get("revision", 1)) + 1
    manifest.update({
        "encrypted": result.encrypted,
        "entries": [item.model_dump(mode="json") for item in result.entries],
        "reason_code": result.reason_code,
        "observed_at": result.observed_at.astimezone(UTC).isoformat(),
        "last_result_digest": digest,
        "revision": next_rev,
    })
    completed_at = result.observed_at if result.status in {"succeeded", "failed"} else None
    connection.execute(update(environment_backups).where(b.backup_id == result.backup_id).values(
        status=result.status,
        size_bytes=result.size_bytes if result.size_bytes is not None else row["size_bytes"],
        sha256_digest=result.sha256_digest if result.sha256_digest is not None else row["sha256_digest"],
        manifest_json=manifest,
        completed_at=completed_at,
    ))
    saved = connection.execute(select(environment_backups).where(
        b.backup_id == result.backup_id,
    )).mappings().one()
    append_event(
        connection,
        command_id=manifest.get("approval_command_id") or row["command_id"],
        project_id=row["project_id"],
        aggregate_kind="environment_backup",
        aggregate_id=result.backup_id,
        aggregate_version=next_rev,
        event_type="environment_backup." + result.status,
        schema_version=BACKUP_EVENT_SCHEMA,
        payload=_backup_view(saved),
    )
    return response


def record_restore_result(connection, target, result: RemoteRestoreResult) -> dict[str, str]:
    r = environment_restores.c
    row = connection.execute(select(environment_restores).where(
        r.restore_id == result.restore_id,
        r.backup_id == result.backup_id,
        r.operation_id == result.operation_id,
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("remote_restore_not_found", status_code=404)
    _verify_target_scope(connection, row["binding_id"], target)
    plan_data = dict(row["plan_json"] or {})
    if (
        result.executor_instance != target.executor_instance
        or result.generation != target.generation
        or plan_data.get("executor_instance") != result.executor_instance
        or plan_data.get("generation") != result.generation
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    digest = delivery_digest(result)
    response = {"digest": digest, "status": result.status}
    result_dump = result.model_dump(mode="json")
    if row["result_json"] == result_dump and row["status"] == result.status:
        return response
    if row["status"] not in {"approved", "running", "unknown"}:
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    if result.status == "succeeded" and result.verified_sha256 != plan_data.get("expected_sha256"):
        raise TaskBoundaryError("remote_result_binding_invalid")

    next_rev = int(plan_data.get("revision", 1)) + 1
    plan_data["revision"] = next_rev
    plan_data["reason_code"] = result.reason_code
    finished_at = result.observed_at if result.status in {"succeeded", "failed"} else None
    connection.execute(update(environment_restores).where(r.restore_id == result.restore_id).values(
        status=result.status,
        plan_json=plan_data,
        result_json=result_dump,
        finished_at=finished_at,
    ))
    saved = connection.execute(select(environment_restores).where(
        r.restore_id == result.restore_id,
    )).mappings().one()
    append_event(
        connection,
        command_id=row["approval_command_id"] or row["command_id"],
        project_id=row["project_id"],
        aggregate_kind="environment_restore",
        aggregate_id=result.restore_id,
        aggregate_version=next_rev,
        event_type="environment_restore." + result.status,
        schema_version=RESTORE_EVENT_SCHEMA,
        payload=_restore_view(saved),
    )
    return response
