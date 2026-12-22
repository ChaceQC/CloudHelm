"""用临时 PostgreSQL 和观星手册仓库检查单人接管、增派开发者及合并文件来源。"""

from importlib import import_module
from unittest.mock import patch

from sqlalchemy import select

from modules.agent_runtime.coordinator import read_work_plan
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs
from modules.agent_runtime.workspace_edits import WorkspaceEditGateway
from modules.collaboration.guards import read_task
from modules.collaboration.writable_paths import project_writable_paths
from modules.integration.composition_runtime import execute_composition
from modules.projects.deployment_adoption import create_project_task
from modules.projects.tables import projects
from packages.contracts.p1.project_descriptor import ProjectDescriptor
from packages.contracts.p1.workspace_git import WorkspaceFile
from packages.contracts.p1.workspace_requests import (
    MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.handoffs import WorkspaceHandoffInputConfirmationRequest, WorkspaceHandoffRequest
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, EnqueueMergeRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.p2.work_plan import ExpandPlanRequest
from packages.contracts.p2.workspace_edits import WorkspaceCreateFile
from scripts.p1.check_deployment_requirements import _import
from scripts.p4_git_recovery import queue_for
from scripts.p4_sessions_fixture import guard, isolated_hub, services
from scripts.p4_sessions_workspace import engineering, execute, status, workspace_guard
from scripts.static_site.prepare import prepare

DOCKER, COMPOSE, EXTRA = "site/deploy/Dockerfile", "compose.yaml", "site/src/app.js"


def create_task(hub, worker):
    repo = hub.directory / "handbook"
    prepare(repo)
    source = _import(hub, repo)
    config = UpsertModelConfigRequest(config_id="paths", display_name="仅排队", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "custom", "token_unit": 10000,
                 "short": {"input_rate": "1", "output_rate": "0"}}},))
    code, result = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id="handbook", idempotency_key="config")
    assert code == 201, result.code
    with hub.api.normal.connect() as db:
        revision = db.scalar(select(projects.c.revision).where(projects.c.project_id == "handbook"))
    body = CreateProjectTask(title="观星手册", goal="补齐部署文件", budget={"amount": "1", "currency": "USD"},
        expected_project_revision=revision, source_ref=source.source_ref, writable_paths=(DOCKER, COMPOSE, EXTRA),
        acceptance="handbook-v2", resource_policy="project-development", human_test="disabled")
    registry = import_module("services.dev-runner.engineering_registry")
    with patch.object(registry, "EngineeringRegistry", return_value=worker.registry):
        return create_project_task(hub.agents, hub.actor, "handbook", body, "create")


