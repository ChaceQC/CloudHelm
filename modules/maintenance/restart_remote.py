"""服务重启远端在线许可签发与执行结果核对。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, case, func, or_, select

from database.json_access import json_text
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_store import (
    binding_installation_id,
    binding_target_id,
    lock_binding,
)
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.preauthorization import current_authorization
from modules.delivery.remote_permits import verify_mapping
from modules.delivery.remote_store import save_projection
from modules.delivery.remote_tables import remote_grants
from modules.delivery.target_facts import lock_target_execution, target_reconciliation_pending
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.tables import device_sessions
from modules.maintenance.restarts import (
    build_restart_plan,
    collect_database_services,
    save_restart,
)
from modules.maintenance.tables import environment_restarts
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import GRANT_LIFETIME_US, ONLINE_TIME_DOMAIN, StepPermit
from packages.contracts.maintenance.restart import (
    RestartJob,
    RestartOperation,
    RestartPermit,
    RestartPermitRequest,
    RestartResult,
)


def _scope(credential):
    rows, bindings = environment_restarts.c, environment_bindings.c
    return (
        select(rows.value_json, rows.binding_id)
        .join(environment_bindings, rows.binding_id == bindings.binding_id)
        .where(
            rows.project_id == credential["project_id"],
            bindings.project_id == credential["project_id"],
            binding_target_id() == credential["target_id"],
            binding_installation_id() == credential["installation_id"],
        )
    )


def pending_restarts(
    db,
    credential,
    *,
    now: datetime | None = None,
    executor_instance: str | None = None,
    generation: int | None = None,
) -> list[RestartJob]:
    """查询目标安装当前待核对或已批准未过期的服务重启作业，已签发和待核对的排在前面。"""
    rows = environment_restarts.c
    now_expr = now if now is not None else func.now()
    priority = case((rows.status.in_(("issued", "unknown")), 0), else_=1)
    query = (
        _scope(credential)
        .where(
            or_(
                rows.status.in_(("issued", "unknown")),
                (rows.status == "approved")
                & (json_text(rows.value_json, "plan", "expires_at").cast(DateTime(timezone=True)) > now_expr),
            )
        )
        .order_by(priority.asc(), rows.created_at.asc())
        .limit(32)
    )
    jobs: list[RestartJob] = []
    for row in db.execute(query).mappings().all():
        value = row["value_json"]
        plan_data = value.get("plan") or {}
        if executor_instance is not None and plan_data.get("executor_instance") != executor_instance:
            continue
        if generation is not None and plan_data.get("generation") != generation:
            continue
        jobs.append(RestartJob.model_validate({key: value[key] for key in RestartJob.model_fields}))
    return jobs


def _lock_original(db, credential, message) -> RestartOperation:
    row = db.execute(
        _scope(credential).where(environment_restarts.c.operation_id == message.operation_id)
    ).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    lock_binding(db, credential["project_id"], row["binding_id"])
    locked = db.execute(
        _scope(credential)
        .where(environment_restarts.c.operation_id == message.operation_id)
        .with_for_update(of=environment_restarts)
    ).mappings().one_or_none()
    if locked is None or locked["value_json"]["plan_digest"] != message.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    return RestartOperation.model_validate(locked["value_json"])


def issue_restart(uow, credential, request: RestartPermitRequest, clock, *, client=None, post_commit_wakes=None) -> RestartPermit:
    """在线复核权限、预授权、环境冲突、现场漂移与时钟后签发单次重启许可。"""
    db = uow.connection
    verify_mapping(db, credential, request, clock)
    lock_target_execution(db, credential["installation_id"])
    if target_reconciliation_pending(db, credential["installation_id"]):
        raise TaskBoundaryError("remote_execution_gate_closed")

    record = _lock_original(db, credential, request)
    plan = record.plan
    binding = request.binding(plan)
    grant_id = "grant-" + binding.input_digest[7:]

    if record.status == "issued" and record.grant_id == grant_id:
        stored = db.scalar(select(remote_grants.c.value_json).where(
            remote_grants.c.id == grant_id,
            remote_grants.c.operation_id == record.operation_id,
            remote_grants.c.credential_id == credential["credential_id"],
            remote_grants.c.step_id == "restart_service",
        ))
        if stored is not None:
            return RestartPermit.model_validate(stored["permit"])

    if (
        record.status != "approved"
        or request.mapping.executor_instance != plan.executor_instance
        or request.actual_state_digest != plan.state_digest
    ):
        raise TaskBoundaryError("remote_execution_gate_closed")

    try:
        if record.preauthorization_revision is not None:
            now_check = db.scalar(select(func.clock_timestamp()))
            grant_rec = current_authorization(db, credential["project_id"], plan.binding.binding_id)
            if (
                grant_rec.revision != record.preauthorization_revision
                or grant_rec.scope is None
                or grant_rec.command_id is None
                or grant_rec.updated_by != record.approved_by
                or now_check >= grant_rec.scope.expires_at
                or "restart" not in grant_rec.scope.actions
            ):
                raise TaskBoundaryError("deployment_policy_changed")
            actor = actor_for_command(uow, grant_rec.command_id)
            resource = AuthoritativeResource(credential["project_id"], "project", credential["project_id"])
            authorize_current(uow, actor, resource, "project.manage")
            authorize_current(uow, actor, resource, "deployment.approve")
            auth = authorize_current(uow, actor, resource, "maintenance.approve").envelope
            _, now, runtime, confirmed_plan = build_restart_plan(
                db,
                credential["project_id"],
                plan.binding.binding_id,
                auth,
                previous=plan,
                exclude_operation_id=record.operation_id,
            )
            db_services = collect_database_services(db, credential["project_id"], runtime, confirmed_plan)
            if any(role in db_services for role in plan.services):
                raise TaskBoundaryError("deployment_policy_changed")
            expiry = grant_rec.scope.expires_at
        else:
            if not record.approval_command_id or not record.approved_by:
                raise TaskBoundaryError("deployment_approval_credential_not_current")
            actor = actor_for_command(uow, record.approval_command_id)
            auth = delivery_context(uow, actor, credential["project_id"], "maintenance.approve").authorization.envelope
            _, now, _, _ = build_restart_plan(
                db,
                credential["project_id"],
                plan.binding.binding_id,
                auth,
                previous=plan,
                exclude_operation_id=record.operation_id,
            )
            sessions = device_sessions.c
            expiry = db.scalar(select(sessions.expires_at).where(
                sessions.session_id == actor.audit_session_id,
                sessions.user_id == record.approved_by,
                sessions.revoked_at.is_(None),
                sessions.issued_at <= now,
            ))
            if not expiry or now >= expiry:
                raise TaskBoundaryError("deployment_approval_credential_not_current")
    except (IdentityError, TaskBoundaryError):
        now_inv = db.scalar(select(func.clock_timestamp()))
        next_status = "expired" if now_inv >= plan.expires_at else "invalidated"
        save_restart(
            db,
            record.model_copy(update=dict(status=next_status, revision=record.revision + 1)),
            now=now_inv,
            event_command_id=record.approval_command_id or record.command_id,
        )
        if record.incident_id is not None:
            from modules.operations.remediation import on_restart_result_in_uow

            on_restart_result_in_uow(
                db,
                client=client,
                project_id=record.plan.binding.project_id,
                binding_id=record.plan.binding.binding_id,
                incident_id=record.incident_id,
                operation_id=record.operation_id,
                result_status=next_status,
                command_id=record.approval_command_id or record.command_id,
                now=now_inv,
            )
            if post_commit_wakes is not None:
                from modules.delivery.waking import EnvironmentWakeRequest

                post_commit_wakes.append(
                    EnvironmentWakeRequest(
                        project_id=record.plan.binding.project_id,
                        binding_id=record.plan.binding.binding_id,
                        trigger_kind="restart_finished",
                        trigger_id=f"{record.operation_id}-{next_status}",
                        wake_deliveries=True,
                        wake_incidents=False,
                    )
                )
        elif post_commit_wakes is not None:
            from modules.delivery.waking import EnvironmentWakeRequest

            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=record.plan.binding.project_id,
                    binding_id=record.plan.binding.binding_id,
                    trigger_kind="restart_finished",
                    trigger_id=f"{record.operation_id}-{next_status}",
                )
            )
        return RestartPermit(grant=None)

    remaining = int((min(plan.expires_at, expiry, credential["expires_at"]) - now).total_seconds() * 1_000_000)
    if remaining <= 0:
        raise TaskBoundaryError("remote_execution_gate_closed")

    current = verify_mapping(db, credential, request, clock)
    grant = StepPermit(
        grant_id=grant_id,
        binding=binding,
        time_domain=ONLINE_TIME_DOMAIN,
        time_epoch=clock.epoch,
        mapping_epoch=request.mapping.mapping_epoch,
        clock_continuity_id=request.mapping.clock_continuity_id,
        channel_binding_id=request.mapping.channel_binding_id,
        issued_at=current,
        expires_at=current + min(GRANT_LIFETIME_US, remaining),
    )
    permit = RestartPermit(grant=grant)
    save_projection(
        db,
        remote_grants,
        credential,
        grant.grant_id,
        {"request": request.model_dump(mode="json"), "permit": permit.model_dump(mode="json")},
        record.operation_id,
        binding.step_id,
    )
    save_restart(
        db,
        record.model_copy(update=dict(status="issued", grant_id=grant.grant_id, revision=record.revision + 1)),
        now=now,
        event_command_id=record.approval_command_id or record.command_id,
    )
    return permit


def report_restart(uow, credential, result: RestartResult, *, client=None, post_commit_wakes=None) -> dict[str, str]:
    """核对重启执行回报并写入记录与事件；关联故障时触发恢复评估并在失败或未启动时唤醒自动处置。"""
    db = uow.connection if hasattr(uow, "connection") else uow
    record = _lock_original(db, credential, result)
    response = {"digest": delivery_digest(result), "status": result.status}
    if (
        result.grant_id != record.grant_id
        or result.executor_instance != record.plan.executor_instance
        or result.generation != record.plan.generation
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    if record.grant_id:
        grants = remote_grants.c
        value = db.scalar(select(grants.value_json).where(
            grants.id == result.grant_id,
            grants.operation_id == result.operation_id,
            grants.credential_id == credential["credential_id"],
            grants.step_id == "restart_service",
        ))
        if not value:
            raise TaskBoundaryError("remote_result_unbound")
        request_data = value["request"]
        if result.status == "succeeded" and (
            result.container_digest != request_data["container_digest"]
            or result.before_digest != request_data["before_digest"]
            or not result.after_digest
            or result.before_digest == result.after_digest
            or result.loaded_image_ids != record.plan.loaded_image_ids
        ):
            raise TaskBoundaryError("remote_result_binding_invalid")
    elif result.status != "not_started":
        raise TaskBoundaryError("remote_result_unbound")

    if record.result == result:
        return response
    if (
        record.status not in ("approved", "issued", "unknown")
        or (record.status == "unknown" and result.status != "succeeded")
    ):
        raise TaskBoundaryError("remote_terminal_fact_conflict")

    now = db.scalar(select(func.clock_timestamp()))
    finished = now if result.status in ("succeeded", "not_started") else None
    save_restart(
        db,
        record.model_copy(update=dict(status=result.status, result=result, revision=record.revision + 1)),
        now=now,
        finished_at=finished,
        event_command_id=record.approval_command_id or record.command_id,
    )
    if record.incident_id is not None:
        from modules.operations.incidents import evaluate
        from modules.operations.remediation import on_restart_result_in_uow

        evaluate(db, record.plan.binding.binding_id, client=client, now=now)
        on_restart_result_in_uow(
            db,
            client=client,
            project_id=record.plan.binding.project_id,
            binding_id=record.plan.binding.binding_id,
            incident_id=record.incident_id,
            operation_id=record.operation_id,
            result_status=result.status,
            command_id=record.approval_command_id or record.command_id,
            now=now,
        )
        if result.status in {"succeeded", "not_started"} and post_commit_wakes is not None:
            from modules.delivery.waking import EnvironmentWakeRequest

            post_commit_wakes.append(
                EnvironmentWakeRequest(
                    project_id=record.plan.binding.project_id,
                    binding_id=record.plan.binding.binding_id,
                    trigger_kind="restart_finished",
                    trigger_id=f"{record.operation_id}-{result.status}",
                    wake_deliveries=True,
                    wake_incidents=False,
                )
            )
    elif result.status in {"succeeded", "not_started"} and post_commit_wakes is not None:
        from modules.delivery.waking import EnvironmentWakeRequest

        post_commit_wakes.append(
            EnvironmentWakeRequest(
                project_id=record.plan.binding.project_id,
                binding_id=record.plan.binding.binding_id,
                trigger_kind="restart_finished",
                trigger_id=f"{record.operation_id}-{result.status}",
            )
        )
    return response
