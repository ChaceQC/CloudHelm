"""在本机演练已中断的部署。直接调用 Hub 登记事务，模拟 SSH 取得的新进程启动信息。"""

from unittest import TestCase
from uuid import uuid4

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.ssh_executor_switch import SwitchBlocked, require_idle_ledger
from modules.delivery.target_facts import (
    ExecutorReconcileSelection, ExecutorStartup, begin_target_executor_reconciliation,
    complete_target_executor_reconciliation, replay_target_executor_reconciliation,
)
from packages.contracts.p1.cancel_contracts import CancelDeploymentRequest


def restart(agent, delivery, actor, pending):
    operation = pending.operation_id
    project = pending.plan.value.project_id
    target = agent.registration
    selection = ExecutorReconcileSelection(installation_id=target.installation_id, generation=target.generation,
        host_key_sha256="local-drill", restart_service_if_stopped=True)
    # 模拟常驻进程重启。新实例不能按原计划继续领取步骤，只能核对这次操作。
    agent.backend.loopback.close()
    agent.registration = target.model_copy(update={"executor_instance": "remote-" + uuid4().hex})
    agent.clock = ExecutorClock()
    assert agent.run_once() == "remote_executor_stale"
    assert agent.reconcile(operation, maintenance=True) == "original_facts_reported_no_new_step"
    assert agent.ledger.step(operation, "health_verify") is None
    assert [s.status for s in delivery.deployment_by_operation(actor, project, operation).step_progress] == [
        "succeeded", "not_started"]
    cancelled = cancel_deployment(delivery.engine, actor, project, operation, CancelDeploymentRequest(
        plan_digest=pending.plan.digest, expected_control_revision=pending.control_revision), idempotency_key=uuid4().hex)
    assert cancelled.status == "cancel_requested"
    args = project, target.target_id, selection
    with TestCase().assertRaisesRegex(TaskBoundaryError, "target_executor_replacement_active_operation_pending"):
        with UnitOfWork(delivery.engine) as uow:
            begin_target_executor_reconciliation(uow.connection, *args)
    assert agent.reconcile(operation, maintenance=True) == "stopped"
    assert delivery.deployment_by_operation(actor, project, operation).cancellation_status == "stopped"
    listed = next(t for t in delivery.list_targets(actor, project).items if t.installation_id == target.installation_id)
    assert listed.active_operation_count == 0
    with UnitOfWork(delivery.engine) as uow:
        stopped = replay_target_executor_reconciliation(uow.connection, *args)
        assert stopped == (operation,)
        with TestCase().assertRaisesRegex(SwitchBlocked, "remote_executor_reconcile_ledger_busy"):
            require_idle_ledger(agent.ledger.directory, target.installation_id, ())
        require_idle_ledger(agent.ledger.directory, target.installation_id, stopped)
        intent, confirmed = begin_target_executor_reconciliation(uow.connection, *args)
        assert confirmed == stopped
    observed = ExecutorStartup(target_id=target.target_id, installation_id=target.installation_id,
        physical_host_id=target.physical_host_id, generation=intent.next_generation, executor_instance="remote-" + uuid4().hex)
    with UnitOfWork(delivery.engine) as uow:
        result = complete_target_executor_reconciliation(uow.connection, project, target.target_id, intent, observed)
        assert replay_target_executor_reconciliation(uow.connection, *args) == result
    assert not delivery.deployment_by_operation(actor, project, operation).recovery_release_ids
    agent.registration = target.model_copy(update=observed.model_dump())
    agent.clock = ExecutorClock()
    assert agent.run_once() == "no_pending_plan"
    assert delivery.deployment_by_operation(actor, project, operation).recovery_release_ids == (pending.plan.value.release_id,)
    print("已补报原结果，确认停止后重新登记，新实例核对现场通过", operation, result.generation, flush=True)
