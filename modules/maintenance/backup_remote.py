"""环境在线备份与数据恢复的远端轮询、在线许可签发与结果核对。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import case, func, select, update

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import (
    binding_installation_id,
    binding_target_id,
    lock_binding,
)
from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.delivery.environment_state import require_live_source_ready, resolve_environment_runtime
from modules.delivery.preauthorization import current_authorization
from modules.delivery.remote_permits import verify_mapping
from modules.delivery.remote_store import save_projection
from modules.delivery.remote_tables import remote_grants
from modules.delivery.target_facts import (
    fresh_target,
    lock_target_execution,
    read_target,
    target_reconciliation_pending,
)
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.tables import device_sessions
from modules.maintenance.backups import (
    BACKUP_EVENT_SCHEMA,
    RESTORE_EVENT_SCHEMA,
    backup_view,
    parse_ts,
    restore_view,
)
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_backups, environment_restores
from modules.sync.events import append_event
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import GRANT_LIFETIME_US, ONLINE_TIME_DOMAIN, StepPermit
from packages.contracts.deployments.records import EnvironmentBinding, TargetRegistration
from packages.contracts.maintenance.backups import (
    BackupPermit,
    BackupPermitRequest,
    BackupPlan,
    RemoteBackupJob,
    RemoteBackupResult,
    RemoteRestoreJob,
    RemoteRestoreResult,
    RestorePermit,
    RestorePermitRequest,
    RestorePlan,
)


def _installation_scope(
    connection,
    installation_id: str,
    *,
    project_id: str | None = None,
    target_id: str | None = None,
) -> tuple[dict[str, EnvironmentBinding], dict[tuple[str, str], TargetRegistration]]:
    eb = environment_bindings.c
    query = select(eb.binding_id, eb.value_json).where(
        binding_installation_id() == installation_id,
    )
    if project_id is not None:
        query = query.where(eb.project_id == project_id)
    if target_id is not None:
        query = query.where(binding_target_id() == target_id)
    bindings: dict[str, EnvironmentBinding] = {}
    for row in connection.execute(query).all():
        bindings[row.binding_id] = EnvironmentBinding.model_validate(row.value_json)
    if not bindings:
        return {}, {}

    dt = delivery_targets.c
    target_query = select(dt.project_id, dt.target_id, dt.registration_json).where(
        dt.installation_id == installation_id,
    )
    if project_id is not None:
        target_query = target_query.where(dt.project_id == project_id)
    if target_id is not None:
        target_query = target_query.where(dt.target_id == target_id)
    targets: dict[tuple[str, str], TargetRegistration] = {}
    for row in connection.execute(target_query).all():
        targets[(row.project_id, row.target_id)] = TargetRegistration.model_validate(row.registration_json)
    return bindings, targets


def _effective_deadline(plan_start_before: datetime, payload: Mapping) -> datetime:
    expires = parse_ts(payload.get("expires_at")) if isinstance(payload, Mapping) else None
    return min(plan_start_before, expires) if expires is not None else plan_start_before


def poll_backup_or_restore(
    connection,
    installation_id: str,
    *,
    project_id: str | None = None,
    target_id: str | None = None,
    executor_instance: str | None = None,
    generation: int | None = None,
    now: datetime | None = None,
) -> tuple[RemoteBackupJob | None, RemoteRestoreJob | None]:
    """查询目标安装上待核对或已批准未过期的备份/恢复作业，携带完整计划、摘要与已签发许可编号。"""
    if target_reconciliation_pending(connection, installation_id):
        return None, None
    bindings, targets = _installation_scope(
        connection, installation_id, project_id=project_id, target_id=target_id,
    )
    if not bindings:
        return None, None

    ids = tuple(bindings.keys())
    now_ts = now if now is not None else connection.scalar(select(func.clock_timestamp()))

    restore_job: RemoteRestoreJob | None = None
    r = environment_restores.c
    restore_priority = case((r.status.in_(("issued", "running", "unknown")), 0), else_=1)
    restore_rows = connection.execute(
        select(environment_restores)
        .where(r.binding_id.in_(ids), r.status.in_(("issued", "running", "unknown", "approved")))
        .order_by(restore_priority.asc(), r.created_at.asc())
        .limit(16)
    ).mappings().all()
    for row in restore_rows:
        plan_data = row["plan_json"] or {}
        raw_plan = plan_data.get("plan")
        if not isinstance(raw_plan, Mapping) or not row["plan_digest"]:
            continue
        plan = RestorePlan.model_validate(raw_plan)
        if plan.digest() != row["plan_digest"]:
            continue
        binding = bindings.get(row["binding_id"])
        if binding is None:
            continue
        target_reg = targets.get((binding.project_id, binding.target_id))
        expected_exec = executor_instance or (target_reg.executor_instance if target_reg else None)
        expected_gen = generation if generation is not None else (target_reg.generation if target_reg else None)
        if (expected_exec is not None and plan.executor_instance != expected_exec) or (
            expected_gen is not None and plan.generation != expected_gen
        ):
            continue
        if row["status"] == "approved":
            deadline = _effective_deadline(plan.start_before, plan_data)
            if now_ts >= deadline:
                continue
        restore_job = RemoteRestoreJob(
            restore_id=row["restore_id"],
            backup_id=row["backup_id"],
            operation_id=row["operation_id"],
            binding=binding,
            plan=plan,
            plan_digest=row["plan_digest"],
            grant_id=row["grant_id"],
        )
        break

    backup_job: RemoteBackupJob | None = None
    b = environment_backups.c
    backup_priority = case((b.status.in_(("issued", "running", "unknown")), 0), else_=1)
    backup_rows = connection.execute(
        select(environment_backups)
        .where(b.binding_id.in_(ids), b.status.in_(("issued", "running", "unknown", "approved")))
        .order_by(backup_priority.asc(), b.created_at.asc())
        .limit(16)
    ).mappings().all()
    for row in backup_rows:
        manifest = row["manifest_json"] or {}
        raw_plan = manifest.get("plan")
        if not isinstance(raw_plan, Mapping) or not row["plan_digest"]:
            continue
        plan = BackupPlan.model_validate(raw_plan)
        if plan.digest() != row["plan_digest"]:
            continue
        binding = bindings.get(row["binding_id"])
        if binding is None:
            continue
        target_reg = targets.get((binding.project_id, binding.target_id))
        expected_exec = executor_instance or (target_reg.executor_instance if target_reg else None)
        expected_gen = generation if generation is not None else (target_reg.generation if target_reg else None)
        if (expected_exec is not None and plan.executor_instance != expected_exec) or (
            expected_gen is not None and plan.generation != expected_gen
        ):
            continue
        if row["status"] == "approved":
            deadline = _effective_deadline(plan.start_before, manifest)
            if now_ts >= deadline:
                continue
        backup_job = RemoteBackupJob(
            backup_id=row["backup_id"],
            operation_id=row["operation_id"],
            binding=binding,
            plan=plan,
            plan_digest=row["plan_digest"],
            grant_id=row["grant_id"],
            include_database=bool(manifest.get("include_database", True)),
            include_volumes=bool(manifest.get("include_volumes", True)),
            database_revision=row["database_revision"],
        )
        break

    return backup_job, restore_job


def _verify_credential_binding(credential, binding: EnvironmentBinding) -> None:
    if (
        binding.project_id != credential["project_id"]
        or binding.target_id != credential["target_id"]
        or binding.installation_id != credential["installation_id"]
    ):
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)


def _lock_backup_for_credential(db, credential, backup_id: str, operation_id: str):
    b = environment_backups.c
    meta = db.execute(select(b.project_id, b.binding_id).where(
        b.backup_id == backup_id,
        b.operation_id == operation_id,
    )).mappings().one_or_none()
    if meta is None:
        raise TaskBoundaryError("remote_backup_not_found", status_code=404)
    if meta["project_id"] != credential["project_id"]:
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    binding_row, binding = lock_binding(db, meta["project_id"], meta["binding_id"])
    _verify_credential_binding(credential, binding)
    backup = db.execute(select(environment_backups).where(
        b.backup_id == backup_id,
        b.operation_id == operation_id,
    ).with_for_update()).mappings().one()
    return binding_row, binding, backup


def _lock_restore_for_credential(db, credential, restore_id: str, backup_id: str, operation_id: str):
    r = environment_restores.c
    meta = db.execute(select(r.project_id, r.binding_id).where(
        r.restore_id == restore_id,
        r.backup_id == backup_id,
        r.operation_id == operation_id,
    )).mappings().one_or_none()
    if meta is None:
        raise TaskBoundaryError("remote_restore_not_found", status_code=404)
    if meta["project_id"] != credential["project_id"]:
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)
    binding_row, binding = lock_binding(db, meta["project_id"], meta["binding_id"])
    _verify_credential_binding(credential, binding)
    restore = db.execute(select(environment_restores).where(
        r.restore_id == restore_id,
        r.backup_id == backup_id,
        r.operation_id == operation_id,
    ).with_for_update()).mappings().one()
    return binding_row, binding, restore


def _transition_backup_closed(db, backup, manifest: dict, *, status: str, reason_code: str | None, now: datetime) -> None:
    next_rev = int(manifest.get("revision", 1)) + 1
    manifest["revision"] = next_rev
    manifest["reason_code"] = reason_code
    db.execute(update(environment_backups).where(
        environment_backups.c.backup_id == backup["backup_id"],
    ).values(status=status, manifest_json=manifest))
    saved = db.execute(select(environment_backups).where(
        environment_backups.c.backup_id == backup["backup_id"],
    )).mappings().one()
    append_event(
        db,
        command_id=manifest.get("approval_command_id") or backup["command_id"],
        project_id=backup["project_id"],
        aggregate_kind="environment_backup",
        aggregate_id=backup["backup_id"],
        aggregate_version=next_rev,
        event_type="environment_backup." + status,
        schema_version=BACKUP_EVENT_SCHEMA,
        payload=backup_view(saved, now=now),
    )


def _transition_restore_closed(db, restore, plan_data: dict, *, status: str, reason_code: str | None, now: datetime) -> None:
    next_rev = int(plan_data.get("revision", 1)) + 1
    plan_data["revision"] = next_rev
    plan_data["reason_code"] = reason_code
    db.execute(update(environment_restores).where(
        environment_restores.c.restore_id == restore["restore_id"],
    ).values(status=status, plan_json=plan_data))
    saved = db.execute(select(environment_restores).where(
        environment_restores.c.restore_id == restore["restore_id"],
    )).mappings().one()
    append_event(
        db,
        command_id=restore["approval_command_id"] or restore["command_id"],
        project_id=restore["project_id"],
        aggregate_kind="environment_restore",
        aggregate_id=restore["restore_id"],
        aggregate_version=next_rev,
        event_type="environment_restore." + status,
        schema_version=RESTORE_EVENT_SCHEMA,
        payload=restore_view(saved, now=now),
    )


def issue_backup_permit(uow, credential, request: BackupPermitRequest, clock, *, post_commit_wakes=None) -> BackupPermit:
    """在线核对备份计划、权限、预授权、现场状态与时钟后签发执行许可。"""
    db = uow.connection
    verify_mapping(db, credential, request, clock)
    lock_target_execution(db, credential["installation_id"])
    if target_reconciliation_pending(db, credential["installation_id"]):
        raise TaskBoundaryError("remote_execution_gate_closed")

    row, binding, backup = _lock_backup_for_credential(db, credential, request.backup_id, request.operation_id)
    if not backup["plan_digest"] or backup["plan_digest"] != request.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    manifest = dict(backup["manifest_json"] or {})
    raw_plan = manifest.get("plan")
    if not isinstance(raw_plan, Mapping):
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    plan = BackupPlan.model_validate(raw_plan)
    if plan.digest() != request.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")

    permit_binding = request.binding(plan)
    grant_id = "grant-" + permit_binding.input_digest[7:]
    if backup["status"] == "issued" and backup["grant_id"] == grant_id:
        stored = db.scalar(select(remote_grants.c.value_json).where(
            remote_grants.c.id == grant_id,
            remote_grants.c.operation_id == backup["operation_id"],
            remote_grants.c.credential_id == credential["credential_id"],
            remote_grants.c.step_id == "backup_environment",
        ))
        if stored is not None:
            return BackupPermit.model_validate(stored["permit"])

    if (
        backup["status"] != "approved"
        or request.mapping.executor_instance != plan.executor_instance
        or request.actual_state_digest != plan.expected_state_digest
    ):
        raise TaskBoundaryError("remote_execution_gate_closed")

    try:
        target, observation, now = fresh_target(db, binding)
        if (
            target.executor_instance != plan.executor_instance
            or target.generation != plan.generation
            or row["environment_revision"] != plan.environment_revision
            or observation.state.environment_revision != plan.environment_revision
            or observation.state.unregistered_resources
            or delivery_digest(observation.state) != plan.expected_state_digest
        ):
            raise TaskBoundaryError("remote_intermediate_state_drift")
        if environment_operation_conflict(
            db,
            binding.binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
            exclude_operation_id=backup["operation_id"],
        ) is not None:
            raise TaskBoundaryError("remote_environment_execution_conflict")
        runtime = resolve_environment_runtime(db, binding.project_id, row, now)
        require_live_source_ready(runtime)
        if now >= plan.start_before:
            raise TaskBoundaryError("backup_plan_expired")

        if backup["preauthorization_revision"] is not None:
            grant_rec = current_authorization(db, binding.project_id, binding.binding_id)
            if (
                grant_rec.revision != backup["preauthorization_revision"]
                or grant_rec.scope is None
                or grant_rec.command_id is None
                or grant_rec.updated_by != manifest.get("approved_by")
                or now >= grant_rec.scope.expires_at
                or "backup" not in grant_rec.scope.actions
            ):
                raise TaskBoundaryError("deployment_policy_changed")
            actor = actor_for_command(uow, grant_rec.command_id)
            resource = AuthoritativeResource(binding.project_id, "project", binding.project_id)
            authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "deployment.approve")
            auth = authorize_current(uow, actor, resource, "maintenance.approve").envelope
            expiry = grant_rec.scope.expires_at
        else:
            approval_cmd_id = manifest.get("approval_command_id")
            approved_by = manifest.get("approved_by")
            if not approval_cmd_id or not approved_by:
                raise TaskBoundaryError("deployment_approval_credential_not_current")
            actor = actor_for_command(uow, approval_cmd_id)
            auth = delivery_context(uow, actor, binding.project_id, "maintenance.approve").authorization.envelope
            sessions = device_sessions.c
            expiry = db.scalar(select(sessions.expires_at).where(
                sessions.session_id == actor.audit_session_id,
                sessions.user_id == approved_by,
                sessions.revoked_at.is_(None),
                sessions.issued_at <= now,
            ))
            if not expiry or now >= expiry:
                raise TaskBoundaryError("deployment_approval_credential_not_current")

        if auth.policy_revision != plan.policy_revision or auth.permission_revision != plan.authorization_revision:
            raise TaskBoundaryError("deployment_policy_changed")
    except (IdentityError, TaskBoundaryError) as error:
        now_inv = db.scalar(select(func.clock_timestamp()))
        code = error.code if isinstance(error, (TaskBoundaryError, IdentityError)) else None
        next_status = "expired" if now_inv >= plan.start_before else "invalidated"
        _transition_backup_closed(db, backup, manifest, status=next_status, reason_code=code, now=now_inv)
        if post_commit_wakes is not None:
            from modules.delivery.waking import EnvironmentWakeRequest

            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=binding.project_id,
                    binding_id=binding.binding_id,
                    trigger_kind="backup_finished",
                    trigger_id=f"{backup['operation_id']}-{next_status}",
                )
            )
        return BackupPermit(grant=None, grant_id=None, plan_digest=request.plan_digest, start_before=plan.start_before)

    deadline = min(_effective_deadline(plan.start_before, manifest), expiry, credential["expires_at"])
    remaining = int((deadline - now).total_seconds() * 1_000_000)
    if remaining <= 0:
        raise TaskBoundaryError("remote_execution_gate_closed")

    current = verify_mapping(db, credential, request, clock)
    grant = StepPermit(
        grant_id=grant_id,
        binding=permit_binding,
        time_domain=ONLINE_TIME_DOMAIN,
        time_epoch=clock.epoch,
        mapping_epoch=request.mapping.mapping_epoch,
        clock_continuity_id=request.mapping.clock_continuity_id,
        channel_binding_id=request.mapping.channel_binding_id,
        issued_at=current,
        expires_at=current + min(GRANT_LIFETIME_US, remaining),
    )
    permit = BackupPermit(
        grant=grant,
        grant_id=grant.grant_id,
        plan_digest=request.plan_digest,
        start_before=plan.start_before,
    )
    save_projection(
        db,
        remote_grants,
        credential,
        grant.grant_id,
        {"request": request.model_dump(mode="json"), "permit": permit.model_dump(mode="json")},
        backup["operation_id"],
        permit_binding.step_id,
    )
    next_rev = int(manifest.get("revision", 1)) + 1
    manifest["revision"] = next_rev
    db.execute(update(environment_backups).where(
        environment_backups.c.backup_id == backup["backup_id"],
    ).values(status="issued", grant_id=grant.grant_id, manifest_json=manifest))
    saved = db.execute(select(environment_backups).where(
        environment_backups.c.backup_id == backup["backup_id"],
    )).mappings().one()
    append_event(
        db,
        command_id=manifest.get("approval_command_id") or backup["command_id"],
        project_id=backup["project_id"],
        aggregate_kind="environment_backup",
        aggregate_id=backup["backup_id"],
        aggregate_version=next_rev,
        event_type="environment_backup.issued",
        schema_version=BACKUP_EVENT_SCHEMA,
        payload=backup_view(saved, now=now),
    )
    return permit


def issue_restore_permit(uow, credential, request: RestorePermitRequest, clock, *, post_commit_wakes=None) -> RestorePermit:
    """在线核对人工批准人权限与会话、备份摘要、现场状态与时钟后签发恢复许可。"""
    db = uow.connection
    verify_mapping(db, credential, request, clock)
    lock_target_execution(db, credential["installation_id"])
    if target_reconciliation_pending(db, credential["installation_id"]):
        raise TaskBoundaryError("remote_execution_gate_closed")

    row, binding, restore = _lock_restore_for_credential(
        db, credential, request.restore_id, request.backup_id, request.operation_id,
    )
    if not restore["plan_digest"] or restore["plan_digest"] != request.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    plan_data = dict(restore["plan_json"] or {})
    raw_plan = plan_data.get("plan")
    if not isinstance(raw_plan, Mapping):
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    plan = RestorePlan.model_validate(raw_plan)
    if plan.digest() != request.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    if request.verified_backup_sha256 != plan.expected_sha256:
        raise TaskBoundaryError("restore_digest_mismatch", status_code=409)

    permit_binding = request.binding(plan)
    grant_id = "grant-" + permit_binding.input_digest[7:]
    if restore["status"] == "issued" and restore["grant_id"] == grant_id:
        stored = db.scalar(select(remote_grants.c.value_json).where(
            remote_grants.c.id == grant_id,
            remote_grants.c.operation_id == restore["operation_id"],
            remote_grants.c.credential_id == credential["credential_id"],
            remote_grants.c.step_id == "restore_environment",
        ))
        if stored is not None:
            return RestorePermit.model_validate(stored["permit"])

    if (
        restore["status"] != "approved"
        or request.mapping.executor_instance != plan.executor_instance
        or request.actual_state_digest != plan.expected_state_digest
    ):
        raise TaskBoundaryError("remote_execution_gate_closed")

    try:
        target, observation, now = fresh_target(db, binding)
        if (
            target.executor_instance != plan.executor_instance
            or target.generation != plan.generation
            or row["environment_revision"] != plan.environment_revision
            or observation.state.environment_revision != plan.environment_revision
            or observation.state.unregistered_resources
            or delivery_digest(observation.state) != plan.expected_state_digest
        ):
            raise TaskBoundaryError("remote_intermediate_state_drift")
        if environment_operation_conflict(
            db,
            binding.binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
            exclude_operation_id=restore["operation_id"],
        ) is not None:
            raise TaskBoundaryError("remote_environment_execution_conflict")
        runtime = resolve_environment_runtime(db, binding.project_id, row, now)
        require_live_source_ready(runtime)
        if now >= plan.start_before:
            raise TaskBoundaryError("restore_plan_expired")

        backup = db.execute(select(environment_backups).where(
            environment_backups.c.backup_id == restore["backup_id"],
            environment_backups.c.project_id == binding.project_id,
            environment_backups.c.binding_id == binding.binding_id,
        )).mappings().one_or_none()
        if backup is None or backup["status"] != "succeeded" or backup["sha256_digest"] != plan.expected_sha256:
            raise TaskBoundaryError("restore_digest_mismatch")

        approval_cmd_id = restore["approval_command_id"]
        approved_by = plan_data.get("approved_by")
        if not approval_cmd_id or not approved_by:
            raise TaskBoundaryError("deployment_approval_credential_not_current")
        actor = actor_for_command(uow, approval_cmd_id)
        if actor.principal.kind != "human":
            raise TaskBoundaryError("restore_approval_requires_human", status_code=403)
        auth = delivery_context(uow, actor, binding.project_id, "maintenance.approve").authorization.envelope
        sessions = device_sessions.c
        expiry = db.scalar(select(sessions.expires_at).where(
            sessions.session_id == actor.audit_session_id,
            sessions.user_id == approved_by,
            sessions.revoked_at.is_(None),
            sessions.issued_at <= now,
        ))
        if not expiry or now >= expiry:
            raise TaskBoundaryError("deployment_approval_credential_not_current")
        if auth.policy_revision != plan.policy_revision or auth.permission_revision != plan.authorization_revision:
            raise TaskBoundaryError("deployment_policy_changed")
    except (IdentityError, TaskBoundaryError) as error:
        now_inv = db.scalar(select(func.clock_timestamp()))
        code = error.code if isinstance(error, (TaskBoundaryError, IdentityError)) else None
        next_status = "expired" if now_inv >= plan.start_before else "invalidated"
        _transition_restore_closed(db, restore, plan_data, status=next_status, reason_code=code, now=now_inv)
        if post_commit_wakes is not None:
            from modules.delivery.waking import EnvironmentWakeRequest

            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=binding.project_id,
                    binding_id=binding.binding_id,
                    trigger_kind="restore_finished",
                    trigger_id=f"{restore['operation_id']}-{next_status}",
                )
            )
        return RestorePermit(grant=None, grant_id=None, plan_digest=request.plan_digest, start_before=plan.start_before)

    deadline = min(_effective_deadline(plan.start_before, plan_data), expiry, credential["expires_at"])
    remaining = int((deadline - now).total_seconds() * 1_000_000)
    if remaining <= 0:
        raise TaskBoundaryError("remote_execution_gate_closed")

    current = verify_mapping(db, credential, request, clock)
    grant = StepPermit(
        grant_id=grant_id,
        binding=permit_binding,
        time_domain=ONLINE_TIME_DOMAIN,
        time_epoch=clock.epoch,
        mapping_epoch=request.mapping.mapping_epoch,
        clock_continuity_id=request.mapping.clock_continuity_id,
        channel_binding_id=request.mapping.channel_binding_id,
        issued_at=current,
        expires_at=current + min(GRANT_LIFETIME_US, remaining),
    )
    permit = RestorePermit(
        grant=grant,
        grant_id=grant.grant_id,
        plan_digest=request.plan_digest,
        start_before=plan.start_before,
    )
    save_projection(
        db,
        remote_grants,
        credential,
        grant.grant_id,
        {"request": request.model_dump(mode="json"), "permit": permit.model_dump(mode="json")},
        restore["operation_id"],
        permit_binding.step_id,
    )
    next_rev = int(plan_data.get("revision", 1)) + 1
    plan_data["revision"] = next_rev
    db.execute(update(environment_restores).where(
        environment_restores.c.restore_id == restore["restore_id"],
    ).values(status="issued", grant_id=grant.grant_id, plan_json=plan_data))
    saved = db.execute(select(environment_restores).where(
        environment_restores.c.restore_id == restore["restore_id"],
    )).mappings().one()
    append_event(
        db,
        command_id=restore["approval_command_id"] or restore["command_id"],
        project_id=restore["project_id"],
        aggregate_kind="environment_restore",
        aggregate_id=restore["restore_id"],
        aggregate_version=next_rev,
        event_type="environment_restore.issued",
        schema_version=RESTORE_EVENT_SCHEMA,
        payload=restore_view(saved, now=now),
    )
    return permit


def report_backup_result(uow, credential, result: RemoteBackupResult, *, post_commit_wakes=None) -> dict[str, str]:
    """核对备份执行结果、许可绑定及加密制品摘要，并更新账本与事件。"""
    db = uow.connection if hasattr(uow, "connection") else uow
    _, binding, row = _lock_backup_for_credential(db, credential, result.backup_id, result.operation_id)
    target = read_target(db, binding.project_id, binding.target_id, binding.installation_id)
    manifest = dict(row["manifest_json"] or {})
    raw_plan = manifest.get("plan")
    plan = BackupPlan.model_validate(raw_plan) if isinstance(raw_plan, Mapping) else None

    if row["plan_digest"] and result.plan_digest != row["plan_digest"]:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    if (
        result.executor_instance != target.executor_instance
        or result.generation != target.generation
        or (plan is not None and (
            result.executor_instance != plan.executor_instance
            or result.generation != plan.generation
        ))
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    if row["grant_id"]:
        if result.grant_id != row["grant_id"]:
            raise TaskBoundaryError("remote_result_binding_invalid")
        grant_exists = db.scalar(select(remote_grants.c.id).where(
            remote_grants.c.id == result.grant_id,
            remote_grants.c.operation_id == result.operation_id,
            remote_grants.c.credential_id == credential["credential_id"],
            remote_grants.c.step_id == "backup_environment",
        ))
        if not grant_exists:
            raise TaskBoundaryError("remote_result_unbound")
    elif result.status != "not_started" or result.grant_id is not None:
        raise TaskBoundaryError("remote_result_unbound")

    digest = delivery_digest(result)
    response = {"digest": digest, "status": result.status}
    if manifest.get("last_result_digest") == digest and row["status"] == result.status:
        return response
    if row["status"] not in {"approved", "issued", "running", "unknown"}:
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    if row["status"] == "unknown" and result.status == "not_started":
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    if result.status == "succeeded" and (
        result.sha256_digest is None or result.size_bytes is None or not result.encrypted
    ):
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
    completed_at = result.observed_at if result.status in {"succeeded", "failed", "not_started"} else None
    db.execute(update(environment_backups).where(
        environment_backups.c.backup_id == result.backup_id,
    ).values(
        status=result.status,
        size_bytes=result.size_bytes if result.size_bytes is not None else row["size_bytes"],
        sha256_digest=result.sha256_digest if result.sha256_digest is not None else row["sha256_digest"],
        manifest_json=manifest,
        completed_at=completed_at,
    ))
    saved = db.execute(select(environment_backups).where(
        environment_backups.c.backup_id == result.backup_id,
    )).mappings().one()
    append_event(
        db,
        command_id=manifest.get("approval_command_id") or row["command_id"],
        project_id=row["project_id"],
        aggregate_kind="environment_backup",
        aggregate_id=result.backup_id,
        aggregate_version=next_rev,
        event_type="environment_backup." + result.status,
        schema_version=BACKUP_EVENT_SCHEMA,
        payload=backup_view(saved),
    )
    if result.status in {"succeeded", "failed", "not_started"} and post_commit_wakes is not None:
        from modules.delivery.waking import EnvironmentWakeRequest

        post_commit_wakes.append(
            EnvironmentWakeRequest(
                project_id=row["project_id"],
                binding_id=binding.binding_id,
                trigger_kind="backup_finished",
                trigger_id=f"{result.operation_id}-{result.status}",
            )
        )
    return response


def report_restore_result(uow, credential, result: RemoteRestoreResult, *, post_commit_wakes=None) -> dict[str, str]:
    """核对恢复结果、许可与后置状态；发生部分覆盖时保留告警状态并继续阻断互斥操作。"""
    db = uow.connection if hasattr(uow, "connection") else uow
    _, binding, row = _lock_restore_for_credential(
        db, credential, result.restore_id, result.backup_id, result.operation_id,
    )
    target = read_target(db, binding.project_id, binding.target_id, binding.installation_id)
    plan_data = dict(row["plan_json"] or {})
    raw_plan = plan_data.get("plan")
    plan = RestorePlan.model_validate(raw_plan) if isinstance(raw_plan, Mapping) else None

    if row["plan_digest"] and result.plan_digest != row["plan_digest"]:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    if (
        result.executor_instance != target.executor_instance
        or result.generation != target.generation
        or (plan is not None and (
            result.executor_instance != plan.executor_instance
            or result.generation != plan.generation
        ))
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    if row["grant_id"]:
        if result.grant_id != row["grant_id"]:
            raise TaskBoundaryError("remote_result_binding_invalid")
        grant_exists = db.scalar(select(remote_grants.c.id).where(
            remote_grants.c.id == result.grant_id,
            remote_grants.c.operation_id == result.operation_id,
            remote_grants.c.credential_id == credential["credential_id"],
            remote_grants.c.step_id == "restore_environment",
        ))
        if not grant_exists:
            raise TaskBoundaryError("remote_result_unbound")
    elif result.status != "not_started" or result.grant_id is not None:
        raise TaskBoundaryError("remote_result_unbound")

    effective_status = "unknown" if result.partial_overwrite and result.status != "succeeded" else result.status
    digest = delivery_digest(result)
    response = {"digest": digest, "status": effective_status}
    result_dump = result.model_dump(mode="json")
    if row["result_json"] == result_dump and row["status"] == effective_status:
        return response
    if row["status"] not in {"approved", "issued", "running", "unknown"}:
        raise TaskBoundaryError("remote_terminal_fact_conflict")
    if row["status"] == "unknown" and result.status == "not_started":
        raise TaskBoundaryError("remote_terminal_fact_conflict")

    expected_sha = plan.expected_sha256 if plan is not None else plan_data.get("expected_sha256")
    if result.status == "succeeded":
        if result.partial_overwrite or result.verified_sha256 != expected_sha:
            raise TaskBoundaryError("remote_result_binding_invalid")
        if result.post_state is not None:
            if result.post_state.unregistered_resources:
                raise TaskBoundaryError("remote_result_unreconciled_resources")
            if plan is not None:
                for svc_name in plan.downtime_services:
                    observed_svc = result.post_state.services.get(svc_name)
                    if observed_svc is not None and observed_svc.state != "running":
                        raise TaskBoundaryError("remote_result_binding_invalid")
        if plan is not None and plan.overwrite_database_service and plan.expected_database_revision:
            observed_db_rev = result.post_database_revision or (
                result.post_state.database_revision if result.post_state is not None else None
            )
            if observed_db_rev is not None and observed_db_rev != plan.expected_database_revision:
                raise TaskBoundaryError("remote_result_binding_invalid")

    next_rev = int(plan_data.get("revision", 1)) + 1
    plan_data["revision"] = next_rev
    if result.partial_overwrite:
        plan_data["reason_code"] = result.reason_code or "restore_partial_overwrite_unknown"
        plan_data["partial_overwrite"] = True
        plan_data["touched_volumes"] = list(result.touched_volumes)
        plan_data["database_touched"] = bool(result.database_touched)
    else:
        plan_data["reason_code"] = result.reason_code

    finished_at = result.observed_at if effective_status in {"succeeded", "failed", "not_started"} else None
    db.execute(update(environment_restores).where(
        environment_restores.c.restore_id == result.restore_id,
    ).values(
        status=effective_status,
        plan_json=plan_data,
        result_json=result_dump,
        finished_at=finished_at,
    ))
    saved = db.execute(select(environment_restores).where(
        environment_restores.c.restore_id == result.restore_id,
    )).mappings().one()
    append_event(
        db,
        command_id=row["approval_command_id"] or row["command_id"],
        project_id=row["project_id"],
        aggregate_kind="environment_restore",
        aggregate_id=result.restore_id,
        aggregate_version=next_rev,
        event_type="environment_restore." + effective_status,
        schema_version=RESTORE_EVENT_SCHEMA,
        payload=restore_view(saved),
    )
    if effective_status in {"succeeded", "failed", "not_started"} and post_commit_wakes is not None:
        from modules.delivery.waking import EnvironmentWakeRequest

        post_commit_wakes.append(
            EnvironmentWakeRequest(
                project_id=row["project_id"],
                binding_id=binding.binding_id,
                trigger_kind="restore_finished",
                trigger_id=f"{result.operation_id}-{effective_status}",
            )
        )
    return response
