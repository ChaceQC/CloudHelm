"""仅在本轮改名便签升级时丢弃迁移响应，并临时移走入口标签。"""

from pathlib import Path
from time import sleep
from uuid import uuid4

from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.remote_store import step_results
from packages.contracts.p1.cancel_contracts import CancelDeploymentRequest
from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, REFERENCE_HEAD
from scripts.p4_integrated import TargetBackend, approve_observed
from scripts.p4_node_hub import wait_deployment


class UpgradeBackend(TargetBackend):
    def validate(self, deployment):
        super().validate(deployment)
        self.fault = deployment.plan.expected_state.database_revision == REFERENCE_HEAD

    def _migration_process(self, deployment, step, *, query_only):
        if self.fault:
            with Path("upgrade.calls").open("a", encoding="utf-8") as trace:
                print("query" if query_only else "execute", deployment.operation_id, file=trace)
        return super()._migration_process(deployment, step, query_only=query_only)


def recover(hub, delivery, binding, config, plan, operation):
    actor, project = hub.actor, binding.project_id
    for _ in range(300):
        view = delivery.deployment_by_operation(actor, project, operation)
        if view.status == "partially_applied":
            break
        assert view.status in {"awaiting_remote_agent", "execution_registered"}, view.status
        sleep(1)
    else:
        raise AssertionError("partial_update_timeout")
    with hub.api.control.connect() as conn:
        facts = step_results(conn, operation)
    assert facts["service_update"].status == "failed_known" and "health_verify" not in facts
    state = facts["service_update"].state
    assert state.release_id is None
    if "database_migrate" in plan.step_inputs:
        migration = facts["database_migrate"]
        assert migration.status == "succeeded" and migration.database_operation_id == operation
        assert migration.database_input_digest == plan.steps[2].input_digest
        assert set(migration.database_postchecks) == {"schema_integrity", "data_integrity", "application_probe"}
        assert state.database_revision == NOTES_TITLE_HEAD
        assert set(state.services) == {"store", "api"} and state.services["api"].operation_id == operation
        print("按原操作核对迁移", operation, migration.database_input_digest, migration.database_postchecks)
        restart = ["web"]
    else:
        assert set(state.services) == {"api"} and state.services["api"].state == "stopped"
        assert facts["service_update"].reason_code == "remote_health_failed"
        restart = ["api", "web"]
    print("部分更新", operation, facts["service_update"].reason_code, sorted(state.services))
    result = cancel_deployment(delivery.engine, actor, project, operation,
        CancelDeploymentRequest(plan_digest=view.plan.digest, expected_control_revision=view.control_revision),
        idempotency_key=uuid4().hex)
    assert result.status == "cancel_requested"
    stopped = wait_deployment(delivery, actor, binding, operation, until="stopped")
    assert stopped.observed_state == state
    assert stopped.recovery_release_ids == (plan.release_id,)
    repair = approve_observed(delivery, actor, binding, config, plan.release_id, operation)
    recovered = delivery.deployment_by_operation(actor, project, repair).plan.value
    assert tuple(s.step_id for s in recovered.steps) == ("service_update", "health_verify")
    assert recovered.step_inputs["service_update"]["downtime_services"] == restart
    print("恢复计划", recovered.plan_id, "需更新", restart)
    return repair
