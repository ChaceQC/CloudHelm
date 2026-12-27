"""隔离演练中的维护上报、项目管理员审批和目标机解锁确认。"""

from uuid import uuid4

from sqlalchemy import insert, select, update

from database.commands import lock_and_get, save_result
from database.json_access import json_text
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_tables import delivery_targets, environment_bindings, environment_revisions
from modules.delivery.emergency_reconciliation import lock_original, reconcile_original, reconcile_services
from modules.delivery.emergency_store import (
    RecordedMaintenance, RecordedRecheck, find_maintenance, maintenance_record, report_key,
)
from packages.contracts.common.primitives import delivery_digest
from modules.delivery.target_facts import lock_target_execution, read_target, target_reconciliation_pending
from modules.identity.actors import AuthenticatedActor
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.requests import DeliveryCommandBody, DeliveryCommandResult
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.maintenance.emergency import MAINTENANCE_APPROVE_SCHEMA, EmergencyDecision


def _check_scope(credential, report):
    if (credential["target_id"] != report.target_id
            or credential["installation_id"] != report.gate.installation_id):
        raise TaskBoundaryError("remote_target_scope_mismatch", status_code=403)


def _current_target(connection, project_id, report, generation):
    target = read_target(connection, project_id, report.target_id, report.gate.installation_id)
    if target.executor_instance != report.gate.executor_instance or target.generation != generation:
        raise TaskBoundaryError("remote_executor_stale")
    return target


def receive_report(connection, credential, report, incarnation):
    _check_scope(credential, report)
    gate, project_id = report.gate, credential["project_id"]
    key = report_key(project_id, gate.maintenance_id)
    response = {"digest": delivery_digest(report), "status": "received"}
    if previous := find_maintenance(connection, project_id, key):
        state, record = previous
        if record.report != report:
            raise TaskBoundaryError("remote_message_identity_conflict")
        if record.receipt or state.hub_incarnation == incarnation:
            return response
        # 旧通道迟到的重报不能替换新通道的核对记录。
        seen = select(event_log.c.event_id).where(event_log.c.project_id == project_id,
            event_log.c.aggregate_id == gate.maintenance_id,
            event_log.c.event_type.in_(("maintenance.reported", "maintenance.rechecked")),
            json_text(event_log.c.payload, "hub_incarnation") == incarnation)
        if connection.scalar(select(seen.exists())):
            return response
        _current_target(connection, project_id, report, state.generation)
        original, _, _ = lock_original(connection, project_id, report)
        append_event(connection, command_id=original["command_id"], project_id=project_id,
            aggregate_kind="maintenance", aggregate_id=gate.maintenance_id, aggregate_version=state.version + 1,
            event_type="maintenance.rechecked", schema_version="maintenance-recheck-r1",
            payload=RecordedRecheck(hub_incarnation=incarnation, recovery_result_digest=record.recovery_result_digest,
                generation=state.generation))
        return response
    _current_target(connection, project_id, report, report.generation)
    if target_reconciliation_pending(connection, gate.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    original, _, _ = lock_original(connection, project_id, report)
    # 失败和结果不明也要暂停普通部署，核对结果只决定能否交还。
    append_event(connection, command_id=original["command_id"], project_id=project_id,
        aggregate_kind="maintenance", aggregate_id=gate.maintenance_id, aggregate_version=1,
        event_id=key, event_type="maintenance.reported", schema_version="maintenance-report-r1",
        payload=RecordedMaintenance(report=report, hub_incarnation=incarnation))
    return response


def approval_command(auth, maintenance_id, request, idempotency_key):
    intent = CommandIntent(request_schema_revision=MAINTENANCE_APPROVE_SCHEMA, caller=auth.caller,
        scope=auth.scope, target=auth.target, action=auth.action, expected_resource_revision=1)
    body = DeliveryCommandBody(target_id=maintenance_id, request=request.model_dump(mode="json", exclude_none=True))
    return CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
        request_digest=request_digest(intent, body))


def approve_handback(engine, actor, project_id, maintenance_id, request, *, idempotency_key):
    if not isinstance(actor, AuthenticatedActor) or actor.principal.kind != "human":
        raise TaskBoundaryError("emergency_approval_requires_human", status_code=403)
    with UnitOfWork(engine) as uow:
        connection = uow.connection
        auth = delivery_context(uow, actor, project_id, "project.manage").authorization.envelope
        command = approval_command(auth, maintenance_id, request, idempotency_key)
        if previous := lock_and_get(connection, command):
            if previous.status_code == 200:
                return EmergencyDecision.model_validate(previous.result)
            raise TaskBoundaryError(previous.result["code"], status_code=previous.status_code)
        try:
            decision = _approve(connection, command, project_id, maintenance_id, request)
        except TaskBoundaryError as error:
            if error.status_code != 409:
                raise
            rejected = DeliveryCommandResult(command_id=command.command_id, project_id=project_id,
                outcome="rejected", code=error.code)
            save_result(connection, command, rejected, status_code=409, authorization=auth)
        else:
            save_result(connection, command, decision, status_code=200, authorization=auth)
            return decision
    raise TaskBoundaryError(rejected.code)


