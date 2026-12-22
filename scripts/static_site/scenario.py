"""在 Worker 启动前导入观星手册，补齐交付文件并准备合并队列的验收候选。"""

import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.registration import read_agent_workspace
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.source_commands import SourceImportApplication
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from packages.contracts.p1.identity_requests import CreateProjectApiRequest
from packages.contracts.p1.source_requests import ImportGitSourceRequest
from packages.contracts.p1.workspace_git import WorkspaceFile
from packages.contracts.p1.workspace_requests import (
    MaterializeWorkspaceRequest, MutateWorkspaceFileRequest, SubmitWorkspaceCandidateRequest,
)
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from packages.contracts.p2.merge_queue import EnqueueMergeRequest
from packages.contracts.p2.model_configs import UpsertModelConfigRequest
from packages.contracts.p2.task_agent import CancelAgentRunRequest, StartTaskAgentRequest
from scripts.p4_git_recovery import queue_for
from scripts.p4_release_candidates import snapshot
from scripts.p4_sessions_fixture import guard
from scripts.p4_sessions_workspace import execute, workspace_guard
from scripts.static_site.prepare import SOURCE, prepare

DELIVERY_PATHS = ("cloudhelm.project.json", "compose.yaml", "site/Dockerfile", "site/nginx.conf")


def _start_task(hub, version, *, shared=False):
    acceptance = {"v1": "handbook-v1", "broken": "handbook-v1", "v2": "handbook-v2"}[version]
    project_id = "handbook" if shared else "handbook-" + version
    if shared and version != "v1":
        from modules.projects.queries import get_project
        from database.uow import UnitOfWork

        with UnitOfWork(hub.api.normal) as uow:
            revision = get_project(uow, hub.actor, project_id).revision
        change = "site/src/edition.js" if version == "v2" else "site/src/index.html"
        body = CreateProjectTask(title="观星手册 " + version, goal="更新观星手册并核对静态入口",
            budget={"amount": "1", "currency": "USD"}, expected_project_revision=revision,
            source_ref=hub.source_ref, writable_paths=(*DELIVERY_PATHS, change), acceptance=acceptance,
            resource_policy="project-development", human_test="disabled")
        return create_project_task(hub.agents, hub.actor, project_id, body, "task-" + version)
    repo = hub.directory / project_id
    prepare(repo)
    subprocess.run(["git", "switch", "--quiet", "-C", "dev", version], cwd=repo, check=True)
    commit = subprocess.check_output(["git", "rev-parse", version], cwd=repo, encoding="utf-8").strip()
    source = import_repository(hub, project_id, repo, commit, "观星手册 " + version)
    body = CreateProjectTask(title="观星手册 " + version, goal="补齐静态站点的构建、路由和部署声明",
        budget={"amount": "1", "currency": "USD"}, expected_project_revision=source.accepted_project_revision,
        source_ref=source.registration.source_ref, writable_paths=DELIVERY_PATHS, acceptance=acceptance,
        resource_policy="project-development", human_test="disabled")
    return create_project_task(hub.agents, hub.actor, project_id, body, project_id + "-task")


def import_repository(hub, project_id, repo, commit, title):
    project = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id=project_id, name=title),
        idempotency_key=project_id + "-project")
    assert project.status_code == 201, project.body.code
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    request = ImportGitSourceRequest(expected_project_revision=project.body.project.revision,
        repository_url=f"https://example.invalid/{project_id}.git", git_ref="dev")
    accepted = sources.import_git_repository(hub.actor, project_id, request, idempotency_key=project_id + "-source")
    assert accepted.status_code == 202, accepted.body.code
    operation = accepted.body.operation_id

    # 仅把 fetch 指向临时仓库，仍由工程运行时导入并核对托管 Git 中的提交。
    run_git = ExternalGitSourceImporter._run_git

    def local_git(importer, args, *, cwd):
        if args[0] != "fetch":
            return run_git(importer, args, cwd=cwd)
        return subprocess.run(["git", *args[:-2], str(repo), args[-1]], cwd=cwd,
                              capture_output=True, encoding="utf-8", umask=0o077)

    with patch.object(ExternalGitSourceImporter, "_run_git", local_git):
        imported = hub.eng.source_import(operation)
    assert imported["state"] == "registered", imported["code"]
    source = sources.query(hub.actor, project_id, operation)
    assert source.registration.source_ref.revision == commit
    hub.source_ref = source.registration.source_ref
    return source


