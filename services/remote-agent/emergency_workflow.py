"""本机命令一次只推进管理员确认的动作。中断后只查原记录。"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import model_validator

from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p0.decision_common import Contract, Digest, Identifier
from packages.contracts.p0.emergency_contracts import MaintenanceGate, MaintenanceHandback
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.emergency_contracts import EmergencyReceipt, EmergencyReport, RecoveryAction, RecoveryPlan
from packages.contracts.p1.remote_delivery import RemoteStepResult
from . import emergency_ledger
from .ledger import RemoteError


class LocalRequest(Contract):
    command: Literal["lock", "plan", "execute", "status", "report", "decision", "handback"]
    operation_id: Identifier | None = None
    maintenance_id: Identifier | None = None
    recovery: RecoveryAction | None = None
    confirm_digest: Digest | None = None

    @model_validator(mode="after")
    def required_fields(self):
        if ((self.command == "lock") != (self.operation_id is not None)
                or (self.command != "lock") != (self.maintenance_id is not None)
                or (self.command == "plan") != (self.recovery is not None)
                or (self.command in ("execute", "handback")) != (self.confirm_digest is not None)):
            raise ValueError("emergency_request_invalid")
        return self


def _inspect(backend, deployment, action, authority):
    from . import recovery

    if action.action not in authority.profile.allowed_actions:
        raise RemoteError("emergency_action_denied")
    before = recovery.inspect(backend, deployment, action.action, action.service, action.source_operation_id)
    source_digest = None
    if action.source_operation_id:
        source_digest = backend.ledger.db.execute("SELECT digest FROM operations WHERE id=?",
            (action.source_operation_id,)).fetchone()[0]
    return before, source_digest


def _plan(backend, deployment, gate, action, authority):
    before, source_digest = _inspect(backend, deployment, action, authority)
    now = authority.check()
    # 过期后需所有者重签更高修订，管理员重新制定计划。旧摘要不再适用。
    gate = gate.model_copy(update={"profile_revision": authority.profile.revision})
    expires_at = min(authority.profile.valid_until, now + timedelta(seconds=authority.profile.max_execution_seconds))
    plan = RecoveryPlan(**action.model_dump(), maintenance_id=gate.maintenance_id, binding_id=gate.resource_scope[0],
        original_operation_id=gate.original_operation_id, original_plan_digest=deployment.plan_digest,
        recovery_operation_id="recovery-" + uuid4().hex, source_plan_digest=source_digest,
        before=before, expires_at=expires_at)
    backend.ledger.db.execute("UPDATE emergency_sessions SET gate=?,plan=? WHERE id=? AND approval IS NULL",
        (gate.model_dump_json(), plan.model_dump_json(), gate.maintenance_id))
    return {"plan": plan.model_dump(mode="json"), "plan_digest": delivery_digest(plan)}


def _execute(backend, deployment, status, gate, plan, digest, authority):
    from . import recovery

    ledger = backend.ledger
    if delivery_digest(plan) != digest or plan.original_plan_digest != deployment.plan_digest:
        raise RemoteError("emergency_plan_digest_mismatch")
    before, source_digest = _inspect(backend, deployment, plan, authority)
    if before != plan.before or source_digest != plan.source_plan_digest:
        raise RemoteError("remote_actual_state_drift")
    gate = gate.model_copy(update={"recovery_operation_id": plan.recovery_operation_id})

    def check_start():
        if authority.check() >= plan.expires_at:
            raise RemoteError("emergency_plan_expired")
        if not ledger.db.execute("SELECT 1 FROM emergency_sessions WHERE id=? AND gate=? AND plan=? "
                "AND approval=? AND report IS NULL AND receipt IS NULL",
                (gate.maintenance_id, gate.model_dump_json(), plan.model_dump_json(), authority.proof)).fetchone():
            raise RemoteError("emergency_intent_invalid")

    with ledger.transaction():
        ledger.db.execute("UPDATE emergency_sessions SET gate=?,approval=? WHERE id=? AND approval IS NULL",
            (gate.model_dump_json(), authority.proof, gate.maintenance_id))
        check_start()
        ledger.db.execute("UPDATE operations SET status=? WHERE id=? AND status IN ('active','stopping')",
            (status, deployment.operation_id))
    try:
        state = recovery.execute(backend, deployment, plan, check_start)
        outcome = "succeeded"
    except RemoteError:
        # 重新读现场，绝不根据一次异常推断未执行。读不到则保留意图，等待人工盘查。
        state = backend.observe(deployment)
        outcome = "unknown"
    report = _record(ledger, deployment, status, gate, plan, outcome, state)
    return {"report": report.model_dump(mode="json"), "recovery_result_digest": delivery_digest(report)}


def _record(ledger, deployment, status, gate, plan, outcome, state):
    unused = ledger.db.execute("SELECT id FROM grants WHERE operation=? AND closed=1 AND id NOT IN "
        "(SELECT grant_id FROM steps) ORDER BY id", (deployment.operation_id,))
    report = EmergencyReport(gate=gate, target_id=deployment.plan.binding.target_id, generation=deployment.plan.generation,
        original_plan_digest=deployment.plan_digest, original_status=status, closed_grant_ids=tuple(r[0] for r in unused),
        plan=plan, plan_digest=delivery_digest(plan), outcome=outcome, state=state, observed_at=datetime.now(UTC))
    ledger.db.execute("UPDATE emergency_sessions SET report=? WHERE id=?", (report.model_dump_json(), gate.maintenance_id))
    return report


def _handback(backend, deployment, report, decision, digest, authority):
    from . import recovery

    ledger, gate = backend.ledger, report.gate
    if (digest != delivery_digest(decision) or report.outcome != "succeeded"
            or decision.maintenance_id != gate.maintenance_id or decision.resource_scope != gate.resource_scope
            or decision.expected_generation != report.generation + 1
            or decision.environment_revision != report.state.environment_revision + 1
            or decision.recovery_result_digest != delivery_digest(report)):
        raise RemoteError("emergency_handback_mismatch")
    current, _ = recovery._live(backend, deployment, report.plan.service)
    if current != report.state:
        raise RemoteError("remote_actual_state_drift")
    local = EngineeringRef(kind="approval", object_id="local-" + uuid4().hex, revision=str(authority.profile.revision),
        authority=gate.local_admin_identity, digest=decision.recovery_result_digest, digest_algorithm="sha256")
    handback = MaintenanceHandback(**decision.model_dump(exclude={"environment_revision"}),
        local_admin_confirmation_ref=local)
    updated = current.model_copy(update={"environment_revision": decision.environment_revision})
    with ledger.transaction():
        receipt = EmergencyReceipt(handback=handback, environment_revision=decision.environment_revision,
            unlocked_at=authority.check())
        changed = ledger.db.execute("UPDATE emergency_sessions SET receipt=?,handback_approval=? "
            "WHERE id=? AND receipt IS NULL AND report=?", (receipt.model_dump_json(), authority.proof,
                gate.maintenance_id, report.model_dump_json()))
        if not changed.rowcount:
            raise RemoteError("emergency_handback_mismatch")
        ledger.db.execute("INSERT INTO environments VALUES (?,?) ON CONFLICT(binding) DO UPDATE SET value=excluded.value",
            (gate.resource_scope[0], updated.model_dump_json()))
        ledger.db.execute("UPDATE operations SET status='closed_retained' WHERE id=? AND status='stopped'",
            (gate.original_operation_id,))
    return receipt


def dispatch(backend, registration, request, authority):
    ledger, channel = backend.ledger, backend.channel
    if request.command == "lock":
        gate = emergency_ledger.lock(ledger, registration, request.operation_id, authority)
        return {"gate": gate.model_dump(mode="json")}
    row = ledger.db.execute("SELECT * FROM emergency_sessions WHERE id=?", (request.maintenance_id,)).fetchone()
    if not row:
        raise RemoteError("emergency_maintenance_not_found")
    gate = MaintenanceGate.model_validate_json(row["gate"])
    profile = authority.profile
    if (gate.profile_id != profile.profile_id or gate.profile_revision > profile.revision
            or gate.local_admin_identity != profile.local_admin_identity
            or gate.executor_instance != profile.executor_instance or not set(gate.resource_scope) <= set(profile.resource_scope)):
        raise RemoteError("emergency_scope_invalid")
    if request.command == "status":
        return {"gate": gate.model_dump(mode="json"), "intent_recorded": row["approval"] is not None,
            "report_recorded": row["report"] is not None, "unlocked": row["receipt"] is not None}
    if row["receipt"]:
        if request.command != "report":
            raise RemoteError("emergency_already_unlocked")
        receipt = EmergencyReceipt.model_validate_json(row["receipt"])
        channel.emergency_receipt(receipt)
        return {"receipt": receipt.model_dump(mode="json")}
    if request.command in ("plan", "execute"):
        with emergency_ledger.stopped(ledger, gate) as (deployment, status):
            if row["approval"]:
                raise RemoteError("emergency_action_already_bound")
            if request.command == "plan":
                return _plan(backend, deployment, gate, request.recovery, authority)
            if not row["plan"] or gate.profile_revision != profile.revision:
                raise RemoteError("emergency_plan_required")
            return _execute(backend, deployment, status, gate, RecoveryPlan.model_validate_json(row["plan"]),
                request.confirm_digest, authority)
    if row["report"]:
        report = EmergencyReport.model_validate_json(row["report"])
    elif row["approval"] and request.command == "report":
        # 动作中断后可以补报现场，单凭容器正在运行无法证明上次请求已经结束。
        with emergency_ledger.stopped(ledger, gate) as (deployment, status):
            report = _record(ledger, deployment, status, gate, RecoveryPlan.model_validate_json(row["plan"]),
                "unknown", backend.observe(deployment))
    else:
        raise RemoteError("emergency_execution_unresolved")
    if request.command == "report":
        if report.outcome == "succeeded":
            from . import recovery

            with emergency_ledger.stopped(ledger, gate) as (deployment, _):
                current, _ = recovery._live(backend, deployment, report.plan.service)
                if current != report.state:
                    raise RemoteError("remote_actual_state_drift")
        for result in ledger.results(gate.original_operation_id):
            channel.report(RemoteStepResult.model_validate(result))
        channel.emergency_report(report)
        return {"report": report.model_dump(mode="json"), "recovery_result_digest": delivery_digest(report)}
    decision = channel.emergency_decision(gate.maintenance_id)
    if request.command == "decision":
        return {"decision": decision.model_dump(mode="json"), "decision_digest": delivery_digest(decision)}
    with emergency_ledger.stopped(ledger, gate) as (deployment, _):
        receipt = _handback(backend, deployment, report, decision, request.confirm_digest, authority)
    channel.emergency_receipt(receipt)
    return {"receipt": receipt.model_dump(mode="json")}
