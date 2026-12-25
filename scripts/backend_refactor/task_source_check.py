"""DEV-03。用本地双分支仓库核对开发起点、写入范围和任务实际使用的分支。"""

from contextlib import nullcontext
from importlib import import_module
import subprocess
from unittest.mock import patch

from sqlalchemy import select

from modules.collaboration.guards import read_task
from modules.collaboration.records import read_registered_reference
from modules.collaboration.task_source import task_source
from modules.projects.deployment_adoption import create_project_task
from modules.projects.tables import project_deliveries, projects
from modules.workspaces.git_objects import managed_repository_slot
from modules.workspaces.operations import current_engineering_input
from packages.contracts.p1.task_requests import CreateTaskRequest
from packages.contracts.p2.deployment_analysis import CreateProjectTask
from scripts.backend_refactor.fixtures.__main__ import export, git, start
from scripts.p1.check_deployment_requirements import _import
from scripts.p4_sessions_fixture import isolated_hub, services
from scripts.p4_sessions_workspace import TemporaryRegistry


def check(hub):
    repo = hub.directory / "static-site"
    export(repo / "packages/app", "static-site", "site")
    export(repo / "packages/app", "static-site/delivery")
    start(repo)
    git(repo, "branch", "dev", "main")
    registered = _import(hub, repo, source_prefix="packages/app")
    source = registered.source_record.source
    assert (source.target_branch, source.source_prefix) == ("refs/heads/main", "packages/app")
    branch = "refs/heads/dev"
    bare = hub.directory / "git" / managed_repository_slot(source)
    git(repo, "rm", "--quiet", "packages/app/cloudhelm.project.json")
    git(repo, "commit", "--quiet", "-m", "新提交不再声明独立验收")
    subprocess.run(["git", "fetch", "--quiet", str(repo), "HEAD:" + branch], cwd=bare, umask=0o077, check=True)
    tip = git(bare, "rev-parse", branch)
    assert tip != registered.source_ref.revision
    with hub.api.normal.connect() as db:
        revision = db.scalar(select(projects.c.revision).where(projects.c.project_id == source.project_id))

    for follow, commit, mode in ((False, registered.source_ref.revision, "http_checks"), (True, tip, "none")):
        request = CreateProjectTask(
            title="开发起点检查", goal="更新站点首页", budget={"amount": "1", "currency": "USD"},
            expected_project_revision=revision, source_ref=registered.source_ref, target_branch="dev",
            resource_policy="project-development", human_test="disabled", follow_latest=follow,
        )
        key = "follow" if follow else "pinned"
        result = create_project_task(hub.agents, hub.actor, source.project_id, request, key)
        task_id = result.task.task_id
        declaration = hub.tasks.query(hub.actor, task_id).declaration
        assert declaration.source_ref.revision == commit
        assert (declaration.source_prefix, declaration.target_branch) == (source.source_prefix, branch)
        with hub.api.normal.begin() as db:
            binding = current_engineering_input(db, read_task(db, task_id), result.input_set_ref)
            assert binding.source_ref == declaration.source_ref and binding.source.target_branch == branch
            assert binding.writable_globs == (("**/*",) if follow else ("site/**", "compose.yaml", "cloudhelm.project.json"))
            checks = read_registered_reference(db, source.project_id, declaration.acceptance_assets_ref)
            assert checks.metadata.acceptance_mode == mode
            delivery = db.execute(select(project_deliveries).where(project_deliveries.c.task_id == task_id)).one()
            assert (delivery.source_commit, delivery.target_branch) == (commit, branch)

    draft = hub.tasks.create(hub.actor, source.project_id, CreateTaskRequest(
        expected_project_revision=revision, declaration=declaration,
    ), idempotency_key="manual")
    assert draft.status_code == 201
    with hub.api.normal.begin() as db:
        assert task_source(db, draft.body.task_id, source).target_branch == branch
    print("选定提交与跟随分支分别读取对应的验收配置和可写范围，交付、工作区及手工任务都使用任务分支。")


if __name__ == "__main__":
    registry = import_module("services.dev-runner.engineering_registry")
    with isolated_hub() as (fixture, session), services(fixture, session) as hub:
        storage = TemporaryRegistry(hub.directory)
        storage.endpoint_context = nullcontext
        with patch.object(registry, "EngineeringRegistry", return_value=storage):
            check(hub)
