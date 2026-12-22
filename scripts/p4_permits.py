"""在临时 PostgreSQL 和 SQLite 上演练部分更新、停止、恢复审批、撤权和许可失效。"""

from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from importlib import import_module
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from database.connection import create_engine_from_settings
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.cancel_application import cancel_deployment, cancellation_status
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import environment_bindings, environment_revisions
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_http import create_app
from modules.delivery.remote_tables import remote_grants
from modules.identity.bootstrap import IdentityMaintenance
from packages.contracts.p0.permit_contracts import GRANT_LIFETIME_US, START_WINDOW_US
from packages.contracts.p1.cancel_contracts import CancelDeploymentRequest
from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CloseDeploymentRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest,
)
from packages.contracts.p1.identity_requests import RevokeSessionRequest
from scripts.p1.database_fixture import database_fixture
from scripts.p4_permits_fixture import CONFIG, PROJECT, RELEASE, TARGET, SimulatedBackend, enroll, new_session, release_inputs

runtime = import_module("services.remote-agent.runtime")
ledger = import_module("services.remote-agent.ledger")
channel = import_module("services.remote-agent.channel")
closeout = import_module("services.remote-agent.closeout")


def denied(code, call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except (TaskBoundaryError, ledger.RemoteError) as error:
        assert error.args == (code,), (code, type(error).__name__, error.args[0])
    else:
        raise AssertionError("应当拒绝 " + code)


class LocalChannel(channel.Channel):
    """用进程内 HTTP 传输，保留 Remote 客户端的请求和响应检查。"""

    def __init__(self, client, token, engine):
        self.client, self._token = client, token
        self.engine = engine
        self.requests = []
        self.revoke = None

    def permit(self, request):
        if request.step_id == "service_update" and request.predecessor_results_digest == delivery_digest([]):
            issue = super().permit
            denied("remote_plan_digest_mismatch", issue, request.model_copy(update={"plan_digest": delivery_digest("bad")}))
            denied("remote_previous_execution_unresolved", issue, request.model_copy(update={"step_id": "health_verify"}))
            denied("remote_intermediate_state_drift", issue,
                request.model_copy(update={"actual_state_digest": delivery_digest("bad")}))
            permit = issue(request)
            assert issue(request) == permit
            assert permit.environment_revision == permit.grant.binding.control_revision == 2
            with self.engine.connect() as connection:
                assert connection.scalar(select(environment_bindings.c.active_operation_id)) == request.operation_id
        else:
            permit = super().permit(request)
        self.requests.append(request)
        return permit

    def report(self, result):
        if result.step_id == "health_verify" and result.status == "succeeded":
            denied("remote_health_window_incomplete", super().report, result.model_copy(update={"health_samples": 1}))
            with self.engine.connect() as connection:
                assert connection.scalar(select(environment_bindings.c.active_operation_id)) == result.operation_id
        super().report(result)
        if result.status == "running" and result.step_id == "runtime_input_check" and self.revoke:
            self.revoke()
            self.revoke = None

    def stop(self, receipt):
        unexpected = receipt.model_copy(update={"result_digests": {}})
        denied("remote_stop_unconfirmed", super().stop, unexpected)
        super().stop(receipt)
        super().stop(receipt)
        denied("remote_message_identity_conflict", super().stop, unexpected)
        self.receipt = receipt


def check_hub_time(delivery, actor, agent):
    observed = delivery.list_environments(actor, PROJECT).items[0].observation
    # 两端校时后仍有微小偏差时，首次接收时间决定时效，重发不延长有效期。
    ahead = observed.model_copy(update={"observation_id": uuid4().hex,
        "observed_at": datetime.now(UTC) + timedelta(seconds=1)})
    agent.channel.observe(ahead)
    current = delivery.list_environments(actor, PROJECT).items[0]
    assert current.reported_recently and current.observation.observation_id == ahead.observation_id
    assert current.observation.observed_at < ahead.observed_at
    agent.channel.observe(ahead)
    assert delivery.list_environments(actor, PROJECT).items[0].observation == current.observation
    for offset in (-61, 10):
        stale = observed.model_copy(update={"observation_id": uuid4().hex,
            "observed_at": datetime.now(UTC) + timedelta(seconds=offset)})
        denied("remote_observation_stale", agent.channel.observe, stale)


def check(delivery, actor, agent, maintenance):
    def command(request, target=None, *, rejected=None):
        response = delivery.command(actor, PROJECT, request, idempotency_key=uuid4().hex, target_id=target)
        if rejected:
            assert response.body.outcome == "rejected" and response.body.code == rejected, response.body.code
        else:
            assert response.status_code in (200, 201), response.body.code
        return response.body

    def plan(recovery_of=None, **kwargs):
        state = agent.backend.state
        return command(CreateDeploymentPlanRequest(release_id=release, recovery_of=recovery_of,
            config_revision_id=CONFIG.config_revision_id, expected_environment_revision=state.environment_revision,
            expected_state_digest=delivery_digest(state), start_before=datetime.now(UTC) + timedelta(hours=1)),
            binding, **kwargs)

    def approval(value):
        return command(ApproveDeploymentPlanRequest(plan_digest=value.digest,
            expires_at=datetime.now(UTC) + timedelta(minutes=30)), value.object_id).operation_id

    def view(value):
        return delivery.deployment(actor, PROJECT, value.object_id)

    release = command(RELEASE).object_id
    binding = command(CreateEnvironmentRequest(environment_id="p4-env", target_id=TARGET.target_id,
        installation_id=TARGET.installation_id)).object_id
    command(CreateEnvironmentConfigRequest(release_id=release, expected_config_revision=0,
        configuration=CONFIG, resources=TARGET.capacity), binding)
    assert agent.run_once() == "no_pending_plan"
    check_hub_time(delivery, actor, agent)
    initial = plan()
    original = approval(initial)
    assert agent.run_once() == "needs_reconciliation"
    assert agent.run_once() == "remote_original_execution_needs_reconciliation"
    failed = view(initial)
    assert failed.status == "partially_applied" and failed.execution_revision == 1
    assert failed.step_progress[-2].status == "failed_known" and failed.step_progress[-1].status == "not_started"
    print("服务更新部分失败，已发放 4 个许可，未执行健康检查", original)

    stop(delivery, actor, agent, initial, original, plan)
    assert view(initial).recovery_release_ids == (release,)
    recovery = plan(original)
    pending = view(recovery)
    assert pending.status == "approval_pending" and agent.run_once() == "no_pending_plan"
    assert [step.kind for step in pending.plan.value.steps] == ["approved_compensation", "health_verify"]
    assert pending.plan.value.step_inputs["service_update"]["downtime_services"] == ["frontend"]
    command(ApproveDeploymentPlanRequest(plan_digest=initial.digest, expires_at=datetime.now(UTC) + timedelta(minutes=30)),
        recovery.object_id, rejected="deployment_approval_digest_mismatch")
    repaired = approval(recovery)
    verify_recovery(agent, delivery, binding, original, repaired)
    assert view(recovery).status == "succeeded" and view(initial).step_progress == failed.step_progress
    assert not view(initial).recovery_release_ids
    actor = revoke_during_execution(agent, maintenance, actor, delivery, approval(plan()))
    retained = agent.ledger.db.execute("SELECT value FROM environments WHERE binding=?", (binding,)).fetchone()
    agent.backend.state = EnvironmentState.model_validate_json(retained[0])
    assert agent.run_once() == "no_pending_plan"
    check_permit_windows(agent, approval(plan()))


def stop(delivery, actor, agent, initial, original, plan):
    args = (delivery.engine, actor, PROJECT, original)
    request = CancelDeploymentRequest(plan_digest=initial.digest, expected_control_revision=1)
    denied("deployment_control_revision_conflict", cancel_deployment, *args,
        request.model_copy(update={"expected_control_revision": 0}), idempotency_key="stale")
    result = cancel_deployment(*args, request, idempotency_key="cancel")
    assert result.status == "cancel_requested" and result.control_revision == 2
    assert cancel_deployment(*args, request, idempotency_key="cancel") == result
    plan(original, rejected="deployment_recovery_unconfirmed")
    denied("deployment_cancel_requested", agent.channel.permit, agent.channel.requests[0])
    assert agent.run_once() == "stopped"
    assert len(agent.channel.receipt.result_digests) == 4
    assert delivery.deployment(actor, PROJECT, initial.object_id).cancellation_status == "stopped"
    assert agent.ledger.db.execute("SELECT status FROM operations WHERE id=?", (original,)).fetchone()[0] == "stopped"
    denied("remote_closeout_scope_invalid", closeout.closeout, agent.ledger, TARGET, original, {})
    with delivery.engine.connect() as connection:
        assert connection.execute(select(environment_bindings.c.active_operation_id)).scalar_one() == original
    print("停止前拒绝恢复，核对原操作 4 个结果后继续保留环境占用")


def verify_recovery(agent, delivery, binding, original, repaired):
    remote = agent.channel
    assert agent.run_once() == "succeeded"
    assert agent.run_once() == "no_pending_plan"
    assert agent.backend.executed == ["artifact_prepare", "runtime_input_check", "database_migrate", "service_update",
        "approved_compensation", "health_verify"]
    assert [(request.operation_id, request.step_id) for request in remote.requests[4:]] == [
        (repaired, "service_update"), (repaired, "health_verify")]
    assert agent.backend.state.services["backend"].operation_id == original
    assert agent.backend.state.services["frontend"].operation_id == repaired
    assert dict(agent.ledger.db.execute("SELECT id,status FROM operations")) == {
        original: "closed_retained", repaired: "succeeded"}
    denied("deployment_cancel_requested", remote.permit, remote.requests[0])
    denied("remote_operation_sealed", agent.ledger.intent, original, "health_verify", "invalid", "invalid")
    channel.Channel.stop(remote, remote.receipt)
    with delivery.engine.connect() as connection:
        assert connection.execute(select(environment_bindings.c.binding_id, environment_bindings.c.environment_revision,
            environment_bindings.c.active_operation_id)).one() == (binding, 2, None)
        assert dict(connection.execute(select(environment_revisions.c.operation_id,
            environment_revisions.c.environment_revision)).all()) == {original: 1, repaired: 2}
        assert set(connection.scalars(select(remote_grants.c.id))) == {
            row[0] for row in agent.ledger.db.execute("SELECT grant_id FROM steps")}
    print("恢复经重新审批，分两步取得许可，保留原失败记录，环境修订升至 2 并解除占用", repaired)


def revoke_during_execution(agent, maintenance, actor, delivery, operation):
    remote, issue = agent.channel, agent.channel.permit
    lost = None

    def lose_response(request):
        nonlocal lost
        lost = issue(request)
        raise channel.RemoteChannelError("remote_connection_unavailable")

    with patch.object(remote, "permit", side_effect=lose_response):
        denied("remote_connection_unavailable", agent.run_once)
    assert lost.grant.binding.operation_id == operation and lost.grant.binding.step_id == "artifact_prepare"
    assert agent.ledger.db.execute("SELECT id FROM grants WHERE operation=?", (operation,)).fetchone() is None
    with patch.object(agent, "_unaccepted_grants", {}):
        denied("remote_old_start_path_not_closed", agent.run_once)
    with patch.object(remote, "permit", return_value=lost):
        denied("remote_grant_binding_invalid", agent.run_once)
    assert agent.ledger.step(operation, "artifact_prepare") is None

    agent.channel.revoke = lambda: maintenance.revoke_session(RevokeSessionRequest(session_id=actor.session_id))
    denied("deployment_approval_credential_not_current", agent.run_once)
    assert remote.requests[-2].closed_unstarted_grants == (lost.grant.grant_id,)
    assert agent.ledger.step(operation, "artifact_prepare")["grant_id"] != lost.grant.grant_id
    assert agent.run_once() == "stopped"
    assert remote.receipt.closed_grant_ids == (lost.grant.grant_id,)
    print("签发后丢失响应，拒绝缺少请求记录的重试和迟到的许可，原步骤取得新许可后启动")
    assert agent.run_once() == "no_pending_plan"
    assert agent.ledger.step(operation, "runtime_input_check")["status"] == "succeeded"
    assert agent.ledger.step(operation, "database_migrate") is None
    with delivery.engine.connect() as connection:
        assert cancellation_status(connection, operation) == "stopped"
        assert connection.scalar(select(environment_bindings.c.active_operation_id)) == operation
    print("参数检查中撤销审批会话，仍可上报结果，拒发迁移许可，确认停止后待清理", operation)

    config = {"resources": {"closeout_docker_root": "fixture", "closeout_daemon_unit": "fixture"},
        "docker_socket": "fixture", "secret_files": {}}
    with (patch.object(closeout, "Docker"), patch.object(closeout, "Resources"),
          patch.object(closeout, "Backend", return_value=agent.backend),
          patch.object(closeout.closeout_facts, "collect_upgrade", return_value={"source": "fixture"})):
        receipt = closeout.closeout(agent.ledger, TARGET, operation, config)
    assert receipt.stopped_before_migration and receipt.scope == "upgrade_before_runtime"
    assert receipt.started_step_ids == ("artifact_prepare", "runtime_input_check")
    assert receipt.retained_state_digest == delivery_digest(agent.backend.state)
    agent.channel.closeout(receipt)
    agent.channel.closeout(receipt)
    operator = new_session(maintenance, agent.ledger.directory.parent / "operator-session")
    pending = delivery.deployment_by_operation(operator, PROJECT, operation)
    assert pending.status == "closeout_pending" and pending.closeout_receipt == receipt
    assert delivery.query(operator, PROJECT, "environment", receipt.binding_id).active_operation_id == operation
    result = delivery.command(operator, PROJECT, CloseDeploymentRequest(plan_digest=receipt.plan_digest,
        receipt_digest=delivery_digest(receipt)), idempotency_key="confirm", target_id=pending.plan.object_id)
    assert result.body.outcome == "closed", result.body.code
    assert delivery.deployment_by_operation(operator, PROJECT, operation).status == "closed_retained"
    with delivery.engine.connect() as connection:
        columns = environment_bindings.c
        assert connection.execute(select(columns.active_operation_id, columns.environment_revision, columns.release_id,
            columns.config_revision_id)).one() == (None, 3, agent.backend.state.release_id, CONFIG.config_revision_id)
    denied("deployment_operation_closed", agent.channel.permit, agent.channel.requests[-1])
    print("Hub 收到原操作清理结果，保留旧服务，换有效会话确认后解除占用")
    return operator


def check_permit_windows(agent, operation):
    remote, local = agent.channel, agent.ledger
    executed = agent.backend.executed.copy()
    stream, accept = remote.client.stream, local.accept
    expired = {}

    def disconnect(endpoint):
        def send(method, url, **kwargs):
            if url == "/remote/v1/" + endpoint:
                raise httpx.ConnectError("offline")
            return stream(method, url, **kwargs)

        with patch.object(remote.client, "stream", side_effect=send):
            denied("remote_connection_unavailable", agent.run_once)

    disconnect("permits")
    assert local.step(operation, "artifact_prepare") is None
    with remote.engine.connect() as connection:
        assert connection.scalar(select(remote_grants.c.id).where(remote_grants.c.operation_id == operation)) is None

    def change_time_after_acceptance(op, step, acceptance):
        accept(op, step, acceptance)
        expired[acceptance.grant.grant_id] = acceptance
        clock = faults.enter_context(patch("modules.delivery.permit_clock.time"))
        clock.clock_gettime_ns.return_value = (acceptance.first_accepted_mono_us + offset) * 1000

    for offset, reason in ((START_WINDOW_US, "FIRST_ACCEPTANCE_WINDOW"), (GRANT_LIFETIME_US, "GRANT_TIME_WINDOW"),
                           (-1, "clock_continuity_lost")):
        with (ExitStack() as faults, patch.object(local, "accept", side_effect=change_time_after_acceptance),
              TestCase().assertRaisesRegex(ValueError, f"^{reason}$")):
            agent.run_once()
        assert local.step(operation, "artifact_prepare") is None
        if offset < 0:
            with TestCase().assertRaisesRegex(ValueError, "^clock_continuity_lost$"):
                agent.clock.now()
        agent.clock = ExecutorClock()
        print("许可已接受，启动前拒绝执行", reason, "时间偏移（微秒）", offset)

    # 写入启动意图后，第一次上报和随后的核对上报都断线。重连只查原步骤。
    disconnect("results")
    intent = local.step(operation, "artifact_prepare")
    assert intent["status"] == "unknown" and intent["grant_id"] not in expired
    assert len(expired) == 3 and set(remote.requests[-1].closed_unstarted_grants) == set(expired)
    for acceptance in expired.values():
        denied("remote_grant_closed_or_rebound", local.accept, operation, "artifact_prepare", acceptance)
    issued = len(remote.requests)
    assert agent.run_once() == "needs_reconciliation"
    assert agent.run_once() == "needs_reconciliation"
    assert len(remote.requests) == issued and agent.backend.executed == executed
    assert local.step(operation, "runtime_input_check") is None
    print("许可请求和启动上报分别断线，重连后只核对原步骤，未执行归档或后续步骤", operation)


def main():
    if not __debug__:
        raise RuntimeError("请启用 Python 断言")
    with database_fixture(port=55448) as fixture, ExitStack() as stack:
        engines = {}
        for role, purpose in (("migrator", "maintenance"), ("api", "normal"), ("worker", "control")):
            engines[role] = create_engine_from_settings(fixture.settings(role), purpose=purpose)
            stack.callback(engines[role].dispose)
        maintenance = IdentityMaintenance(engines["migrator"])
        actor, token = enroll(maintenance, fixture.runtime_dir)
        client = stack.enter_context(TestClient(create_app(RemoteApplication(engines["worker"]))))
        local = stack.enter_context(closing(ledger.Ledger(fixture.runtime_dir / "remote", TARGET.installation_id,
            initialize=True)))
        remote = LocalChannel(client, token, engines["api"])
        agent = runtime.Agent(local, remote, ExecutorClock(), SimulatedBackend(local), TARGET)
        queued = []
        delivery = DeliveryApplication(engines["api"], engines["api"],
            enqueue_deployment=lambda uow, **args: queued.append(args["operation_id"]))
        with release_inputs():
            check(delivery, actor, agent, maintenance)
        assert queued == [row[0] for row in local.db.execute("SELECT id FROM operations ORDER BY rowid")]
    print("许可演练通过，已清理临时库和账本", datetime.now(UTC).isoformat())


if __name__ == "__main__":
    main()