def _approve(connection, command, project_id, maintenance_id, request, *, event_id=None):
    lock_target_execution(connection, request.resource_scope[-1])
    state, record = maintenance_record(connection, project_id, maintenance_id)
    report = record.report
    if (request.recheck_id != record.recheck_id or request.recovery_result_digest != record.recovery_result_digest
            or request.resource_scope != report.gate.resource_scope):
        raise TaskBoundaryError("emergency_handback_mismatch")
    if record.decision:
        raise TaskBoundaryError("emergency_already_approved")
    target = _current_target(connection, project_id, report, state.generation)
    _, plan, revision = lock_original(connection, project_id, report)
    reconcile_original(connection, plan, report)
    reconcile_services(connection, plan, report, revision)
    key = record.recheck_id or report_key(project_id, maintenance_id)
    decision = EmergencyDecision(maintenance_id=maintenance_id, expected_generation=report.generation + 1,
        current_hub_incarnation=state.hub_incarnation, environment_revision=revision + 1, unknown_conflicts=0,
        recovery_result_digest=record.recovery_result_digest, resource_scope=report.gate.resource_scope,
        hub_confirmation_ref=EngineeringRef(kind="approval", object_id=command.command_id, revision="1",
            authority=command.caller.subject_id, digest=command.request_digest, digest_algorithm="sha256"),
        reconciliation_ref=EngineeringRef(kind="evidence", object_id=key, revision="1",
            digest=record.recovery_result_digest, digest_algorithm="sha256"))
    # 首次批准使旧计划失效。换通道后重新批准仍沿用本次维护登记的版本。
    if target.generation == report.generation:
        updated = target.model_copy(update={"generation": decision.expected_generation})
        connection.execute(update(delivery_targets).where(delivery_targets.c.project_id == project_id,
            delivery_targets.c.target_id == target.target_id).values(registration_json=updated.model_dump(mode="json"),
            digest=delivery_digest(updated)))
    append_event(connection, command_id=command.command_id, project_id=project_id,
        aggregate_kind="maintenance", aggregate_id=maintenance_id, aggregate_version=state.version + 1,
        event_id=event_id, event_type="maintenance.approved", schema_version="maintenance-decision-r1",
        correlation_id=key, payload=decision)
    return decision


def query_decision(connection, credential, maintenance_id, incarnation):
    _, record = maintenance_record(connection, credential["project_id"], maintenance_id)
    _check_scope(credential, record.report)
    if not record.decision:
        raise TaskBoundaryError("emergency_decision_pending")
    if record.decision.current_hub_incarnation != incarnation:
        raise TaskBoundaryError("emergency_handback_mismatch")
    _current_target(connection, credential["project_id"], record.report, record.decision.expected_generation)
    return record.decision


def receive_receipt(connection, credential, receipt, incarnation, *, post_commit_wakes=None):
    project_id, handback = credential["project_id"], receipt.handback
    state, record = maintenance_record(connection, project_id, handback.maintenance_id)
    report, decision = record.report, record.decision
    _check_scope(credential, report)
    response = {"digest": delivery_digest(receipt), "status": "received"}
    if record.receipt:
        if record.receipt != receipt:
            raise TaskBoundaryError("remote_message_identity_conflict")
        return response
    local = handback.local_admin_confirmation_ref
    if (not decision or decision.current_hub_incarnation != incarnation
            or receipt.environment_revision != decision.environment_revision
            or handback.model_dump(exclude={"local_admin_confirmation_ref"}) != decision.model_dump(exclude={"environment_revision"})
            or local.authority != report.gate.local_admin_identity or local.digest != record.recovery_result_digest
            or receipt.unlocked_at < report.observed_at):
        raise TaskBoundaryError("emergency_handback_mismatch")
    _current_target(connection, project_id, report, decision.expected_generation)
    _, plan, revision = lock_original(connection, project_id, report)
    reconcile_original(connection, plan, report)
    if revision + 1 != decision.environment_revision:
        raise TaskBoundaryError("emergency_handback_mismatch")
    connection.execute(insert(environment_revisions).values(binding_id=report.plan.binding_id,
        environment_revision=decision.environment_revision, plan_id=plan.plan_id,
        operation_id=report.gate.recovery_operation_id))
    # 混合版本时 confirmed_release_id 和 confirmed_config_revision_id 均置空，实际各服务来源保存在维护报告与现场观测中。
    single_version = report.state.release_id is not None and report.state.config_revision_id is not None
    connection.execute(update(environment_bindings).where(environment_bindings.c.binding_id == report.plan.binding_id)
        .values(
            environment_revision=decision.environment_revision,
            active_operation_id=None,
            target_plan_id=None,
            target_release_id=None,
            target_config_revision_id=None,
            confirmed_plan_id=plan.plan_id,
            confirmed_operation_id=report.gate.recovery_operation_id,
            confirmed_release_id=report.state.release_id if single_version else None,
            confirmed_config_revision_id=report.state.config_revision_id if single_version else None,
            confirmed_at=receipt.unlocked_at,
            confirmed_state_source="emergency_handback",
        ))
    append_event(connection, command_id=decision.hub_confirmation_ref.object_id, project_id=project_id,
        aggregate_kind="maintenance", aggregate_id=handback.maintenance_id, aggregate_version=state.version + 1,
        event_type="maintenance.unlocked", schema_version="maintenance-receipt-r1",
        correlation_id=report_key(project_id, handback.maintenance_id), payload=receipt)
    if post_commit_wakes is not None:
        from modules.delivery.waking import EnvironmentWakeRequest

        post_commit_wakes.append(
            EnvironmentWakeRequest(
                project_id=project_id,
                binding_id=report.plan.binding_id,
                trigger_kind="emergency_handed_back",
                trigger_id=report.gate.recovery_operation_id,
            )
        )
    return response
