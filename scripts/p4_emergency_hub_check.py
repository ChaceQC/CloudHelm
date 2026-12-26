"""用一次性 PostgreSQL、内存中的测试凭据和两套 HTTP 路由核对交还。"""

import secrets
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import insert, select

from database.commands import save_result
from database.connection import create_business_pools, create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.deployment_application import delivery_context
from modules.delivery.deployment_planning import check_baseline
from modules.delivery.deployment_store import lock_binding, write_object
from modules.delivery.deployment_tables import delivery_targets, environment_bindings, environment_revisions
from modules.delivery.permit_clock import ExecutorClock
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_http import create_app
from modules.delivery.remote_store import save_projection
from modules.delivery.remote_tables import remote_results
from modules.identity.authentication import _token_digest, authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import device_sessions
from modules.sync.tables import event_log
from packages.contracts.p0.emergency_contracts import MaintenanceGate, MaintenanceHandback
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.identity_contracts import CommandEnvelope
from packages.contracts.p1.emergency_contracts import EmergencyReceipt, EmergencyReport, RecoveryPlan
from packages.contracts.p1.identity_requests import CreateProjectRequest, CreateUserRequest
from packages.contracts.p1.remote_delivery import RemotePermitRequest, RemoteStepResult
from scripts.p1.database_fixture import database_fixture
from scripts.p1.target_fixture import register_target_pool
from scripts.p4_emergency_fixture import deployment, state_of, target

channel = import_module("services.remote-agent.channel")


class DrillChannel(channel.Channel):
    def __init__(self, application, token):
        self.client = TestClient(create_app(application))
        self._token = token


def seed(engine, owner, remote, old, current):
    identities = IdentityMaintenance(engine)
    identities.create_user(CreateUserRequest(user_id="drill-owner", display_name="演练管理员"))
    identities.create_project(CreateProjectRequest(project_id="drill-project", owner_user_id="drill-owner", name="演练"))
    binding, registration = current.plan.binding, target()
    expiry = datetime.now(UTC) + timedelta(minutes=15)
    with UnitOfWork(engine) as uow:
        db = uow.connection
        db.execute(insert(device_sessions).values(session_id="drill-session", user_id="drill-owner",
            token_digest=_token_digest(owner), expires_at=expiry))
        enroll_remote(uow, credential_id="drill-agent", project_id=binding.project_id, token=remote, expires_at=expiry,
            target_id=binding.target_id, installation_id=binding.installation_id)
        register_target_pool(uow, registration)
        db.execute(insert(delivery_targets).values(project_id=binding.project_id, target_id=binding.target_id,
            physical_host_id=registration.physical_host_id,
            installation_id=binding.installation_id, registration_json=registration.model_dump(mode="json"),
            digest=delivery_digest(registration)))
        context = delivery_context(uow, authenticate_current(uow, owner), binding.project_id, "deployment.approve")
        auth = context.authorization.envelope
        for number, item in enumerate((old, current), 1):
            plan = item.plan
            context.envelope = CommandEnvelope(command_id=plan.plan_id, idempotency_key=plan.plan_id,
                request_schema_revision="p1-deployment-approve-r1", caller=auth.caller, action=auth.action,
                scope=auth.scope, target=auth.target, expected_resource_revision=0, request_digest=item.plan_digest)
            save_result(db, context.envelope, item.approval, status_code=200, authorization=auth)
            write_object(context, "release", plan.release_id, item.manifest)
            write_object(context, "configuration", item.approval.config_revision_id, plan.configuration)
            write_object(context, "plan", plan.plan_id, plan)
            write_object(context, "approval", plan.plan_id, item.approval)
            for step in plan.steps:
                result = RemoteStepResult(operation_id=item.operation_id, plan_digest=item.plan_digest,
                    step_id=step.step_id, input_digest=step.input_digest, grant_id=f"grant-{number}-{step.step_id}",
                    executor_instance=registration.executor_instance, generation=1, status="succeeded",
                    state=state_of(item), evidence_digest=step.input_digest, observed_at=datetime.now(UTC))
                save_projection(db, remote_results, {"credential_id": "drill-agent"},
                    "result-" + delivery_digest(result)[7:], result, item.operation_id, step.step_id)
        db.execute(insert(environment_bindings).values(binding_id=binding.binding_id, project_id=binding.project_id,
            environment_id=binding.environment_id, value_json=binding.model_dump(mode="json"), digest=delivery_digest(binding),
            environment_revision=2, config_revision=1, release_id=current.plan.release_id,
            config_revision_id=current.approval.config_revision_id))
        for number, item in enumerate((old, current), 1):
            db.execute(insert(environment_revisions).values(binding_id=binding.binding_id, plan_id=item.plan.plan_id,
                environment_revision=number, operation_id=item.operation_id))


