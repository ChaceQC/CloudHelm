"""部署业务的远端轮询、步骤结果核对落地、上线监测接通与原操作状态查询。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select

from database.commands import commands
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.autopilot import enqueue_delivery_advance, make_bounded_dedupe_key
from modules.delivery.cancel_application import cancellation_status, request_stop
from modules.delivery.closeout_application import operation_closed, original_remote_operation
from modules.delivery.deployment_control import (
    approved_preflight,
    check_approval_current,
    confirm_deployment_in_uow,
)
from modules.delivery.deployment_store import lock_binding
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.remote_store import approval_context, package_plan, pending_operations, save_projection, step_results
from modules.delivery.remote_tables import remote_grants, remote_results
from modules.delivery.target_facts import lock_target_execution, read_target, target_reconciliation_pending
from modules.operations.monitoring_activation import activate_post_deployment_monitoring
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.releases.validation_recipe import delivery_digest
from modules.releases.validity import check_release_validity
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.nodes.remote_channel import (
    RemoteOperationStatus,
    RemoteOperationStatusRequest,
    RemotePollResult,
    RemoteStepResult,
)

_RELEASE_INVALID_CODES = frozenset({
    "release_invalid",
    "release_revoked",
    "release_validation_revoked",
    "release_validation_not_succeeded",
    "release_validation_missing",
    "source_acceptance_revoked",
    "source_acceptance_not_passed",
    "verification_not_applicable",
    "human_test_revoked",
    "human_test_not_passed",
    "release_verification_incomplete",
    "controlled_verification_required",
})
_EXPIRED_TERMINAL_CODES = frozenset({
    "deployment_approval_expired",
    "deployment_plan_expired",
    "deployment_plan_expired_or_changed",
})


def _is_release_invalid_code(code: str | None) -> bool:
    return bool(code and (code in _RELEASE_INVALID_CODES or code.startswith(("release_", "source_acceptance_"))))


def _check_deployment_authorization(uow, original, plan, approval, now: datetime) -> tuple[Any, str | None]:
    validity = check_release_validity(uow.connection, plan.value.project_id, plan.value.release_id)
    if not validity.valid:
        return None, (validity.reasons[0] if validity.reasons else "release_invalid")
    try:
        context = approval_context(uow, original)
        check_approval_current(context, plan, approval, now)
        return context, None
    except TaskBoundaryError as error:
        return None, error.code


def poll_deployment_work(
    uow,
    credential,
    target,
    *,
    now: datetime | None = None,
    turn: int | None = None,
) -> RemotePollResult | None:
    """为目标节点选出一条待执行的部署或停止核对任务；应急交还确认前返回 None。"""
    db = uow.connection
    if target_reconciliation_pending(db, target.installation_id):
        return None

    now_ts = now if now is not None else db.scalar(select(func.clock_timestamp()))
    blocked: str | None = None
    pending: list[tuple[str, Any, Any]] = []
    stopping: list[tuple[str, Any, Any]] = []

    for operation, requested in pending_operations(db, credential["project_id"], target):
        try:
            original, plan, approval = original_remote_operation(db, credential, operation)
            context, denied = (None, None)
            if not requested:
                context, denied = _check_deployment_authorization(uow, original, plan, approval, now_ts)
            row, _ = lock_binding(db, credential["project_id"], approval.binding_id)
            if operation_closed(db, operation):
                continue
            active = row["active_operation_id"] == operation
            cancellation = cancellation_status(db, operation, project_id=credential["project_id"])
            expired = approval.preauthorization_revision is not None and denied in {
                "deployment_approval_expired", "deployment_plan_expired_or_changed",
            }
            if active and not cancellation and (
                expired
                or _is_release_invalid_code(denied)
                or denied in {"deployment_approval_credential_not_current", "deployment_policy_changed"}
            ):
                cancellation = request_stop(
                    db, plan, operation, original["command_id"], denied, active=True,
                ).status
            if cancellation:
                if active and cancellation == "cancel_requested":
                    stopping.append(("stop_requested", plan, approval))
                continue
            results = step_results(db, operation)
            if any(value.status == "failed_known" for value in results.values()):
                blocked = "remote_original_execution_needs_reconciliation"
                continue
            if any(value.status in {"unknown", "running"} for value in results.values()):
                if active:
                    pending.append(("reconcile_original", plan, approval))
                continue
            if all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps):
                continue
            if denied:
                blocked = denied
                continue
            if not active:
                if context is None:
                    context = approval_context(uow, original)
                approved_preflight(context, plan.object_id, plan.digest)
            pending.append(("original_operation", plan, approval))
        except TaskBoundaryError as error:
            if error.code != "remote_target_scope_mismatch" and not operation_closed(db, operation):
                blocked = error.code

    choices = stopping + pending
    if choices:
        lock_target_execution(db, target.installation_id)
        if target_reconciliation_pending(db, target.installation_id):
            return RemotePollResult(
                kind="waiting_authorization",
                status="waiting_authorization",
                code="target_executor_reconciliation_pending",
            )
        choice_idx = (turn % len(choices)) if turn is not None else 0
        code, plan, approval = choices[choice_idx]
        issued = ()
        if code in {"original_operation", "stop_requested", "reconcile_original"}:
            issued = tuple(db.scalars(
                select(remote_grants.c.id)
                .where(remote_grants.c.operation_id == approval.operation_id)
                .order_by(remote_grants.c.id)
            ))
        return RemotePollResult(
            kind="deployment",
            status="ready",
            code=code,
            issued_grant_ids=issued,
            control_revision=(
                plan.value.expected_state.environment_revision + 2
                if code == "stop_requested"
                else None
            ),
            deployment=package_plan(db, plan, approval),
        )
    if blocked is not None:
        return RemotePollResult(
            kind="waiting_authorization",
            status="waiting_authorization",
            code=blocked,
        )
    return None


def _linked_incident_ids_for_deployment(db, project_id: str, plan_val, approval) -> tuple[str, ...]:
    """查询本次部署（回滚或修复发布）关联的故障编号列表。"""
    from modules.operations.repair_tables import incident_repairs
    from modules.operations.response_tables import incident_responses

    found: list[str] = []

    def _add(incident_id: str | None) -> None:
        if incident_id and incident_id not in found:
            found.append(incident_id)

    ir = incident_responses.c
    for inc_id in db.scalars(
        select(ir.incident_id).where(
            ir.project_id == project_id,
            ir.kind == "rollback",
            ir.target_kind == "deployment_plan",
            ir.target_id == plan_val.plan_id,
        )
    ).all():
        _add(inc_id)

    d = project_deliveries.c
    delivery_filters = [d.release_id == plan_val.release_id]
    if approval.delivery_id:
        delivery_filters.append(d.delivery_id == approval.delivery_id)
    rel_row = db.execute(
        select(releases.c.delivery_id, releases.c.task_id).where(
            releases.c.project_id == project_id,
            releases.c.release_id == plan_val.release_id,
        )
    ).one_or_none()
    if rel_row is not None:
        if rel_row.delivery_id:
            delivery_filters.append(d.delivery_id == rel_row.delivery_id)
        if rel_row.task_id:
            delivery_filters.append(d.task_id == rel_row.task_id)

    for inc_id in db.scalars(
        select(d.incident_id).where(
            d.project_id == project_id,
            d.incident_id.is_not(None),
            or_(*delivery_filters),
        )
    ).all():
        _add(inc_id)

    if rel_row is not None and rel_row.task_id:
        for inc_id in db.scalars(
            select(incident_repairs.c.incident_id).where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.task_id == rel_row.task_id,
            )
        ).all():
            _add(inc_id)

    return tuple(found)


def _enqueue_next_target_environments_in_uow(
    uow,
    *,
    client,
    project_id: str,
    release_id: str,
    completed_binding_id: str,
    fallback_command_id: str,
) -> None:
    """监测策略关闭时，部署确认生效后在同一事务内唤醒目标序列中排在后面的下一个环境。"""
    db = uow.connection
    rel_row = db.execute(select(
        releases.c.delivery_id, releases.c.task_id,
    ).where(
        releases.c.project_id == project_id,
        releases.c.release_id == release_id,
    )).one_or_none()
    d = project_deliveries.c
    conditions = [d.release_id == release_id]
    if rel_row is not None and rel_row.delivery_id is not None:
        conditions.append(d.delivery_id == rel_row.delivery_id)
    if rel_row is not None and rel_row.task_id is not None:
        conditions.append(d.task_id == rel_row.task_id)
    rows = db.execute(
        select(d.delivery_id, d.command_id, d.binding_ids)
        .where(d.project_id == project_id, or_(*conditions))
        .order_by(d.created_at.desc(), d.delivery_id.desc())
        .limit(32)
    ).mappings().all()
    seen_deliveries: set[str] = set()
    for row in rows:
        delivery_id = row["delivery_id"]
        if delivery_id in seen_deliveries:
            continue
        seen_deliveries.add(delivery_id)
        binding_ids = list(row["binding_ids"] or [])
        if completed_binding_id not in binding_ids:
            continue
        idx = binding_ids.index(completed_binding_id)
        if idx + 1 >= len(binding_ids):
            continue
        next_binding_id = binding_ids[idx + 1]
        source_cmd = row["command_id"]
        cmd_ok = db.scalar(select(commands.c.command_id).where(
            commands.c.command_id == source_cmd,
            commands.c.project_id == project_id,
            commands.c.status_code >= 200,
            commands.c.status_code < 300,
        ))
        effective_cmd = source_cmd if cmd_ok is not None else fallback_command_id
        dedupe_key = make_bounded_dedupe_key("auto-next-env", delivery_id, release_id, next_binding_id)
        enqueue_delivery_advance(
            uow,
            client,
            action="release.prepare_deployments",
            delivery_id=delivery_id,
            release_id=release_id,
            project_id=project_id,
            source_command_id=effective_cmd,
            dedupe_key=dedupe_key,
            trigger_kind="deployment_succeeded",
            related_object_kind="environment",
            related_object_id=completed_binding_id,
        )


def record_deployment_step_result(
    uow,
    credential,
    result: RemoteStepResult,
    *,
    client=None,
    post_commit_wakes=None,
) -> dict[str, Any]:
    """核对部署步骤执行回报并落地；已关闭或已成功操作的迟到回报只归档事件，绝不写回状态表。"""
    db = uow.connection
    original, plan, approval = original_remote_operation(db, credential, result.operation_id)
    command_id, project_id = original["command_id"], credential["project_id"]
    row, binding = lock_binding(db, project_id, plan.value.binding.binding_id)
    grant = db.execute(select(remote_grants).where(
        remote_grants.c.id == result.grant_id,
        remote_grants.c.credential_id == credential["credential_id"],
        remote_grants.c.operation_id == result.operation_id,
        remote_grants.c.step_id == result.step_id,
    )).mappings().one_or_none()
    if grant is None:
        raise TaskBoundaryError("remote_result_unbound")
    if grant["digest"] != delivery_digest(grant["value_json"]):
        raise TaskBoundaryError("remote_result_binding_invalid")
    original_grant = grant["value_json"]["permit"]["grant"]
    grant_binding = original_grant["binding"]
    if (
        original_grant["grant_id"] != result.grant_id
        or grant_binding["operation_id"] != result.operation_id
        or grant_binding["step_id"] != result.step_id
        or grant_binding["executor_instance"] != result.executor_instance
        or grant_binding["generation"] != result.generation
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")

    validate_result(plan, result, original_grant)

    digest = delivery_digest(result)
    key = "result-" + digest[7:]
    previous = db.execute(select(remote_results).where(remote_results.c.id == key)).mappings().one_or_none()
    if previous is not None:
        if (
            previous["digest"] != digest
            or previous["credential_id"] != credential["credential_id"]
            or previous["operation_id"] != result.operation_id
            or previous["step_id"] != result.step_id
            or previous["value_json"] != result.model_dump(mode="json")
        ):
            raise TaskBoundaryError("remote_message_identity_conflict")
        return {"digest": digest, "status": result.status}

    cancellation = cancellation_status(db, result.operation_id, project_id=project_id)
    closed = (cancellation == "stopped") or operation_closed(db, result.operation_id)
    existing_results = step_results(db, result.operation_id)
    already_succeeded = bool(plan.value.steps) and all(
        step.step_id in existing_results and existing_results[step.step_id].status == "succeeded"
        for step in plan.value.steps
    )
    ended = closed or already_succeeded

    step_version = next(
        index + 1 for index, step in enumerate(plan.value.steps) if step.step_id == result.step_id
    )
    if ended:
        if result.status == "running":
            raise TaskBoundaryError("remote_result_unbound")
        late_event_id = "late-result-" + digest[7:]
        if db.scalar(select(event_log.c.event_id).where(event_log.c.event_id == late_event_id)) is None:
            append_event(
                db,
                command_id=command_id,
                project_id=project_id,
                aggregate_kind="deployment",
                aggregate_id=result.operation_id,
                aggregate_version=step_version,
                event_type="deployment.late_step_archived",
                schema_version="remote-step-late-r1",
                payload=result,
                event_id=late_event_id,
            )
        return {"digest": digest, "status": result.status}

    if result.status == "running" and row["active_operation_id"] != result.operation_id:
        raise TaskBoundaryError("remote_result_unbound")
    if row["active_operation_id"] not in (None, result.operation_id):
        raise TaskBoundaryError("remote_result_unbound")

    save_projection(db, remote_results, credential, key, result, result.operation_id, result.step_id)
    if db.scalar(select(event_log.c.event_id).where(event_log.c.event_id == key)) is None:
        append_event(
            db,
            command_id=command_id,
            project_id=project_id,
            aggregate_kind="deployment",
            aggregate_id=result.operation_id,
            aggregate_version=step_version,
            event_type="deployment.step_observed",
            schema_version="remote-step-r1",
            payload=result,
            event_id=key,
        )

    results = step_results(db, result.operation_id)
    linked_incidents = _linked_incident_ids_for_deployment(db, project_id, plan.value, approval)
    if not cancellation and all(
        step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps
    ):
        confirm_deployment_in_uow(
            db,
            binding.binding_id,
            plan.value,
            approval,
            confirmed_at=result.observed_at,
        )
        observation = activate_post_deployment_monitoring(
            db,
            project_id=project_id,
            binding_id=binding.binding_id,
            operation_id=result.operation_id,
            plan=plan.value,
            confirmed_at=result.observed_at,
            executor_instance=result.executor_instance,
            generation=result.generation,
            delivery_id=approval.delivery_id,
            command_id=command_id,
            client=client,
        )
        if linked_incidents:
            from modules.operations.incidents import evaluate
            from modules.operations.remediation import on_deployment_succeeded_in_uow

            evaluate(db, binding.binding_id, client=client, now=result.observed_at)
            on_deployment_succeeded_in_uow(
                db,
                project_id=project_id,
                binding_id=binding.binding_id,
                incident_ids=linked_incidents,
                operation_id=result.operation_id,
                monitoring_observation=observation,
                now=result.observed_at,
            )
        if observation is None and client is not None:
            _enqueue_next_target_environments_in_uow(
                uow,
                client=client,
                project_id=project_id,
                release_id=plan.value.release_id,
                completed_binding_id=binding.binding_id,
                fallback_command_id=command_id,
            )
        if post_commit_wakes is not None:
            from modules.delivery.waking import HostCapacityWakeRequest

            target = read_target(db, project_id, binding.target_id, binding.installation_id)
            post_commit_wakes.append(
                HostCapacityWakeRequest(
                    host_id=target.physical_host_id,
                    trigger_id=f"dep-{result.operation_id}",
                )
            )
    elif linked_incidents and (result.status == "failed_known" or cancellation in {"cancel_requested", "stopped"}):
        from modules.operations.remediation import on_deployment_failed_in_uow

        on_deployment_failed_in_uow(
            db,
            client=client,
            project_id=project_id,
            incident_ids=linked_incidents,
            operation_id=result.operation_id,
            reason_code=result.reason_code or cancellation,
            command_id=command_id,
            now=result.observed_at,
        )
    elif not cancellation and result.status == "failed_known" and client is not None:
        from modules.delivery.autopilot import enqueue_autopilot
        from modules.delivery.deployment_rework import should_enqueue_deployment_triage

        if should_enqueue_deployment_triage(result.step_id, result.reason_code):
            enqueue_autopilot(
                uow,
                client,
                "release.deployment_rework",
                plan.value.release_id,
                command_id,
                f"auto-deploy-failed-{plan.object_id}",
                trigger_kind="deployment_failed",
                related_object_kind="deployment_plan",
                related_object_id=plan.object_id,
            )
    return {"digest": digest, "status": result.status}


def query_deployment_operation_status(
    uow,
    credential,
    operation_id: str,
    request: RemoteOperationStatusRequest,
    *,
    now: datetime | None = None,
) -> RemoteOperationStatus:
    """在环境行锁内核对指定部署操作的许可、步骤与有效性，供节点判断是否允许安全清理未发许可计划。"""
    db = uow.connection
    original, plan, approval = original_remote_operation(db, credential, operation_id)
    if request.plan_digest is not None and plan.digest != request.plan_digest:
        raise TaskBoundaryError("remote_plan_digest_mismatch")
    if (
        request.executor_instance != plan.value.executor_instance
        or request.generation != plan.value.generation
    ):
        raise TaskBoundaryError("remote_executor_stale")

    row, _ = lock_binding(db, credential["project_id"], approval.binding_id)
    now_ts = now if now is not None else db.scalar(select(func.clock_timestamp()))
    issued_grant_ids = tuple(db.scalars(
        select(remote_grants.c.id)
        .where(remote_grants.c.operation_id == operation_id)
        .order_by(remote_grants.c.id.asc())
    ))
    results = step_results(db, operation_id)
    recorded_step_ids = tuple(sorted(results))
    registered_rev = db.scalar(select(environment_revisions.c.environment_revision).where(
        environment_revisions.c.operation_id == operation_id,
    ))
    registered = registered_rev is not None
    active_on_binding = row["active_operation_id"] == operation_id
    closed = operation_closed(db, operation_id)
    cancellation = cancellation_status(db, operation_id, project_id=credential["project_id"])

    terminal_code: str | None = None
    if not registered and not cancellation and not closed:
        _, denied = _check_deployment_authorization(uow, original, plan, approval, now_ts)
        if denied is not None:
            terminal_code = denied
        elif row["environment_revision"] != plan.value.expected_state.environment_revision:
            terminal_code = "replan_required"

    all_succeeded = bool(plan.value.steps) and all(
        step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.value.steps
    )
    failed_result = next((v for v in results.values() if v.status == "failed_known"), None)
    any_unknown = any(v.status == "unknown" for v in results.values())

    if closed:
        status, code = "closed", "deployment_operation_closed"
    elif all_succeeded:
        status, code = "succeeded", "succeeded"
    elif cancellation == "stopped":
        status, code = "stopped", "deployment_stopped"
    elif cancellation == "cancel_requested":
        status, code = "cancel_requested", "deployment_cancel_requested"
    elif failed_result is not None:
        status = "failed"
        code = failed_result.reason_code or "remote_original_execution_needs_reconciliation"
    elif any_unknown:
        status, code = "unknown", "remote_step_result_unconfirmed"
    elif terminal_code is not None:
        status = "expired" if terminal_code in _EXPIRED_TERMINAL_CODES else "invalidated"
        code = terminal_code
    else:
        status, code = "active", "active"

    if cancellation in {"cancel_requested", "stopped"}:
        control_revision = plan.value.expected_state.environment_revision + 2
    elif registered_rev is not None:
        control_revision = int(registered_rev)
    else:
        control_revision = plan.value.expected_state.environment_revision + 1

    ever_issued = bool(issued_grant_ids)
    can_discard = (
        not registered
        and not active_on_binding
        and not issued_grant_ids
        and not recorded_step_ids
        and (cancellation == "stopped" or closed or terminal_code is not None)
    )
    return RemoteOperationStatus(
        operation_id=operation_id,
        kind="deployment",
        status=status,
        plan_digest=plan.digest,
        control_revision=control_revision,
        issued_grant_ids=issued_grant_ids,
        ever_issued_permit=ever_issued,
        can_discard_unissued=can_discard,
        code=code,
    )


def _validate_database_prepare_result(plan, result: RemoteStepResult) -> None:
    prep = plan.value.step_inputs.get("database_prepare") or {}
    db_role = prep.get("database_service")
    if not db_role or db_role not in result.state.services:
        raise TaskBoundaryError("remote_service_identity_mismatch")
    db_service = result.state.services[db_role]
    if db_service.state != "running" or db_service.docker_identity_kind != plan.value.docker_identity_kind:
        raise TaskBoundaryError("remote_service_identity_mismatch")
    service_update = plan.value.step_inputs["service_update"]
    expected_manifest = plan.value.normalized_spec.services[db_role].image.partition("@")[2]
    expected_cfg_digest = service_update["expected_config_digests"][db_role]
    expected_svc_digest = prep.get("service_config_digest")
    matches_new = (
        db_service.loaded_image_id == prep["expected_loaded_image_id"]
        and db_service.config_digest == expected_cfg_digest
        and db_service.manifest_digest == expected_manifest
        and db_service.operation_id == result.operation_id
        and db_service.release_id == plan.value.release_id
        and db_service.config_revision_id == plan.value.configuration.configuration.config_revision_id
        and (
            db_service.service_config_digest is None
            or expected_svc_digest is None
            or db_service.service_config_digest == expected_svc_digest
        )
    )
    if prep.get("mode") == "init":
        if not matches_new:
            raise TaskBoundaryError("remote_service_identity_mismatch")
        return
    expected_existing = plan.value.expected_state.services.get(db_role)
    if not matches_new and (expected_existing is None or db_service != expected_existing):
        raise TaskBoundaryError("remote_service_identity_mismatch")


def _validate_health_verify_result(plan, result: RemoteStepResult, no_migration_plan: bool) -> None:
    health = plan.value.step_inputs["health_verify"]
    expected_db_revision = health.get("database_revision")
    required_services = set(health.get("required_services", ()))
    init_services = set(health.get("init_services", ()))
    expected_services = required_services | init_services
    observed_roles = set(result.state.services)
    db_revision_ok = (
        result.state.database_revision == expected_db_revision
        if expected_db_revision is not None
        else (result.state.database_revision is None if no_migration_plan else True)
    )
    services_state_ok = (
        required_services <= observed_roles <= expected_services
        and all(
            (service.state in {"completed", "running"} if role in init_services else service.state == "running")
            for role, service in result.state.services.items()
        )
    )
    if (
        result.health_started_at is None
        or result.health_finished_at is None
        or result.health_samples < 2
        or (result.health_finished_at - result.health_started_at).total_seconds() < plan.value.health_window_seconds
        or result.observed_at < result.health_finished_at
        or result.state.environment_revision != plan.value.expected_state.environment_revision + 1
        or result.state.release_id != plan.value.release_id
        or result.state.config_revision_id != plan.value.configuration.configuration.config_revision_id
        or not db_revision_ok
        or not services_state_ok
    ):
        raise TaskBoundaryError("remote_health_window_incomplete")

    inputs = plan.value.step_inputs["service_update"]
    downtime_services = set(inputs.get("downtime_services") or ())
    expected_svc_digests = inputs.get("service_config_digests") or {}
    for role, service in result.state.services.items():
        digest_mismatch = (
            service.service_config_digest is not None
            and role in expected_svc_digests
            and service.service_config_digest != expected_svc_digests[role]
        )
        retained_unchanged = role not in downtime_services and role in plan.value.expected_state.services
        if (
            service.loaded_image_id != inputs["expected_loaded_image_ids"][role]
            or service.config_digest != inputs["expected_config_digests"][role]
            or service.manifest_digest != plan.value.normalized_spec.services[role].image.partition("@")[2]
            or service.docker_identity_kind != plan.value.docker_identity_kind
            or digest_mismatch
            or (
                retained_unchanged
                and service != plan.value.expected_state.services[role]
            )
            or (
                not retained_unchanged
                and (
                    service.operation_id != result.operation_id
                    or service.release_id != result.state.release_id
                    or service.config_revision_id != result.state.config_revision_id
                )
            )
        ):
            raise TaskBoundaryError("remote_service_identity_mismatch")


def validate_result(plan, result: RemoteStepResult, grant: dict[str, Any]) -> None:
    """校验部署步骤回报的许可绑定、数据库证据、数据库前置准备与健康窗口服务身份。"""
    step = next((s for s in plan.value.steps if s.step_id == result.step_id), None)
    if (
        step is None
        or result.plan_digest != plan.digest
        or result.input_digest != step.input_digest
        or result.executor_instance != plan.value.executor_instance
        or result.generation != plan.value.generation
        or grant["binding"]["plan_digest"] != result.plan_digest
        or grant["binding"]["input_digest"] != result.input_digest
    ):
        raise TaskBoundaryError("remote_result_binding_invalid")
    if result.status != "succeeded":
        return
    if result.state.unregistered_resources:
        raise TaskBoundaryError("remote_result_unreconciled_resources")
    health = plan.value.step_inputs["health_verify"]
    expected_db_revision = health.get("database_revision")
    has_migrate_step = "database_migrate" in plan.value.step_inputs
    no_migration_plan = (
        not has_migrate_step
        and expected_db_revision is None
        and plan.value.expected_state.database_revision is None
    )
    if no_migration_plan and (
        result.state.database_revision is not None
        or (
            step.kind != "database_prepare"
            and (result.database_operation_id or result.database_input_digest or result.database_postchecks)
        )
    ):
        raise TaskBoundaryError("remote_database_evidence_incomplete")
    if step.kind == "database_prepare":
        _validate_database_prepare_result(plan, result)
    if step.kind == "database_migrate":
        if (
            result.database_operation_id != result.operation_id
            or result.database_input_digest != step.input_digest
            or any(not isinstance(item, str) or not item.strip() for item in result.database_postchecks)
            or (expected_db_revision is not None and result.state.database_revision != expected_db_revision)
        ):
            raise TaskBoundaryError("remote_database_evidence_incomplete")
    if step.kind == "health_verify":
        _validate_health_verify_result(plan, result, no_migration_plan)
