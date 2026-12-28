"""双环境预授权自动部署验证。在临时 PostgreSQL 和 DBOS 中验证双环境部署、空目标和撤销。

沿用通用 Compose 发布夹具，替代上游构建验收、外部 HTTPS 和归档检查。
节点通过 Hub 的真实领取、许可和上报入口交互，模拟制品准备结果，不启动 Docker。
"""

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
import os
import secrets
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from dbos import DBOS
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.delivery.autopilot import enqueue_autopilot
from modules.delivery.deployment_application import DeliveryApplication
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_revisions
from modules.delivery.preauthorization import covers_plan
from packages.contracts.common.primitives import delivery_digest
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_tables import remote_grants
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.queries.application import QueryApplication
from modules.queries.delivery_progress import _summary
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.sync.tables import event_log
from modules.workflow.tables import workflow_bindings
from packages.contracts.deployments.preauthorization import (
    EnvironmentAuthorization,
    EnvironmentScope,
    SetEnvironmentAuthorization,
)
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import EnvironmentState, ReleaseManifest, TargetRegistration
from packages.contracts.deployments.requests import CheckDeploymentPlanRequest, CreateEnvironmentRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.nodes.remote_channel import RemotePoll, RemoteStepResult
from packages.contracts.projects.descriptor import parse_project_descriptor_bytes
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.queries.delivery_progress import DeliveryProgress
from tests.fixtures.task_project import PROJECT, task_project
from tests.e2e import universal_compose_release as compose_release
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.workspace import engineering

SITE_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=1024**3, pids=64)


@contextmanager
def _worker(fixture, hub):
    runtime = import_module("services.hub-worker.runtime")
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    agents = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    checks = (
        DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="离线通道"),
        DeploymentCheck(kind="archive", role="site", passed=True, code="deployment_archive_verified", detail="离线归档"),
    )
    with ExitStack() as stack:
        executor = stack.enter_context(engineering(hub))
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", return_value=checks))
        # 开发任务留在队列中，只消费自动部署准备和部署登记。
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=("autopilot", "control"), MAINTENANCE_SCHEDULES={}))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        runtime._start_dbos(tasks, system, fixture.baseline.installation_id, executor, agents,
                            experimental_parallel_models=False)
        yield


def _result(hub, workflow_id):
    handle = hub.client.retrieve_workflow(workflow_id)
    until = time.monotonic() + 30
    while (status := handle.get_status().status) in {"ENQUEUED", "PENDING"}:
        assert time.monotonic() < until, (workflow_id, status)
        time.sleep(0.1)
    return handle.get_result()


def _prepare(hub, delivery_id, tag, *, images=None):
    repo = hub.directory / "static-site"
    with UnitOfWork(hub.api.normal) as uow:
        record = uow.connection.execute(select(project_deliveries).where(
            project_deliveries.c.delivery_id == delivery_id,
        )).one()
        release = compose_release._seed_release(
            uow, project_id=PROJECT, actor=hub.actor, command_id=record.command_id,
            compose_source=(repo / "compose.yaml").read_text(encoding="utf-8"),
            descriptor=parse_project_descriptor_bytes((repo / "cloudhelm.project.json").read_bytes()),
            role_images=images or {"site": ("site", "sha256:" + "1" * 64)}, release_tag=tag, with_migrations=False,
            repository_id=record.source_id, source_revision_id=record.source_revision_id,
            source_commit=record.source_commit, delivery_id=delivery_id,
        )
        uow.connection.execute(update(project_deliveries).where(
            project_deliveries.c.delivery_id == delivery_id,
        ).values(release_id=release.release_id))
        workflow_id = enqueue_autopilot(uow, hub.client, "release.prepare_deployments", release.release_id,
                                        record.command_id, "auto-prepare-deployments-" + release.release_id)
    result = _result(hub, workflow_id)
    return release.release_id, (result["state"], result["reason_code"])


def _environment(hub, app, remote, name):
    target = TargetRegistration(
        physical_host_id=f"host-{name}",
        target_id=f"target-{name}", installation_id=f"inst-{name}-{secrets.token_hex(8)}", executor_instance=f"exec-{name}",
        generation=1, docker_identity_kind="oci_config", supported_steps=SUPPORTED_STEPS,
        capacity=ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=2 * 1024**3, pids=128),
    )
    hub.register_target_hosts(target)
    token = "chra1_" + secrets.token_urlsafe(32)
    with UnitOfWork(hub.api.normal) as uow:
        producer = SimpleNamespace(read_registration=lambda: target)
        register_target(uow, PROJECT, collect_target_registration(producer), allow_api_bootstrap=True)
        enroll_remote(uow, credential_id=f"cred-{name}", project_id=PROJECT, target_id=target.target_id,
                      installation_id=target.installation_id, token=SecretStr(token),
                      expires_at=datetime.now(UTC) + timedelta(hours=1), allow_api_bootstrap=True)
    request = CreateEnvironmentRequest(environment_id=name, target_id=target.target_id,
                                       installation_id=target.installation_id)
    binding_id = app.command(hub.actor, PROJECT, request, idempotency_key=name).body.object_id
    compose_release._observe_and_send(remote, token, target, binding_id, EnvironmentState(environment_revision=0))
    return binding_id, target, token