def recovery_report(old, current):
    binding, before = current.plan.binding, state_of(current)
    gate = MaintenanceGate(maintenance_id="exercise", installation_id=binding.installation_id,
        executor_instance=current.plan.executor_instance, profile_id="drill-profile", profile_revision=1,
        local_admin_identity="drill-local", resource_scope=(binding.binding_id, binding.installation_id),
        original_operation_id=current.operation_id, recovery_operation_id="drill-recovery")
    plan = RecoveryPlan(maintenance_id=gate.maintenance_id, binding_id=binding.binding_id,
        action="restore_compatible_artifact", service="frontend", source_operation_id=old.operation_id,
        source_plan_digest=old.plan_digest, original_operation_id=current.operation_id,
        original_plan_digest=current.plan_digest, recovery_operation_id=gate.recovery_operation_id,
        before=before, expires_at=datetime.now(UTC) + timedelta(minutes=5))
    mixed = before.model_copy(update={"release_id": None, "config_revision_id": None,
        "services": {**before.services, "frontend": state_of(old).services["frontend"]}})
    return EmergencyReport(gate=gate, target_id=binding.target_id, generation=1,
        original_plan_digest=current.plan_digest, original_status="succeeded", plan=plan,
        plan_digest=delivery_digest(plan), outcome="succeeded", state=mixed, observed_at=datetime.now(UTC))


def check_maintenance_lock(agent, report, generation):
    poll = agent.poll("drill-executor", generation)
    assert poll.status == "waiting_authorization" and poll.code == "target_executor_reconciliation_pending"
    mapping = ExecutorClock().sample(agent, "drill-executor", generation)
    permit = RemotePermitRequest(operation_id=report.gate.original_operation_id,
        plan_digest=report.original_plan_digest, step_id="artifact_prepare", mapping=mapping,
        predecessor_results_digest=delivery_digest([]), actual_state_digest=delivery_digest(report.state))
    try:
        agent.permit(permit)
        raise AssertionError("维护期间不能签发普通许可")
    except channel.RemoteChannelError as exc:
        assert exc.code == "remote_execution_gate_closed"
    return mapping.hub_incarnation


def prepare_receipt(api, agent, report):
    path = "/api/projects/drill-project/emergency-maintenance"
    agent.emergency_report(report)
    agent.emergency_report(report)
    entry = api.get(path).json()["items"][0]
    assert entry["status"] == "awaiting_hub" and entry["recovery_result_digest"] == delivery_digest(report)
    check_maintenance_lock(agent, report, 1)
    headers = {"Idempotency-Key": "drill-approval"}
    body = {"resource_scope": report.gate.resource_scope, "recovery_result_digest": delivery_digest(report)}
    url = path + "/exercise/approvals"
    wrong = {"Idempotency-Key": "wrong-scope"}
    assert api.post(url, headers=wrong, json={**body, "resource_scope": ["other"]}).status_code == 409
    assert api.post(url, headers=wrong, json=body).json()["code"] == "idempotency_digest_conflict"
    approved = api.post(url, headers=headers, json=body)
    assert approved.status_code == 200, approved.status_code
    assert api.post(url, headers=headers, json=body).json() == approved.json()
    decision = agent.emergency_decision("exercise")
    assert decision.model_dump(mode="json") == approved.json() and decision.expected_generation == 2
    assert agent.poll("drill-executor", 2).status == "waiting_authorization"
    local = EngineeringRef(kind="approval", object_id="drill-local-approval", authority="drill-local", revision="1",
        digest=delivery_digest(report), digest_algorithm="sha256")
    handback = MaintenanceHandback(**decision.model_dump(exclude={"environment_revision"}),
        local_admin_confirmation_ref=local)
    receipt = EmergencyReceipt(handback=handback, environment_revision=3, unlocked_at=datetime.now(UTC))
    try:
        agent.emergency_receipt(receipt.model_copy(update={"environment_revision": 4}))
        raise AssertionError("错误环境修订不能解锁")
    except channel.RemoteChannelError as exc:
        assert exc.code == "emergency_handback_mismatch"
    assert api.get(path + "/exercise").json()["status"] == "awaiting_local"
    return receipt


