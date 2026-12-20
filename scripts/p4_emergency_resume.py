"""在同一演练库上重建远端通道，按原报告再次取得双方确认。"""

from datetime import UTC, datetime

from sqlalchemy import select

from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.sync.tables import event_log
from packages.contracts.p0.emergency_contracts import MaintenanceHandback
from packages.contracts.p1.emergency_contracts import EmergencyReceipt
from scripts.p4_emergency_hub_check import channel, check_maintenance_lock, handback_drill, prepare_receipt


def main():
    with handback_drill(55648) as hub:
        report = hub.report
        maintenance_id = report.gate.maintenance_id
        path = f"/api/projects/drill-project/emergency-maintenance/{maintenance_id}"
        with hub.open_channel() as original:
            receipt = prepare_receipt(hub.api, original, report)
            before = hub.api.get(path).json()
            assert before["report"] == report.model_dump(mode="json") and before["receipt"] is None
            old_identity = receipt.handback.current_hub_incarnation

        with hub.open_channel() as restarted:
            try:
                restarted.emergency_decision(maintenance_id)
                raise AssertionError("新通道不能沿用旧身份的交还决定")
            except channel.RemoteChannelError as exc:
                assert exc.code == "emergency_handback_mismatch"
            try:
                restarted.emergency_receipt(receipt)
                raise AssertionError("迟到的旧身份解锁消息不能解除维护")
            except channel.RemoteChannelError as exc:
                assert exc.code == "emergency_handback_mismatch"

            new_identity = check_maintenance_lock(restarted, report, receipt.handback.expected_generation)
            assert new_identity != old_identity
            restarted.emergency_report(report)
            restarted.emergency_report(report)
            renewed = hub.api.get(path).json()
            assert renewed["status"] == "awaiting_hub" and renewed["decision"] is None
            assert renewed["report"] == before["report"] and renewed["recheck_id"]
            body = {"resource_scope": report.gate.resource_scope, "recovery_result_digest": before["recovery_result_digest"]}
            url = path + "/approvals"
            retry = hub.api.post(url, headers={"Idempotency-Key": "drill-approval"}, json=body)
            assert retry.status_code == 200 and retry.json() == before["decision"]
            rejected = hub.api.post(url, headers={"Idempotency-Key": "missing-recheck"}, json=body)
            assert rejected.status_code == 409 and rejected.json()["code"] == "emergency_handback_mismatch"
            body["recheck_id"] = renewed["recheck_id"]
            approval = hub.api.post(url, headers={"Idempotency-Key": "drill-recheck"}, json=body)
            assert approval.status_code == 200, approval.json().get("code")
            decision = restarted.emergency_decision(maintenance_id)
            assert decision.model_dump(mode="json") == approval.json()
            assert decision.current_hub_incarnation == new_identity and decision.expected_generation == 2
            assert decision.reconciliation_ref.object_id == renewed["recheck_id"]
            assert decision.hub_confirmation_ref != receipt.handback.hub_confirmation_ref
            check_maintenance_lock(restarted, report, decision.expected_generation)
            try:
                restarted.emergency_receipt(receipt)
                raise AssertionError("旧解锁消息不能代替新决定的本机确认")
            except channel.RemoteChannelError as exc:
                assert exc.code == "emergency_handback_mismatch"
            local = receipt.handback.local_admin_confirmation_ref.model_copy(update={"object_id": "local-recheck"})
            handback = MaintenanceHandback(**decision.model_dump(exclude={"environment_revision"}),
                                          local_admin_confirmation_ref=local)
            confirmed = EmergencyReceipt(handback=handback, environment_revision=3, unlocked_at=datetime.now(UTC))
            restarted.emergency_receipt(confirmed)
            restarted.emergency_receipt(confirmed)
            assert hub.api.get(path).json()["status"] == "handed_back"
            assert restarted.poll("drill-executor", 2).status == "idle"

        with hub.control.begin() as db:
            assert db.scalar(select(environment_bindings.c.environment_revision).where(
                environment_bindings.c.binding_id == report.plan.binding_id)) == report.state.environment_revision + 1
            assert db.scalar(select(environment_revisions.c.operation_id).where(
                environment_revisions.c.operation_id == report.gate.recovery_operation_id)) == report.gate.recovery_operation_id
            events = list(db.scalars(select(event_log.c.event_type).where(
                event_log.c.aggregate_id == maintenance_id).order_by(event_log.c.aggregate_version)))
            assert events == ["maintenance.reported", "maintenance.approved", "maintenance.rechecked",
                              "maintenance.approved", "maintenance.unlocked"], events
    print("临时 Hub", hub.project_name, "通道身份", old_identity, "→", new_identity)
    print("维护", maintenance_id, "原操作", report.gate.original_operation_id,
        "旧审批", receipt.handback.hub_confirmation_ref.object_id)
    print("核对编号", renewed["recheck_id"], "新审批", decision.hub_confirmation_ref.object_id)
    print("交还后执行器版本 2，环境修订 3，事件", events)


if __name__ == "__main__":
    main()
