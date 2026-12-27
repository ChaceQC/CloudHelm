"""在隔离库补记停写前的交还审批。旧决定仅供对照，目标机仍需重新确认。"""

from sqlalchemy import select

from database.commands import lock_and_get, save_result
from database.json_access import json_text
from database.readiness import DatabaseNotReady
from modules.delivery.emergency_application import _approve
from modules.delivery.emergency_evidence import approval_evidence
from modules.delivery.emergency_store import maintenance_record, report_key
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.audit import record_restored_authorization
from modules.identity.authorization import authorize_current
from modules.identity.tables import audit_records
from packages.contracts.deployments.requests import DeliveryCommandBody
from packages.contracts.identity.auth import CommandIntent, request_digest
from packages.contracts.maintenance.emergency import MAINTENANCE_APPROVE_SCHEMA, ApproveEmergencyHandback


def restore_handback_approval(uow, record):
    db, project = uow.connection, record.project_id
    command, grant = record.command, record.authorization
    maintenance_id = record.report.gate.maintenance_id
    _, current = maintenance_record(db, project, maintenance_id)
    evidence_id = current.recheck_id or report_key(project, maintenance_id)
    if (current.status != "awaiting_hub" or current.report != record.report
            or record.decision.reconciliation_ref.object_id != evidence_id
            or not record.event_id
            or grant.caller.kind != "human" or not grant.allowed):
        raise DatabaseNotReady("recovery_handback_basis_mismatch")

    request = ApproveEmergencyHandback(recovery_result_digest=current.recovery_result_digest,
        resource_scope=current.report.gate.resource_scope, recheck_id=current.recheck_id)
    body = DeliveryCommandBody(target_id=maintenance_id, request=request.model_dump(mode="json", exclude_none=True))
    intent = CommandIntent(request_schema_revision=MAINTENANCE_APPROVE_SCHEMA, caller=grant.caller,
        scope=grant.scope, target=grant.target, action="project.manage", expected_resource_revision=1)
    if (command.model_dump(include=set(CommandIntent.model_fields)) != intent.model_dump()
            or command.request_digest != request_digest(intent, body) or lock_and_get(db, command) is not None):
        raise DatabaseNotReady("recovery_handback_command_mismatch")
    record_restored_authorization(db, grant, "restored_handback_authorization")
    save_result(db, command, record.decision, status_code=200, authorization=grant)
    actor = actor_for_command(uow, command.command_id)
    access = authorize_current(uow, actor, AuthoritativeResource(project, "project", project), "project.manage")
    if access.envelope.model_copy(update={"decision_id": grant.decision_id}) != grant:
        raise DatabaseNotReady("recovery_handback_authorization_mismatch")
    # 沿用首次审批对原部署、服务、迁移和执行器的检查。决定仍绑定原通道身份。
    if _approve(db, command, project, maintenance_id, request, event_id=record.event_id) != record.decision:
        raise DatabaseNotReady("recovery_handback_decision_mismatch")


def confirmed_handback(db, recovery_id, frozen_digest):
    """只列出补记后在本次还原中完成双向确认的新命令和三条事件。"""
    audit = audit_records.c
    restored = db.scalar(select(audit.scope_json).where(
        audit.audit_session_id == recovery_id, audit.action == "maintenance.hub.restore_handback_approval",
        audit.outcome == "allowed", json_text(audit.scope_json, "frozen_inventory", "digest") == frozen_digest))
    if not restored:
        return None
    project, maintenance = restored["project_id"], restored["maintenance_id"]
    state, current = maintenance_record(db, project, maintenance)
    if current.status != "handed_back" or state.hub_incarnation != recovery_id:
        return None
    report_id = report_key(project, maintenance)
    checked = approval_evidence(db, project, state, current, report_id)
    if (not current.recheck_id or not state.receipt_event_id
            or current.recovery_result_digest != restored["recovery_result_digest"]
            or current.receipt.handback.hub_confirmation_ref != checked.decision.hub_confirmation_ref):
        raise DatabaseNotReady("recovery_handback_basis_mismatch")
    return {"maintenance_id": maintenance, "command_id": checked.command.command_id,
            "event_ids": [current.recheck_id, checked.event_id, state.receipt_event_id]}
