"""DEV-05。临时 PostgreSQL 验证任务关闭条件，模拟 Worker 恢复时收到的原预留停止记录。"""

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dbos import DBOS
from sqlalchemy import insert, select

from database.uow import UnitOfWork
from modules.execution.operation_index import register_operation
from modules.integration.check_execution import maintain_verification_cleanup
from modules.integration.product_checks import record_check
from modules.projects.deployment_adoption import create_project_task
from modules.sandboxes.preview_access import PreviewAccessApplication
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents
from modules.sandboxes.preview_environments import PreviewEnvironmentApplication
from modules.workflow.engineering_enqueuers import preview_environment_enqueuer
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import CONTROL_WORKFLOW
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.preview_contracts import PreviewBinding, PreviewProxyIdentity
from packages.contracts.p1.task_requests import CancelTaskRequest, CompleteTaskRequest
from packages.contracts.p1.workspace_requests import CreateWorkspaceRequest, MaterializeWorkspaceRequest
from packages.contracts.p2.previews import PreviewAuthorizationRecord, PreviewEnvironmentRecord
from packages.contracts.p2.product_checks import FinalCheckRequest, ProductCheck
from scripts.backend_refactor.task_fixture import PROJECT, task_project
from scripts.p4_sessions_fixture import guard, isolated_hub, services
from scripts.p4_sessions_workspace import edit, engineering, execute, status, workspace_guard


def stop_preview(hub, task, workspace_id="workspace-test"):
    now = datetime.now(UTC)
    refs = dict(revision="1", digest="sha256:" + "1" * 64, digest_algorithm="sha256")
    scope = dict(project_id=PROJECT, purpose="development", workspace_id=workspace_id,
                 environment_ref=EngineeringRef(kind="environment", object_id="environment-test", **refs),
                 policy_ref=EngineeringRef(kind="policy", object_id="policy-test", **refs))
    env = PreviewEnvironmentRecord(
        **scope, environment_id="dev-preview-test", task_id=task.task_id, state="preparing",
        revision=1, expires_at=now + timedelta(hours=1), resource_reservation_id="borrowed",
        preview_mode="web_http", entry_service="web",
    )
    proxies = tuple(PreviewProxyIdentity(proxy_id=name, boot_id="boot") for name in ("proxy-a", "proxy-b"))
    grant = PreviewAuthorizationRecord(
        command_id=task.command_id, environment_id=env.environment_id, environment_revision=env.revision,
        binding=PreviewBinding(**scope, authorization_id="grant", authorization_revision=1, subject_id="owner"),
        control_revision=task.control_revision, input_validity_revision=task.input_validity_revision,
        issued_at=now, ticket_expires_at=now + timedelta(seconds=30), expires_at=env.expires_at, required_proxies=proxies,
    )
    app = PreviewEnvironmentApplication(hub.worker.normal, hub.worker.control,
        enqueue=preview_environment_enqueuer(hub.client), load_installation=False)
    with UnitOfWork(hub.worker.normal) as uow:
        uow.connection.execute(insert(preview_environments).values(
            environment_id=env.environment_id, task_id=env.task_id, project_id=PROJECT,
            state=env.state, record_json=env.model_dump(mode="json")))
        uow.connection.execute(insert(preview_authorizations).values(
            environment_id=env.environment_id, command_id=grant.command_id, state=grant.state,
            authorization_id="grant", subject_id="owner", ticket_digest="0" * 64, record_json=grant.model_dump(mode="json")))
        app.stop_in_uow(uow, env, task.command_id)
    return env.environment_id, proxies


