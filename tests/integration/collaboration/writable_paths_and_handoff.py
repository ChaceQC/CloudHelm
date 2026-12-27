"""用临时 PostgreSQL 和观星手册仓库检查可写 Glob、接管交还、增派开发者及合并文件来源。"""

from importlib import import_module
from unittest.mock import patch

from sqlalchemy import select

from modules.agent_runtime.coordinator import read_work_plan
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_runs
from modules.agent_runtime.workspace_edits import WorkspaceEditGateway
from modules.collaboration.guards import read_task
from modules.collaboration.writable_paths import (
    DEFAULT_PROTECTED_GLOBS,
    glob_covered_by,
    globs_overlap,
    is_path_allowed,
    path_matches_any,
    project_writable_globs,
    project_writable_paths,
    validate_writable_glob,
)
from modules.integration.composition_runtime import execute_composition
from modules.projects.deployment_adoption import create_project_task
from modules.projects.tables import projects
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.agent.workspace_edits import WorkspaceCreateFile
from packages.contracts.integration.composition import ComposeCandidatesRequest
from packages.contracts.integration.merge_queue import AdvanceMergeRequest, EnqueueMergeRequest
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.tasks.work_plan import ExpandPlanRequest
from packages.contracts.workspaces.git import WorkspaceFile
from packages.contracts.workspaces.handoffs import (
    WorkspaceHandoffInputConfirmationRequest,
    WorkspaceHandoffRequest,
)
from packages.contracts.workspaces.requests import (
    MaterializeWorkspaceRequest,
    MutateWorkspaceFileRequest,
    SubmitWorkspaceCandidateRequest,
)
from tests.integration.delivery.deployment_requirements import _import
from tests.fixtures.merge_queue import queue_for
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.workspace import engineering, execute, status, workspace_guard
from tests.fixtures.samples.static_site import prepare

DOCKER, COMPOSE, ACCEPTANCE_FILE = "site/deploy/Dockerfile", "compose.yaml", "acceptance/check.txt"
ENV_EXAMPLE = "site/.env.example"
PROJECT_GLOBS = ("site/**", COMPOSE, "acceptance/**")