def exercise(hub, worker):
    result = create_task(hub, worker)
    task, inputs, actor = result.task.task_id, result.input_set_ref, hub.actor

    def current():
        return hub.tasks.query(actor, task)

    def checkout(item, expected, key):
        caps = hub.agents.capabilities(actor, task, item.work_item_id)
        assert caps.build_candidate_mutable_paths == expected
        start = StartTaskAgentRequest(**guard(current()), work_item_id=item.work_item_id)
        code, run = hub.agents.start(actor, task, start, idempotency_key="start-" + key)
        assert code == 202, run.code
        with hub.api.normal.connect() as db:
            raw = db.scalar(select(agent_runs.c.start_json).where(agent_runs.c.run_id == run.run_id))
        spec = RuntimeStartRequest.model_validate(raw).context.work_item_spec
        assert spec.writable_paths == expected
        request = MaterializeWorkspaceRequest(**workspace_guard(hub, spec.workspace, inputs))
        workspace = spec.workspace.workspace_id
        execute(hub, worker, hub.spaces.materialize(actor, workspace, request, idempotency_key="open-" + key))
        return workspace, run

    def stop(run, key):
        cancel = CancelAgentRunRequest(**guard(current()), reason="用本地样例写入，不请求模型。")
        code, stopped = hub.agents.cancel_run(actor, task, run.run_id, cancel, idempotency_key="stop-" + key)
        assert code == 200, stopped.code

    def write(workspace, path, data, key):
        live = status(hub, workspace)
        request = MutateWorkspaceFileRequest(**workspace_guard(hub, live.binding, inputs),
            action="write", path=path, expected_file=None, expected_manifest_digest=live.current_manifest_digest,
            replacement=WorkspaceFile(path=path, mode="100644", size_bytes=len(data),
                                      content_digest=worker.stage_mutation_content(data)))
        return hub.spaces.mutate(actor, workspace, request, idempotency_key=key)

    def freeze(workspace, key):
        live = status(hub, workspace)
        request = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, live.binding, inputs),
                                                  expected_manifest_digest=live.current_manifest_digest)
        saved = hub.spaces.submit_candidate(actor, workspace, request, idempotency_key=key)
        return execute(hub, worker, saved).snapshot.candidate_id

    def prepare_merge(candidate, key):
        request = EnqueueMergeRequest(**guard(current()), candidate_id=candidate)
        entry = queue.enqueue(actor, task, request, idempotency_key=key)
        outcome = worker.merge_operation("merge-prepare-" + entry.attempt_id)
        assert outcome["state"] == "awaiting_evidence", outcome["state"]
        return queue.query(actor, entry.entry_id)

    queue = queue_for(hub)
    first, run = checkout(current().work_items[0], (DOCKER, COMPOSE, EXTRA), "app")
    stop(run, "app")
    live = status(hub, first)
    take = WorkspaceHandoffRequest(**workspace_guard(hub, live.binding, inputs), action="takeover",
        reason="检查部署文件", expected_manifest_digest=live.current_manifest_digest)
    taken = hub.handoffs.request(actor, first, take, idempotency_key="take")
    assert worker.workspace_operation("workspace-handoff-takeover-" + taken.command_id)["ownership"] == "human_owned"
    session = next(item for item in hub.agents.summary(actor, task).sessions if item.session_id == run.session_id)
    resume = StartTaskAgentRequest(**guard(current()), work_item_id=live.binding.work_item_id,
        session_id=session.session_id, expected_session_version=session.version)
    code, rejected = hub.agents.start(actor, task, resume, idempotency_key="resume")
    assert code == 409 and rejected.code == "workspace_write_ownership_conflict", rejected.code
    assert write(first, ".env", b"blocked", "denied").body.code == "workspace_path_not_assigned"
    compose = b"services:\n  web:\n    build:\n      context: site\n      dockerfile: deploy/Dockerfile\n"
    assert execute(hub, worker, write(first, COMPOSE, compose, "compose")).outcome == "applied"
    live = status(hub, first)
    handoff = taken.handoff.handoff_id
    give = WorkspaceHandoffRequest(**workspace_guard(hub, live.binding, inputs), action="return",
        reason="交还部署文件", handoff_id=handoff, expected_manifest_digest=live.current_manifest_digest)
    saved = hub.handoffs.request(actor, first, give, idempotency_key="return")
    assert worker.workspace_operation("workspace-handoff-return-" + saved.command_id)["change_count"] == 1
    record = hub.handoffs.query(actor, first, handoff)
    assert record.changes[0].path == COMPOSE
    confirmation = WorkspaceHandoffInputConfirmationRequest(**guard(current()), returned_snapshot=record.returned.snapshot)
    hub.handoffs.confirm_input(actor, first, handoff, confirmation, idempotency_key="confirm")
    solo = prepare_merge(freeze(first, "freeze-solo"), "solo")
    assert solo.composition is None and solo.attempt.changed_paths == (COMPOSE,)
    assert solo.entry.candidate.binding.workspace_id == first
    withdraw = AdvanceMergeRequest(**guard(current()), attempt_id=solo.attempt.attempt_id, action="withdraw")
    queue.advance(actor, solo.entry.entry_id, withdraw, idempotency_key="withdraw")

    with hub.api.normal.begin() as db:
        view = read_work_plan(db, read_task(db, task))
    assert view["buildable_paths"] == (DOCKER, COMPOSE, EXTRA) and view["written_paths"] == (COMPOSE,)
    developers = [dict(key="app", goal="声明服务", deliverable="Compose", writable_paths=[COMPOSE, EXTRA]),
                  dict(key="site", goal="构建站点", deliverable="Dockerfile", writable_paths=[DOCKER])]
    wrong = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=developers[::-1]))
    assert hub.tasks.expand_plan(actor, task, wrong, idempotency_key="wrong").body.code == "work_plan_path_already_changed"
    outside = [developers[0], dict(developers[1], writable_paths=[DOCKER, "site/build.mjs"])]
    denied = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=outside))
    assert hub.tasks.expand_plan(actor, task, denied, idempotency_key="outside").body.code == "work_plan_path_not_allowed"
    plan = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=developers))
    saved = hub.tasks.expand_plan(actor, task, plan, idempotency_key="expand")
    assert saved.status_code == 200, saved.body.code
    assert write(first, DOCKER, b"blocked", "other").body.code == "workspace_path_not_assigned"
    second, run = checkout(next(item for item in current().work_items if item.assignment.key == "site"), (DOCKER,), "site")
    live = status(hub, second)
    gateway = WorkspaceEditGateway(hub.worker.normal, hub.client, worker.read_workspace_code, worker.stage_mutation_content)
    create = WorkspaceCreateFile(workspace_id=second, path=DOCKER, content_utf8="FROM scratch\n", create_parents=True,
        expected_workspace_revision=live.binding.workspace_revision, expected_write_generation=live.binding.write_generation,
        expected_manifest_digest=live.current_manifest_digest)
    denied = gateway.submit(run.run_id, "other", "workspace.create_file", create.model_copy(update={"path": COMPOSE}))
    assert denied["code"] == "workspace_path_not_assigned"
    saved = gateway.submit(run.run_id, "docker", "workspace.create_file", create)
    assert saved["status"] == "accepted", saved.get("code")
    assert worker.workspace_operation(saved["operation_id"])["state"] == "registered"
    receipt = hub.spaces.query_operation(actor, second, saved["operation_id"]).registration
    assert receipt.applicable and receipt.receipt.outcome == "applied"
    stop(run, "site")
    ids = {"app": freeze(first, "freeze-app"), "site": freeze(second, "freeze-site")}
    combine = ComposeCandidatesRequest(**guard(current()), candidate_ids=ids)
    assert hub.tasks.compose_candidates(actor, task, combine, idempotency_key="combine").status_code == 202
    assert execute_composition(worker, current().latest_composition.operation_id)["state"] == "ready"
    merged = prepare_merge(current().latest_composition.candidate_id, "multi")
    assert merged.attempt.changed_paths == tuple(sorted((DOCKER, COMPOSE)))
    assert merged.composition.file_owners == {DOCKER: "site", COMPOSE: "app"}
    assert {item.key: item.candidate_id for item in merged.composition.sources} == ids
    print("接管期间拒绝 Agent 续接，交还后保留 Compose 归属。开发工具在新目录创建 Dockerfile，越权写入被拒，单人和多人合并候选来源可查。未执行发布。")


if __name__ == "__main__":
    descriptor = ProjectDescriptor(mutable_path_globs=("site/**",), protected_path_globs=("site/locked/**",))
    assert project_writable_paths((DOCKER,), descriptor) == (DOCKER,)
    for path in ("site/locked/index.html", COMPOSE, "site/.env", "site/acceptance/test.py", "site/.gitmodules"):
        try:
            project_writable_paths((path,), descriptor)
        except ValueError as error:
            assert str(error) == "project_writable_path_not_allowed"
        else:
            raise AssertionError(path)
    with isolated_hub() as fixture, services(*fixture) as hub, engineering(hub) as worker:
        exercise(hub, worker)