def recover_preview(hub, stop, proxies):
    worker = import_module("services.hub-worker.engineering_previews")
    runtime = SimpleNamespace(engine=hub.worker.normal, control_engine=hub.worker.control, client=hub.client)
    now = datetime.now(UTC).isoformat()
    for proxy in proxies:
        assert worker.execute_preview(runtime, stop)["code"] == "preview_proxy_revocation_pending"
        access = PreviewAccessApplication(hub.api.normal, hub.api.control, proxy_identity=proxy)
        assert len(access.pending_revocations(proxy)) == 1
        access.record_proxy_transport_closure("grant", proxy, {
            "transport_owner": {"started": {"boottime": 1}, "external_tls": True},
            "denied": {"boottime": 2, "utc": now}, "closed": {"boottime": 3, "utc": now},
            "client_connections": 0, "upstream_connections": 0, "connections": [],
        })
    # 模拟重启后原停止工作流已结束。维护任务必须按原操作 ID 恢复，不能销毁开发环境。
    with patch.object(DBOS, "get_workflow_status", return_value=SimpleNamespace(status="SUCCESS")):
        assert worker.maintain_previews(runtime)["examined"] == 1
    with hub.worker.control.connect() as db:
        retry = db.scalar(select(preview_environment_intents.c.request_json).where(
            preview_environment_intents.c.operation_id == stop))["retry_workflow_id"]
    assert hub.client.retrieve_workflow(retry).get_status().status == "ENQUEUED"
    assert worker.execute_preview(runtime, stop)["state"] == "stopped"
    assert worker.execute_preview(runtime, stop)["code"] == "preview_stop_closed"


def check_workspace(hub):
    with task_project(hub) as body:
        created = create_project_task(hub.agents, hub.actor, PROJECT, body, "edit")
    task, inputs = created.task, created.input_set_ref
    with engineering(hub) as worker:
        request = CreateWorkspaceRequest(**guard(task), input_set_ref=inputs)
        binding = hub.spaces.create(hub.actor, task.task_id, request, idempotency_key="workspace").body.binding
        workspace = binding.workspace_id
        checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
        execute(hub, worker, hub.spaces.materialize(hub.actor, workspace, checkout, idempotency_key="open"))
        before = status(hub, workspace)
        env, proxies = stop_preview(hub, task, workspace)
        recover_preview(hub, "preview-stop-" + sha256(env.encode()).hexdigest()[:32], proxies)
        assert status(hub, workspace).binding == before.binding
        edit(hub, worker, workspace, inputs, "site/src/edition.js", b"export default 'after-preview';\n")
        assert status(hub, workspace).binding.workspace_revision == before.binding.workspace_revision + 1
    print("两台代理确认停止开发预览后，原工作区写入成功。")


def check(hub):
    with task_project(hub) as body:
        task = create_project_task(hub.agents, hub.actor, PROJECT, body, "cleanup").task
    environment_id, proxies = stop_preview(hub, task)
    stop = "preview-stop-" + sha256(environment_id.encode()).hexdigest()[:32]
    run = ProductCheck(
        operation_id="candidate-verification-" + task.command_id,
        command_id=task.command_id, project_id=PROJECT, task_id=task.task_id, subject_id="attempt",
        request=FinalCheckRequest(expected_version=task.version, entry_id="entry", attempt_id="attempt"),
        build_operation_id="build-operation-test", reservation_id="engineering-resource-test",
        stage="cleaning", state="running",
    )
    with UnitOfWork(hub.worker.normal) as uow:
        register_operation(uow.connection, operation_id=run.operation_id, project_id=PROJECT,
            kind="final_check", owner_kind="task", owner_id=task.task_id, task_id=task.task_id,
            command_id=run.command_id, record_id=run.command_id, request_digest="sha256:" + "1" * 64,
            authorization_action="operation.request", input_version=str(task.input_validity_revision),
            control_revision=task.control_revision)
        record_check(uow, run)

    operation = "candidate-verification-" + run.command_id
    with interrupted_cleanup(hub, run, operation):
        revisions = dict(expected_version=task.version, expected_control_revision=task.control_revision)
        complete = CompleteTaskRequest(**revisions, expected_input_validity_revision=task.input_validity_revision)
        result = hub.tasks.complete(hub.actor, task.task_id, complete, idempotency_key="complete")
        assert result.status_code == 409
        expected = {(stop, environment_id, "preview_proxy_revocation_pending"),
                    (operation, run.command_id + "-environment", "verification_resource_stop_unconfirmed")}
        assert expected <= {(b.object_id, b.environment_id, b.code) for b in result.body.blockers}
        cancel = CancelTaskRequest(**revisions, cancel_reason="user_stopped")
        command = hub.tasks.cancel(hub.actor, task.task_id, cancel, idempotency_key="cancel").body
        blocked = hub.tasks.run_control(command.command_id)
        assert blocked.outcome == "blocked"
        assert expected == {(b.object_id, b.environment_id, b.code) for b in blocked.blockers}

        recover_preview(hub, stop, proxies)
        task = hub.tasks.query(hub.actor, task.task_id)
        assert [b.object_id for b in task.blockers] == [operation]
        assert task.version == command.version
    with hub.worker.control.connect() as db:
        control = workflow_bindings.c
        followup = db.scalars(select(control.command_id).where(
            control.business_id == task.task_id, control.workflow_name == CONTROL_WORKFLOW,
            control.command_id != command.command_id,
        )).one()
    assert hub.client.retrieve_workflow("task-control-" + followup).get_status().status == "ENQUEUED"
    assert hub.tasks.run_control(followup).outcome == "cancelled"
    print("两台代理分别确认撤销。按原预留核对磁盘回收并清理验收目录后，Worker 自动排队核对，取消成功。")