def check_glob_rules() -> None:
    for valid in ("**/*", "src/**", "backend/**/*.py", "*.json", "src/app.py", "acceptance/test.py", ".env.example"):
        assert validate_writable_glob(valid) == valid
    for invalid in (
        "", "/etc/passwd", "src\\app.py", "../secret.txt", "a/../b",
        ".git/config", ".git/**", ".lfsconfig", "sub/.gitmodules", "src/\x00a",
    ):
        try:
            validate_writable_glob(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"should reject invalid glob: {invalid}")

    # **/* 必须同时匹配根目录文件与深层文件
    assert path_matches_any("README.md", ("**/*",))
    assert path_matches_any("a/b/c.py", ("**/*",))
    assert path_matches_any("src/app.py", ("src/**",))
    assert path_matches_any("src/api/routes.py", ("src/**",))
    assert not path_matches_any("src2/app.py", ("src/**",))
    assert path_matches_any("backend/main.py", ("backend/**/*.py",))
    assert path_matches_any("backend/app/routes.py", ("backend/**/*.py",))
    assert not path_matches_any("backend/app/routes.ts", ("backend/**/*.py",))

    # 全仓默认：允许 acceptance/ 与 .env.example/.sample/.template，保护 .env/.git/私钥
    for allowed in (
        "README.md", "src/new/deep.py", "acceptance/test.py",
        ".env.example", "backend/.env.sample", "config/.env.template",
    ):
        assert is_path_allowed(allowed, ("**/*",)), allowed
    for blocked in (
        ".env", "site/.env", ".env.local", "site/.env.production",
        ".git/config", "sub/.git/HEAD", "certs/server.pem", "tls.key", ".lfsconfig",
    ):
        assert not is_path_allowed(blocked, ("**/*",)), blocked

    # 显式传入 protected_globs 时才保护对应目录
    custom_protected = (*DEFAULT_PROTECTED_GLOBS, "acceptance/**")
    assert not is_path_allowed("acceptance/test.py", ("**/*",), custom_protected)
    assert is_path_allowed("src/app.py", ("**/*",), custom_protected)

    # 多人 glob 重叠与不重叠判断
    assert not globs_overlap("frontend/**", "backend/**")
    assert not globs_overlap("src/api/**", "src/web/**")
    assert not globs_overlap("backend/**/*.py", "backend/**/*.json")
    assert not globs_overlap("a.py", "b.py")
    assert globs_overlap("**/*", "src/**")
    assert globs_overlap("src/**", "src/api/**")
    assert globs_overlap("src/**", "src/main.py")
    assert globs_overlap("src/App.tsx", "src/app.tsx")
    assert globs_overlap("*.json", "frontend/**")

    # 子规则覆盖判断
    assert glob_covered_by("src/api/**", ("**/*",))
    assert glob_covered_by("src/api/**", ("src/**",))
    assert glob_covered_by("src/main.py", ("src/**",))
    assert glob_covered_by("backend/app/**/*.py", ("backend/**/*.py",))
    assert not glob_covered_by("other/**", ("src/**",))

    # 项目默认策略与显式描述符策略
    assert project_writable_globs(None) == (("**/*",), DEFAULT_PROTECTED_GLOBS)
    descriptor = ProjectDescriptor(mutable_path_globs=("site/**",), protected_path_globs=("site/locked/**",))
    default_globs, default_protected = project_writable_globs(descriptor)
    assert default_globs == ("site/**",)
    assert "site/locked/**" in default_protected
    assert project_writable_paths((DOCKER, "site/acceptance/test.py", ENV_EXAMPLE), descriptor) == (
        DOCKER, "site/acceptance/test.py", ENV_EXAMPLE,
    )
    assert project_writable_paths(("site/**",), descriptor) == ("site/**",)
    for denied in ("site/locked/index.html", "site/locked/**", COMPOSE, "site/.env", "site/.gitmodules"):
        try:
            project_writable_paths((denied,), descriptor)
        except ValueError as error:
            assert str(error) == "project_writable_path_not_allowed"
        else:
            raise AssertionError(denied)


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
    default_body = CreateProjectTask(title="观星手册", goal="默认全仓", budget={"amount": "1", "currency": "USD"},
        expected_project_revision=revision, source_ref=source.source_ref,
        resource_policy="project-development", human_test="disabled")
    assert default_body.writable_globs == ("**/*",)
    body = CreateProjectTask(title="观星手册", goal="补齐部署文件", budget={"amount": "1", "currency": "USD"},
        expected_project_revision=revision, source_ref=source.source_ref, writable_globs=PROJECT_GLOBS,
        resource_policy="project-development", human_test="disabled")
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
        assert spec.writable_globs == expected
        request = MaterializeWorkspaceRequest(**workspace_guard(hub, spec.workspace, inputs))
        workspace = spec.workspace.workspace_id
        execute(hub, worker, hub.spaces.materialize(actor, workspace, request, idempotency_key="open-" + key))
        return workspace, run

    def stop(run, key):
        cancel = CancelAgentRunRequest(**guard(current()), reason="用本地样例写入，不请求模型。")
        code, stopped = hub.agents.cancel_run(actor, task, run.run_id, cancel, idempotency_key="stop-" + key)
        assert code == 200, stopped.code

    def write(workspace, path, data, key, *, create_parents: bool = False):
        live = status(hub, workspace)
        request = MutateWorkspaceFileRequest(**workspace_guard(hub, live.binding, inputs),
            action="write", path=path, expected_file=None, expected_manifest_digest=live.current_manifest_digest,
            replacement=WorkspaceFile(path=path, mode="100644", size_bytes=len(data),
                                      content_digest=worker.stage_mutation_content(data)),
            create_parents=create_parents)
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
    first, run = checkout(current().work_items[0], PROJECT_GLOBS, "app")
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
    assert write(first, ".env", b"blocked", "denied-env").body.code == "workspace_path_not_assigned"
    assert write(first, "site/.env", b"blocked", "denied-site-env").body.code == "workspace_path_not_assigned"
    compose = b"services:\n  web:\n    build:\n      context: site\n      dockerfile: deploy/Dockerfile\n"
    assert execute(hub, worker, write(first, COMPOSE, compose, "compose")).outcome == "applied"
    assert execute(hub, worker, write(first, ACCEPTANCE_FILE, b"ok\n", "acc", create_parents=True)).outcome == "applied"
    live = status(hub, first)
    handoff = taken.handoff.handoff_id
    give = WorkspaceHandoffRequest(**workspace_guard(hub, live.binding, inputs), action="return",
        reason="交还部署文件", handoff_id=handoff, expected_manifest_digest=live.current_manifest_digest)
    saved = hub.handoffs.request(actor, first, give, idempotency_key="return")
    assert worker.workspace_operation("workspace-handoff-return-" + saved.command_id)["change_count"] == 2
    record = hub.handoffs.query(actor, first, handoff)
    assert {change.path for change in record.changes} == {COMPOSE, ACCEPTANCE_FILE}
    confirmation = WorkspaceHandoffInputConfirmationRequest(**guard(current()), returned_snapshot=record.returned.snapshot)
    hub.handoffs.confirm_input(actor, first, handoff, confirmation, idempotency_key="confirm")
    solo = prepare_merge(freeze(first, "freeze-solo"), "solo")
    assert solo.composition is None and solo.attempt.changed_paths == tuple(sorted((COMPOSE, ACCEPTANCE_FILE)))
    assert solo.entry.candidate.binding.workspace_id == first
    withdraw = AdvanceMergeRequest(**guard(current()), attempt_id=solo.attempt.attempt_id, action="withdraw")
    queue.advance(actor, solo.entry.entry_id, withdraw, idempotency_key="withdraw")

    with hub.api.normal.begin() as db:
        view = read_work_plan(db, read_task(db, task))
    assert view["buildable_paths"] == PROJECT_GLOBS
    assert set(view["written_paths"]) == {COMPOSE, ACCEPTANCE_FILE}
    developers = [
        dict(key="app", goal="声明服务与验收", deliverable="Compose", writable_globs=[COMPOSE, "acceptance/**"]),
        dict(key="site", goal="构建站点", deliverable="Dockerfile", writable_globs=["site/**"]),
    ]
    wrong = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=developers[::-1]))
    assert hub.tasks.expand_plan(actor, task, wrong, idempotency_key="wrong").body.code == "work_plan_path_already_changed"
    overlap = [
        dict(developers[0], writable_globs=[COMPOSE, "acceptance/**", "site/**"]),
        dict(developers[1], writable_globs=["site/deploy/**"]),
    ]
    conflict = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=overlap))
    assert hub.tasks.expand_plan(actor, task, conflict, idempotency_key="overlap").body.code == "work_plan_path_conflict"
    outside = [developers[0], dict(developers[1], writable_globs=["site/**", "other/**"])]
    denied = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=outside))
    assert hub.tasks.expand_plan(actor, task, denied, idempotency_key="outside").body.code == "work_plan_path_not_allowed"
    plan = ExpandPlanRequest(**guard(current()), plan=dict(contract="从 site 构建服务", developers=developers))
    saved = hub.tasks.expand_plan(actor, task, plan, idempotency_key="expand")
    assert saved.status_code == 200, saved.body.code
    assert write(first, DOCKER, b"blocked", "other").body.code == "workspace_path_not_assigned"
    second, run = checkout(next(item for item in current().work_items if item.assignment.key == "site"), ("site/**",), "site")
    assert execute(hub, worker, write(second, ENV_EXAMPLE, b"PORT=8080\n", "env-example")).outcome == "applied"
    live = status(hub, second)
    gateway = WorkspaceEditGateway(
        hub.worker.normal,
        hub.client,
        worker.read_workspace_code,
        worker.stage_mutation_content,
        apply_edit=worker.apply_workspace_mutation_sync,
    )
    create = WorkspaceCreateFile(workspace_id=second, path=DOCKER, content_utf8="FROM scratch\n", create_parents=True)
    denied = gateway.submit(run.run_id, "other", "workspace.create_file", create.model_copy(update={"path": COMPOSE}))
    assert denied["status"] == "rejected" and denied["code"] == "workspace_path_not_assigned"
    assert denied["reason"] == "outside_writable_globs" and denied["writable_globs"] == ["site/**"]
    denied_env = gateway.submit(run.run_id, "env", "workspace.create_file", create.model_copy(update={"path": "site/.env"}))
    assert denied_env["status"] == "rejected" and denied_env["code"] == "workspace_path_not_assigned"
    assert denied_env["reason"] == "protected_path"
    saved = gateway.submit(run.run_id, "docker", "workspace.create_file", create)
    assert saved["status"] == "applied", saved
    assert saved["workspace_revision"] == live.binding.workspace_revision + 1
    assert saved["write_generation"] == live.binding.write_generation + 1
    assert saved["lines_added"] == 1 and saved["total_lines"] == 1
    receipt = hub.spaces.query_operation(actor, second, saved["operation_id"]).registration
    assert receipt.applicable and receipt.receipt.outcome == "applied"
    stop(run, "site")
    ids = {"app": freeze(first, "freeze-app"), "site": freeze(second, "freeze-site")}
    combine = ComposeCandidatesRequest(**guard(current()), candidate_ids=ids)
    assert hub.tasks.compose_candidates(actor, task, combine, idempotency_key="combine").status_code == 202
    assert execute_composition(worker, current().latest_composition.operation_id)["state"] == "ready"
    merged = prepare_merge(current().latest_composition.candidate_id, "multi")
    assert merged.attempt.changed_paths == tuple(sorted((ACCEPTANCE_FILE, COMPOSE, DOCKER, ENV_EXAMPLE)))
    assert merged.composition.file_owners == {
        DOCKER: "site", ENV_EXAMPLE: "site", COMPOSE: "app", ACCEPTANCE_FILE: "app",
    }
    assert {item.key: item.candidate_id for item in merged.composition.sources} == ids
    print("Glob 可写范围、acceptance 放行、.env 保护与 .env.example 放行、多人不重叠/重叠校验、接管交还与合并来源验证通过。未执行发布。")


if __name__ == "__main__":
    check_glob_rules()
    with isolated_hub() as fixture, services(*fixture) as hub, engineering(hub) as worker:
        exercise(hub, worker)
