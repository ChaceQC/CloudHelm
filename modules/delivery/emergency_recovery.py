"""在隔离库补记停写前的交还审批。旧决定仅供对照，目标机仍需重新确认。"""

from database.commands import lock_and_get, save_result
from database.readiness import DatabaseNotReady
from modules.delivery.emergency_application import _approve
from modules.delivery.emergency_store import maintenance_record, report_key
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.audit import record_restored_authorization
from modules.identity.authorization import authorize_current
from packages.contracts.p0.identity_contracts import CommandIntent, request_digest
from packages.contracts.p1.delivery_requests import DeliveryCommandBody
from packages.contracts.p1.emergency_management import ApproveEmergencyHandback


def restore_handback_approval(uow, record):
    db, project = uow.connection, record.project_id
    command, grant = record.command, record.authorization
    maintenance_id = record.report.gate.maintenance_id
    _, current = maintenance_record(db, project, maintenance_id)
    if (current.status != "awaiting_hub" or current.report != record.report
            or record.event_id != (current.recheck_id or report_key(project, maintenance_id)) + "-decision"
            or grant.caller.kind != "human" or not grant.allowed):
        raise DatabaseNotReady("recovery_handback_basis_mismatch")

    request = ApproveEmergencyHandback(recovery_result_digest=current.recovery_result_digest,
        resource_scope=current.report.gate.resource_scope, recheck_id=current.recheck_id)
    body = DeliveryCommandBody(target_id=maintenance_id, request=request.model_dump(mode="json", exclude_none=True))
    intent = CommandIntent(request_schema_revision="p4-maintenance-approve-r1", caller=grant.caller,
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
    if _approve(db, command, project, maintenance_id, request) != record.decision:
        raise DatabaseNotReady("recovery_handback_decision_mismatch")