@contextmanager
def interrupted_cleanup(hub, run, operation):
    group = Mock(binding="group-test")
    resource = group.request.resources
    resource.identity.reservation_id = run.reservation_id
    receipt = SimpleNamespace(
        identity=resource.identity, request_digest=resource.request_digest, process_binding=group.binding,
        state="stopped", disk_reclaimed=False, disk_remaining_bytes=10,
        evidence={"process_group_removed": True, "runtime_tmpfs_reclaimed": True, "backing_owner_retained": True},
    )
    group.dispatcher.runner.query.return_value = receipt
    group.dispatcher.reconcile.return_value.state = "released"
    resources = Mock(application=SimpleNamespace(control_engine=hub.worker.control))
    resources.binding.return_value = group
    runtime = SimpleNamespace(engine=hub.worker.normal, control_engine=hub.worker.control, resources=resources, client=hub.client)
    root = hub.directory / "workspaces"
    folder = root / ("candidate-verification-" + sha256(operation.encode()).hexdigest()[:32])
    folder.mkdir(mode=0o700)
    (folder / "data").mkdir(mode=0o700)
    journal = import_module("services.dev-runner.candidate_preview_journal")
    journal.write(folder / "binding.json", {"operation_id": operation, "resource_binding": group.binding})
    with patch.object(DBOS, "get_workflow_status", return_value=SimpleNamespace(status="PENDING")) as status:
        assert maintain_verification_cleanup(runtime) == 0
        resources.binding.assert_not_called()
        status.assert_called_once_with("engineering-" + run.command_id)
        status.return_value = SimpleNamespace(status="ERROR")
        assert maintain_verification_cleanup(runtime) == 1
    assert (folder / "data").exists()
    yield
    assert hub.tasks.query(hub.actor, run.task_id).blockers[0].code == "verification_resource_stop_unconfirmed"
    receipt.disk_reclaimed, receipt.disk_remaining_bytes = True, 0
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        admission = Mock(directory=root, directory_fd=descriptor)
        resources.admitted.return_value = nullcontext(SimpleNamespace(admission=admission))
        assert maintain_verification_cleanup(runtime) == 1
    finally:
        os.close(descriptor)
    assert not (folder / "data").exists() and (folder / "binding.json").is_file()
    assert maintain_verification_cleanup(runtime) == 0
    assert all(call.kwargs["operation_id"] == operation and not call.kwargs["start"] for call in resources.binding.call_args_list)
    group.stop.assert_not_called()
    group.dispatcher.reconcile.assert_called_once_with(run.reservation_id, receipt=receipt)


if __name__ == "__main__":
    with isolated_hub() as (fixture, session), services(fixture, session) as current:
        check(current)
    with isolated_hub() as source, services(*source) as current:
        check_workspace(current)