def prepare_candidate(hub, version, *, shared=False):
    created = _start_task(hub, version, shared=shared)
    files = {path: (SOURCE / "delivery" / path).read_text(encoding="utf-8").encode("utf-8") for path in DELIVERY_PATHS}
    if shared and version != "v1":
        path = "site/src/edition.js" if version == "v2" else "site/src/index.html"
        files[path] = subprocess.check_output(["git", "show", version + ":" + path], cwd=hub.directory / "handbook")
    return submit_files(hub, created, files, queued=shared and version != "v1")


def submit_files(hub, created, files, *, queued):
    actor, task_id, inputs = hub.actor, created.task.task_id, created.input_set_ref
    task = hub.tasks.query(actor, task_id)
    item, = task.work_items
    config = UpsertModelConfigRequest(config_id=task.project_id, display_name="仅登记工作区", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},))
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        actor, config, project_id=task.project_id, idempotency_key="config")
    assert code == 201, saved.code
    start = StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id)
    code, run = hub.agents.start(actor, task_id, start, idempotency_key="start")
    assert code == 202 and run.state == "queued", run.code
    cancel = CancelAgentRunRequest(**guard(hub.tasks.query(actor, task_id)), reason="用样例文件准备候选，不请求模型。")
    code, stopped = hub.agents.cancel_run(actor, task_id, run.run_id, cancel, idempotency_key="stop")
    assert code == 200 and stopped.state == "interrupted", stopped.code
    with hub.api.normal.connect() as db:
        binding = read_agent_workspace(db, task_id, item.work_item_id)
    workspace = binding.workspace_id
    checkout = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
    opened = hub.spaces.materialize(actor, workspace, checkout, idempotency_key="checkout")
    digest = execute(hub, hub.eng, opened).manifest_digest
    current = snapshot(SimpleNamespace(eng=hub.eng, actor=actor, spaces=hub.spaces,
                                       project_id=task.project_id, task_id=task_id), workspace)
    originals = {item.path: item for item in current.files}
    for path, data in files.items():
        replacement = WorkspaceFile(path=path, mode="100644", size_bytes=len(data),
                                    content_digest=hub.eng.stage_mutation_content(data))
        write = MutateWorkspaceFileRequest(**workspace_guard(hub, binding, inputs), action="write",
            path=path, expected_manifest_digest=digest, expected_file=originals.get(path), replacement=replacement)
        accepted = hub.spaces.mutate(actor, workspace, write, idempotency_key="write-" + path.replace("/", "-"))
        receipt = execute(hub, hub.eng, accepted)
        assert receipt.outcome == "applied", path
        digest = receipt.after_manifest_digest
        binding = hub.spaces.read_spec(actor, workspace).binding
    freeze = SubmitWorkspaceCandidateRequest(**workspace_guard(hub, binding, inputs), expected_manifest_digest=digest)
    accepted = hub.spaces.submit_candidate(actor, workspace, freeze, idempotency_key="submit")
    candidate = execute(hub, hub.eng, accepted).snapshot
    assert candidate.parent_commit == task.declaration.source_ref.revision
    queue = queue_for(hub)
    request = EnqueueMergeRequest(**guard(hub.tasks.query(actor, task_id)), candidate_id=candidate.candidate_id)
    entry = queue.enqueue(actor, task_id, request, idempotency_key="enqueue")
    if queued:
        return task_id, queue.query(actor, entry.entry_id), created.task.command_id
    prepared = hub.eng.merge_operation("merge-prepare-" + entry.attempt_id)
    assert prepared["state"] == "awaiting_evidence", prepared["state"]
    current = queue.query(actor, entry.entry_id)
    assert current.composition is None and set(current.attempt.changed_paths) == set(files)
    return task_id, current, created.task.command_id