def _plans(hub, app, delivery_id, tag, grant, production, *, images=None):
    release_id, outcome = _prepare(hub, delivery_id, tag, images=images)
    assert outcome == ("waiting_external", "deployment_queued"), outcome
    views = [item for item in app.list_deployments(hub.actor, PROJECT).items if item.plan.value.release_id == release_id]
    assert len(views) == 1 and views[0].latest_readiness.ready
    approved = views[0]
    assert approved.plan.value.binding.binding_id == grant.binding_id
    assert approved.status == "awaiting_remote_agent" and approved.approval.plan_digest == approved.plan.digest
    assert approved.approval.preauthorization_revision == grant.revision
    assert approved.approval.approver_user_id == grant.updated_by
    with hub.api.normal.connect() as db:
        workflow = db.scalars(select(workflow_bindings.c.workflow_id).where(
            workflow_bindings.c.business_kind == "deployment",
            workflow_bindings.c.business_id.in_([v.plan.object_id for v in views]),
        )).one()
        assert db.scalars(select(event_log.c.aggregate_id).where(
            event_log.c.event_type == "delivery.approved",
            event_log.c.aggregate_id.in_([v.plan.object_id for v in views]),
        )).one() == approved.plan.object_id
    staged = _result(hub, workflow)
    assert staged["operation_id"] == approved.operation_id and staged["blocking_code"] == "remote_agent_claim_pending"
    return approved


