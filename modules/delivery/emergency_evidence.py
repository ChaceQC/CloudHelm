"""停写时保存已获 Hub 批准、仍在等待本机管理员确认的交还记录。"""

from sqlalchemy import select

from database.commands import get_by_id
from database.readiness import DatabaseNotReady
from modules.delivery.emergency_store import maintenance_record
from modules.identity.actors import AuthoritativeResource
from modules.identity.tables import audit_records
from modules.sync.tables import event_log
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import AuthorizationEnvelope, CommandEnvelope, request_digest
from packages.contracts.maintenance.emergency import (
    MAINTENANCE_APPROVE_SCHEMA,
    ApproveEmergencyHandback,
    EmergencyDecision,
    EmergencyReport,
)


class HandbackApproval(Contract):
    project_id: Identifier
    report: EmergencyReport
    decision: EmergencyDecision
    command: CommandEnvelope
    authorization: AuthorizationEnvelope
    event_id: Identifier


def pending_approvals(connection) -> dict[str, HandbackApproval]:
    approvals = {}
    event, unlocked = event_log.c, event_log.alias("unlocked").c
    reports = select(event.project_id, event.aggregate_id, event.event_id).where(
        event.event_type == "maintenance.reported",
        ~select(unlocked.event_id).where(
            unlocked.project_id == event.project_id,
            unlocked.aggregate_id == event.aggregate_id,
            unlocked.event_type == "maintenance.unlocked",
        ).exists())
    for project_id, maintenance_id, report_id in connection.execute(reports):
        state, record = maintenance_record(connection, project_id, maintenance_id)
        if record.status != "awaiting_local":
            continue
        approvals[maintenance_id] = approval_evidence(connection, project_id, state, record, report_id)
    return approvals


def approval_evidence(connection, project_id, state, record, report_id) -> HandbackApproval:
    """核对本次决定的审批命令、事件和用户授权。"""
    event, maintenance_id = event_log.c, record.maintenance_id
    decision = record.decision
    confirmation = decision.hub_confirmation_ref
    # 重核后必须使用对应的新审批，原报告下的旧决定已经失效。
    evidence_id = record.recheck_id or report_id
    approved_row = connection.execute(
        select(event.event_id, event.command_id)
        .where(
            event.event_type == "maintenance.approved",
            event.project_id == project_id,
            event.aggregate_kind == "maintenance",
            event.aggregate_id == maintenance_id,
            event.correlation_id == evidence_id,
        )
        .order_by(event.aggregate_version.desc(), event.created_at.desc())
        .limit(1)
    ).one_or_none()
    if (approved_row is None or approved_row.command_id != confirmation.object_id
            or (state.decision_event_id is not None and approved_row.event_id != state.decision_event_id)
            or decision.maintenance_id != maintenance_id
            or decision.current_hub_incarnation != state.hub_incarnation
            or decision.reconciliation_ref.object_id != evidence_id
            or decision.recovery_result_digest != record.recovery_result_digest
            or decision.resource_scope != record.report.gate.resource_scope):
        raise DatabaseNotReady("recovery_handback_event_mismatch")
    event_id, command_id = approved_row.event_id, approved_row.command_id
    stored = get_by_id(connection, command_id)
    if stored is None or stored.status_code != 200 or stored.result != decision.model_dump(mode="json"):
        raise DatabaseNotReady("recovery_handback_command_mismatch")
    command = stored.envelope
    request = ApproveEmergencyHandback(recovery_result_digest=record.recovery_result_digest,
        resource_scope=decision.resource_scope, recheck_id=record.recheck_id)
    body = DeliveryCommandBody(target_id=maintenance_id, request=request.model_dump(mode="json", exclude_none=True))
    scope = AuthoritativeResource(project_id, "project", project_id).scope
    if (command.request_schema_revision != MAINTENANCE_APPROVE_SCHEMA or command.action != "project.manage"
            or command.scope != scope or command.target != scope or command.caller.kind != "human"
            or command.caller.subject_id != confirmation.authority or command.request_digest != confirmation.digest
            or command.request_digest != request_digest(command, body)):
        raise DatabaseNotReady("recovery_handback_command_mismatch")
    audit = connection.execute(select(audit_records).where(
        audit_records.c.decision_id == stored.authorization_decision_id)).one_or_none()
    if (audit is None or audit.outcome != "allowed" or audit.audit_session_id != stored.audit_session_id
            or audit.subject_id != command.caller.subject_id or audit.caller_kind != command.caller.kind
            or audit.project_id != project_id or audit.action != command.action or audit.role != "project_owner"
            or audit.scope_json != command.scope.model_dump(mode="json")
            or audit.target_json != command.target.model_dump(mode="json")):
        raise DatabaseNotReady("recovery_handback_authorization_mismatch")
    authorization = AuthorizationEnvelope(caller=command.caller, role=audit.role, scope=command.scope,
        target=command.target, action=command.action, permission_revision=audit.permission_revision,
        policy_revision=audit.policy_revision, resource_revision=audit.resource_revision,
        audit_session_id=audit.audit_session_id, decision_id=audit.decision_id, allowed=True)
    return HandbackApproval(project_id=project_id, report=record.report,
        decision=decision, command=command, authorization=authorization, event_id=event_id)
