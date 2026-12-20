"""在 P4 还原库上等待 Windows 客户端批准恢复，再由本次演练的 Remote Agent 执行。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
import os
import socket
import subprocess
import sys
import time

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.delivery.cancel_application import cancel_deployment
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import deployment_approvals
from modules.execution.application import ResourceApplication
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import audit_records
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.p1.cancel_contracts import CancelDeploymentRequest
from packages.contracts.p1.delivery_requests import CreateDeploymentPlanRequest
from packages.contracts.p1.identity_requests import CreateUserRequest, GrantProjectRoleRequest, IssueSessionRequest
from scripts.p4_delivery_check import database_facts, request
from scripts.p4_integrated import deploy, environment, https
from scripts.stack_runtime_io import wait_http_health


@contextmanager
def desktop_api(directory, maintenance, details):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # 只向 API 传入本轮还原库和远端预检所需的设置，排除维护账号。
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUDHELM_")}
    for key in ("CLOUDHELM_REMOTE_PORT", "CLOUDHELM_REMOTE_CA_FILE", "CLOUDHELM_REMOTE_ARTIFACT_ROOT"):
        env[key] = os.environ[key]
    env.update(CLOUDHELM_STATE_ROOT=str(directory.parent / "recovered"),
               CLOUDHELM_API_DATABASE_URL="postgresql+psycopg://cloudhelm_api@/restored")
    command = [sys.executable, "-X", "utf8", "-B", "-m", "services.hub-api", "--dev-loopback-port", str(port)]
    ready = directory / "ready.json"
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            if not wait_http_health(url + "/health/live", timeout=60):
                raise RuntimeError("desktop_api_start_failed")
            for user in ("desktop", "owner"):
                maintenance.issue_session(IssueSessionRequest(user_id=user, lifetime_seconds=3600,
                    credential_file=str(directory / f"{user}.token")))
            ready.write_text(json.dumps(dict(url=url, **details), ensure_ascii=False), encoding="utf-8")
            print("桌面验收已就绪", ready, url, details, flush=True)
            yield ready
        finally:
            ready.unlink(missing_ok=True)
            process.terminate()
            process.wait(timeout=20)
            for user in ("desktop", "owner"):
                (directory / f"{user}.token").unlink(missing_ok=True)


def prepare_repair(agent, delivery, actor, binding, config, release_id):
    failed = deploy(agent, delivery, actor, binding, config, release_id, fault=True)
    agent.backend.fault = False
    project, operation = binding.project_id, failed.operation_id
    stop = CancelDeploymentRequest(plan_digest=failed.plan.digest, expected_control_revision=failed.control_revision)
    result = cancel_deployment(delivery.engine, actor, project, operation, stop, idempotency_key="desktop-stop")
    assert result.status == "cancel_requested" and agent.run_once() == "stopped"
    assert agent.run_once() == "no_pending_plan"
    current = delivery.deployment_by_operation(actor, project, operation)
    assert current.cancellation_status == "stopped" and release_id in current.recovery_release_ids
    plan = CreateDeploymentPlanRequest(release_id=release_id, recovery_of=operation,
        config_revision_id=config.config_revision_id, expected_environment_revision=current.environment_revision,
        expected_state_digest=current.observed_state_digest, start_before=datetime.now(UTC) + timedelta(hours=1))
    repair = delivery.command(actor, project, plan, target_id=binding.binding_id, idempotency_key="desktop-plan").body
    assert repair.outcome == "created", repair.code
    return current, repair.object_id


def verify_repair(engine, agent, result, original, facts):
    assert result.status == "succeeded" and result.approval.approver_user_id == "desktop"
    assert result.observed_state.release_id == original.plan.value.release_id
    assert result.observed_state.services["frontend"].operation_id == result.operation_id
    assert result.observed_state.services["backend"].operation_id == original.operation_id
    assert result.plan.value.step_inputs["service_update"]["downtime_services"] == ["frontend"]
    assert database_facts(agent.backend.docker, result.plan.value.binding.namespace) == facts
    assert request("/api/notes") == []
    with engine.connect() as db:
        audit, approvals = audit_records.c, deployment_approvals.c
        decision = db.execute(select(approvals.command_id, audit.decision_id, audit.subject_id, audit.role,
            audit.action, audit.outcome).select_from(deployment_approvals.join(audit_records))
            .where(approvals.plan_id == result.plan.object_id)).one()
        assert decision[2:] == ("desktop", "deployment_approver", "deployment.approve", "allowed")
    print("审批命令和审计记录", *decision, flush=True)
    print("前端补建成功，数据库修订、xmin 和索引 OID 未变", result.operation_id, *facts, flush=True)


def desktop(root, hub, engine, manifests, store):
    directory = root / "desktop"
    initial, migration, _ = manifests
    project, actor = initial.project_id, hub.actor
    maintenance = IdentityMaintenance(engine)
    maintenance.create_user(CreateUserRequest(user_id="desktop", display_name="桌面端受托审批"))
    with UnitOfWork(hub.api.control) as uow:
        view = get_project(uow, actor, project)
    grant = GrantProjectRoleRequest(expected_project_revision=view.revision,
        expected_permission_revision=view.permission_revision, user_id="desktop", role="deployment_approver",
        actions=("resource.read", "deployment.approve"))
    granted = ProjectApplication(hub.api.normal).grant_role(actor, project, grant, idempotency_key="desktop-role")
    assert granted.body.outcome == "role_granted", granted.body.code
    records = ResourceApplication(hub.api.normal, hub.api.control).list(actor, initial.task_id)
    volume, = [row for row in records if row.allocation.identity.reservation_id == "p4-volume"]
    assert volume.allocation.state == "released" and volume.receipt_state == "stopped" and volume.disk_reclaimed
    delivery = DeliveryApplication(hub.api.normal, hub.api.control,
                                   enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
    with (https(directory, hub.worker, store) as address,
          environment(directory / "target", address, engine, delivery, actor, migration) as (agent, binding, config)):
        original, plan = prepare_repair(agent, delivery, actor, binding, config, migration.release_id)
        facts = database_facts(agent.backend.docker, binding.namespace)
        details = dict(project_id=project, task_id=initial.task_id, reservation_id=volume.allocation.identity.reservation_id,
            original_plan_id=original.plan.object_id, original_operation_id=original.operation_id, plan_id=plan,
            release_id=migration.release_id, binding_id=binding.binding_id)
        with desktop_api(directory, maintenance, details) as ready:
            repaired = False
            deadline = time.monotonic() + 3300
            while ready.exists() and time.monotonic() < deadline:
                outcome = agent.run_once()
                assert outcome in ("no_pending_plan", "succeeded"), outcome
                if outcome == "succeeded":
                    assert agent.run_once() == "no_pending_plan"
                    verify_repair(engine, agent, delivery.deployment(actor, project, plan), original, facts)
                    repaired = True
                time.sleep(4)
            assert repaired, "desktop_repair_not_confirmed"