def _check(hub, app, remote, api, empty, delivery_id, scope, staging, production):
    binding_id, target, token = staging
    other_id, other, other_token = production
    poll = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
    other_poll = RemotePoll(executor_instance=other.executor_instance, generation=other.generation)

    def change(revision, value):
        request = SetEnvironmentAuthorization(expected_revision=revision, scope=value)
        path = f"/api/projects/{PROJECT}/environments/{binding_id}/preauthorization"
        result = api.post(path, json=request.model_dump(mode="json"), headers={"Idempotency-Key": f"auth-{revision}"})
        assert result.status_code == 200, result.status_code
        assert api.get(path).json() == result.json()
        return EnvironmentAuthorization.model_validate(result.json())

    def progress(key):
        response = api.get(f"/api/projects/{PROJECT}/deliveries/{key}")
        assert response.status_code == 200, response.status_code
        return DeliveryProgress.model_validate(response.json())

    grant = change(0, scope.model_copy(update={"target_branch": "refs/heads/dev"}))
    assert progress(delivery_id).current.kind == "task"
    _, outcome = _prepare(hub, empty, "empty")
    assert outcome == ("completed", "release_without_deployment_targets"), outcome
    assert not app.list_deployments(hub.actor, PROJECT).items
    original = progress(empty)
    assert not original.binding_ids and not original.deployments and not original.policy.auto_deploy
    print("提交时未选部署目标，后续设置了两个默认环境和预授权也没有生成部署计划。")

    check_first_quota(hub, app, delivery_id, staging, production)
    _, outcome = _prepare(hub, delivery_id, "other-branch")
    assert outcome == ("waiting_user", "deployment_manual_approval_required")
    pending = progress(delivery_id).deployments
    assert len(pending) == 2 and pending[0].state == "approval_pending" and not pending[0].operation_id
    assert pending[1].state is None and not pending[1].plan_id and not pending[1].operation_id
    assert remote.poll(SecretStr(token), poll).status == remote.poll(SecretStr(other_token), other_poll).status == "idle"
    print("预授权只允许 dev，交付目标为 main 时首环境停在待审批，后续环境未提前启动。")

    # 用刚核对的计划限定运行配置。替换镜像可以自动部署，改动探针命令需要重新审批。
    scope = scope.model_copy(update={"configuration_plan_id": pending[0].plan_id})
    grant = change(grant.revision, scope)
    assert grant == change(grant.revision - 1, scope)
    approved = _plans(hub, app, delivery_id, "before-claim", grant, other_id)
    with hub.api.normal.connect() as db:
        plan = approved.plan.value
        manifest = read_object(db, PROJECT, "release", plan.release_id).value
        changed = plan.model_copy(deep=True)
        changed.step_inputs["health_verify"]["probes"] = [{"service": "site", "kind": "exec", "command": ["true"]}]
        assert covers_plan(db, grant, plan, manifest, datetime.now(UTC))
        assert not covers_plan(db, grant, changed, manifest, datetime.now(UTC))
    view = progress(delivery_id)
    assert view.release_id == approved.plan.value.release_id and view.build_operation_id
    assert view.target_branch == "refs/heads/main" and view.binding_ids == (binding_id, other_id)
    running, waiting = view.deployments
    assert running.state == "awaiting_remote_agent" and running.operation_id == approved.operation_id
    assert waiting.state is None and not waiting.plan_id and not waiting.operation_id
    # 这里只运行部署队列。用已完成的任务状态单独检查汇总，不改写测试库中的任务。
    done = SimpleNamespace(state="completed", task_id=view.task_id, release_id=view.release_id,
                           resolved_release_id=view.release_id)
    last, current, result = _summary(done, view.policy, None, None, None, view.deployments)
    assert last.kind == "deployment_plan" and current.object_id == approved.operation_id and result is None
    check = CheckDeploymentPlanRequest(plan_digest=approved.plan.digest)
    assert app.preflight(hub.actor, PROJECT, approved.plan.object_id, check).operation_id == approved.operation_id
    revoked = change(grant.revision, None)
    invalid = progress(delivery_id).deployments[0]
    assert invalid.state == "rejected" and invalid.reason_code == "deployment_policy_changed" and invalid.resume_by
    with TestCase().assertRaisesRegex(TaskBoundaryError, "^deployment_policy_changed$"):
        app.preflight(hub.actor, PROJECT, approved.plan.object_id, check)
    polled_revoked = remote.poll(SecretStr(token), poll)
    assert polled_revoked.kind == "waiting_authorization" and polled_revoked.status == "waiting_authorization"
    assert polled_revoked.code == "deployment_policy_changed"
    polled_other = remote.poll(SecretStr(other_token), other_poll)
    assert polled_other.kind == "idle" and polled_other.status == "idle"
    print("领取前撤销预授权，原计划无法再通过预检，两个节点都没有领到操作。")

    grant = change(revoked.revision, scope)
    approved = _plans(hub, app, delivery_id, "after-claim", grant, other_id)
    received = remote.poll(SecretStr(token), poll)
    assert received.kind == "deployment" and received.status == "ready"
    assert received.code == "original_operation" and received.deployment.operation_id == approved.operation_id
    plan = received.deployment.plan
    first, second = plan.steps[:2]
    assert first.step_id == "artifact_prepare"
    permit = compose_release._issue_permit(remote, token, target, received.deployment, first.step_id, plan.expected_state, [])
    assert permit.grant.binding.operation_id == approved.operation_id and permit.environment_revision == 1
    change(grant.revision, None)
    # 允许已获许可的步骤回报，后续步骤必须再次核对预授权。
    result = RemoteStepResult(
        operation_id=approved.operation_id, plan_digest=approved.plan.digest, step_id=first.step_id,
        input_digest=first.input_digest, grant_id=permit.grant.grant_id, executor_instance=target.executor_instance,
        generation=target.generation, status="succeeded", state=plan.expected_state, observed_at=datetime.now(UTC),
        evidence_digest=delivery_digest({"step": first.step_id, "op": approved.operation_id}),
    )
    assert remote.report(SecretStr(token), result)["status"] == "succeeded"
    with TestCase().assertRaisesRegex(TaskBoundaryError, "^deployment_cancel_requested$"):
        compose_release._issue_permit(remote, token, target, received.deployment, second.step_id, result.state, [result])
    stop_poll = remote.poll(SecretStr(token), poll)
    assert stop_poll.kind == "deployment" and stop_poll.status == "ready" and stop_poll.code == "stop_requested"
    other_idle = remote.poll(SecretStr(other_token), other_poll)
    assert other_idle.kind == "idle" and other_idle.status == "idle"
    assert progress(delivery_id).deployments[0].state == "cancel_requested"
    with hub.worker.normal.connect() as db:
        assert db.scalars(select(environment_revisions.c.binding_id)).one() == binding_id
        assert db.scalars(select(remote_grants.c.id)).one() == permit.grant.grant_id
        changes = db.scalars(select(event_log.c.event_type).where(
            event_log.c.aggregate_kind == "environment_authorization", event_log.c.aggregate_id == binding_id,
        ).order_by(event_log.c.aggregate_version)).all()
        assert changes == ["environment_authorization." + action for action in
                           ("created", "updated", "revoked", "created", "revoked")]
    print("同一 Release 仅预授权环境自动审批、入队并取得首步许可。撤销后拒绝下一步，另一环境始终等待审批。")