@contextmanager
def handback_drill(port):
    with database_fixture(port=port) as fixture, ExitStack() as stack:
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        stack.callback(admin.dispose)
        pools = create_business_pools(fixture.settings("api"))
        stack.callback(pools.dispose)
        worker = create_engine_from_settings(fixture.settings("worker"), purpose="control")
        stack.callback(worker.dispose)
        owner, remote = SecretStr("ch1_" + secrets.token_urlsafe(32)), SecretStr("chra1_" + secrets.token_urlsafe(32))
        old = deployment()
        current = deployment(2, state_of(old))
        seed(admin, owner, remote, old, current)
        report = recovery_report(old, current)
        app = FastAPI()
        app.include_router(import_module("services.hub-api.routes_delivery").router)
        import_module("services.hub-api.errors").install_error_handlers(app)
        app.state.runtime = SimpleNamespace(pools=pools, delivery=SimpleNamespace(control_engine=pools.control))
        api = stack.enter_context(TestClient(app, headers={"Authorization": "Bearer " + owner.get_secret_value()}))
        disabled = DrillChannel(RemoteApplication(worker), remote)
        stack.callback(disabled.close)
        try:
            disabled.emergency_report(report)
            raise AssertionError("生产入口应保持关闭")
        except channel.RemoteChannelError as exc:
            assert exc.code == "emergency_disabled"

        def open_channel():
            return closing(DrillChannel(RemoteApplication(worker, emergency_drill=True), remote))

        yield SimpleNamespace(project_name=fixture.project_name, api=api, control=pools.control,
            current=current, report=report, open_channel=open_channel)


def main():
    with handback_drill(55647) as hub, hub.open_channel() as agent:
        receipt = prepare_receipt(hub.api, agent, hub.report)
        agent.emergency_receipt(receipt)
        agent.emergency_receipt(receipt)
        assert hub.api.get("/api/projects/drill-project/emergency-maintenance/exercise").json()["status"] == "handed_back"
        assert agent.poll("drill-executor", 2).status == "idle"
        with hub.control.begin() as db:
            row, _ = lock_binding(db, "drill-project", "drill-binding")
            state = hub.report.state.model_copy(update={"environment_revision": 3})
            assert check_baseline(db, "drill-project", row, SimpleNamespace(state=state))[-1].revision == state.database_revision
            drift = state.model_copy(update={"services": state_of(hub.current).services})
            try:
                check_baseline(db, "drill-project", row, SimpleNamespace(state=drift))
                raise AssertionError("服务变化后不能沿用交还记录")
            except TaskBoundaryError as exc:
                assert exc.code == "replan_required"
            events = list(db.scalars(select(event_log.c.event_type).where(
                event_log.c.aggregate_kind == "maintenance").order_by(event_log.c.aggregate_version)))
            assert events == ["maintenance.reported", "maintenance.approved", "maintenance.unlocked"]
    print("隔离交还检查通过，环境修订 2 → 3，执行器版本 1 → 2，事件", *events)


if __name__ == "__main__":
    main()