def _project(hub, *, default_resources=SITE_QUOTA, monitoring="disabled"):
    app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=None)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    with task_project(hub) as body:
        staging, production = (_environment(hub, app, remote, name) for name in ("staging", "production"))
        empty = create_project_task(hub.agents, hub.actor, PROJECT, body, "without-targets")
        bindings = (staging[0], production[0])
        settings = ProjectAutomationSettings(
            default_deployment_binding_ids=bindings,
            delivery_policy=DeliveryPolicy(
                target_branch="main", auto_deploy=True, default_resources=default_resources, monitoring=monitoring,
            ),
        )
        update = UpdateProjectAutomationRequest(expected_project_revision=body.expected_project_revision,
                                                automation=settings)
        changed = ProjectApplication(hub.api.normal).update_automation(
            hub.actor, PROJECT, update, idempotency_key="select-targets",
        )
        assert changed.status_code == 200, changed.body.code
        body = body.model_copy(update={"expected_project_revision": changed.body.project.revision})
        created = create_project_task(hub.agents, hub.actor, PROJECT, body, "deploy")
        assert create_project_task(hub.agents, hub.actor, PROJECT, body, "deploy") == created
        with hub.api.normal.connect() as db:
            records = dict(db.execute(select(project_deliveries.c.delivery_id, project_deliveries.c.binding_ids)).all())
        assert records == {empty.delivery_id: [], created.delivery_id: list(bindings)}
        scope = EnvironmentScope(source_id=body.source_ref.object_id, target_branch="main", actions=("deploy",),
                                 resources=staging[1].capacity, migration="none",
                                 expires_at=datetime.now(UTC) + timedelta(hours=1))
    return app, remote, empty.delivery_id, created.delivery_id, scope, staging, production


def check_first_quota(hub, app, delivery_id, staging, production):
    release, outcome = _prepare(hub, delivery_id, "first-quota")
    assert outcome == ("waiting_user", "deployment_configuration_required"), outcome
    assert not app.list_deployments(hub.actor, PROJECT).items
    inbox = QueryApplication(hub.api.normal, "quota").inbox(hub.actor, PROJECT)
    assert len(inbox.config_needed) == 1 and inbox.config_needed[0].binding_id == staging[0]
    assert inbox.config_needed[0].missing_resources
    binding, target, _ = staging
    request = PrepareDeploymentRequest(release_id=release)
    missing = app.prepare_deployment(hub.actor, PROJECT, binding, request, idempotency_key="missing-quota").body
    assert missing.missing_resources and missing.resources is None and missing.available_capacity == target.capacity
    chosen = SITE_QUOTA.model_copy(update={"memory_mib": 192})
    planned = app.prepare_deployment(hub.actor, PROJECT, binding, request.model_copy(update={"resources": chosen}),
                                     idempotency_key="choose-quota").body
    assert planned.outcome == "planned" and planned.resources == chosen, planned.code
    with UnitOfWork(hub.api.control) as uow:
        project = get_project(uow, hub.actor, PROJECT)
    settings = project.automation
    policy = settings.delivery_policy.model_copy(update={"default_resources": SITE_QUOTA})
    changed = ProjectApplication(hub.api.normal).update_automation(hub.actor, PROJECT,
        UpdateProjectAutomationRequest(expected_project_revision=project.revision,
            automation=settings.model_copy(update={"delivery_policy": policy})), idempotency_key="default-quota")
    assert changed.status_code == 200
    envs = {item.object_id: item for item in app.list_environments(hub.actor, PROJECT).items}
    assert envs[binding].resources == chosen and envs[production[0]].resources == SITE_QUOTA
    assert envs[binding].available_capacity == target.capacity
    print("首次部署缺配额时两个环境均等待填写。一个环境手填 192 MiB，另一个采用项目默认的 256 MiB。")


def main():
    with TemporaryDirectory(prefix="ch-deploy-auth-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub:
            app, remote, empty, delivery_id, scope, staging, production = _project(hub, default_resources=None)
            server = import_module("services.hub-api.app").create_app()
            server.state.runtime = SimpleNamespace(
                pools=hub.api,
                sync_epoch="deploy-auth",
                queries=QueryApplication(hub.api.normal, "deploy-auth"),
                delivery=app,
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
                ),
            )
            auth = import_module("services.hub-api.auth")
            server.dependency_overrides[auth.control_actor] = server.dependency_overrides[auth.normal_actor] = lambda: hub.actor
            with _worker(source[0], hub), ExitStack() as stack:
                api_schema = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
                api = TestClient(server, headers={"X-CloudHelm-Api-Schema": api_schema})
                stack.callback(api.close)
                _check(hub, app, remote, api, empty, delivery_id, scope, staging, production)


if __name__ == "__main__":
    main()
