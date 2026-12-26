"""DEV-03。在临时 PostgreSQL 和本地裸仓库中核对指定提交、网络超时与项目间的读取。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from importlib import import_module
from shutil import copytree
import subprocess
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from database.uow import UnitOfWork
from modules.repositories import push_git as source_push_git
from modules.repositories.commands import RepositoryApplication as SourceImportApplication
from modules.repositories.push import enqueue_auto_push_after_merge_in_uow, execute_source_push
from modules.repositories.workflows import reconcile_pending_push
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.git_objects import GitObjectStore, managed_repository_slot
from packages.contracts.projects.sources import PushGitSourceRequest, UpdateGitPushConfigRequest
from tests.fixtures.samples.__main__ import export, git, start
from tests.integration.delivery.deployment_requirements import _import
from tests.fixtures.hub import isolated_hub, services


def check(hub):
    repo = hub.directory / "site"
    export(repo, "static-site", "site")
    start(repo)
    git(repo, "branch", "dev")
    registered = _import(hub, repo)
    source = registered.source_record.source
    project = source.project_id
    first = registered.source_ref.revision
    root = hub.directory / "git"
    bare = root / managed_repository_slot(source)
    other = source.model_copy(update={"project_id": "another-project", "source_id": "another-source"})
    copytree(bare, root / managed_repository_slot(other))
    remote = hub.directory / "remote.git"
    git(hub.directory, "init", "--quiet", "--bare", str(remote))
    storage = SimpleNamespace(git_root=root)
    registry = SimpleNamespace(admit=lambda _: nullcontext(storage), pin=lambda: nullcontext(storage))
    runtime = SimpleNamespace(engine=hub.worker.normal, registry=registry, client=hub.client)
    app = SourceImportApplication(hub.api.normal, hub.api.control,
                                  enqueue_operation=engineering_enqueuer(hub.client, "project"))
    repository_id = source.source_id
    revision = app.get_push_config(hub.actor, project, repository_id).project_revision
    request = PushGitSourceRequest(expected_project_revision=revision, remote_branch="manual")
    with patch.object(import_module("services.dev-runner.engineering_registry"), "EngineeringRegistry",
                      return_value=registry):
        manual = app.push_git_repository(hub.actor, project, repository_id, request, idempotency_key="manual").body
        assert manual.outcome == "accepted", manual.code
        git(repo, "commit", "--quiet", "--allow-empty", "-m", "分支向前推进")
        subprocess.run(["git", "fetch", "--quiet", str(repo), "HEAD:" + source.target_branch],
                       cwd=bare, check=True, umask=0o077)
        assert git(bare, "rev-parse", source.target_branch) != first
        assert app.push_git_repository(hub.actor, project, repository_id, request, idempotency_key="manual").body == manual

    config = app.update_push_config(hub.actor, project, repository_id, UpdateGitPushConfigRequest(
        expected_project_revision=manual.project_revision, auto_push_on_merge=True, remote_branch="auto",
    ), idempotency_key="configure")
    with UnitOfWork(hub.worker.normal) as uow:
        auto = enqueue_auto_push_after_merge_in_uow(
            uow, hub.client, project_id=project, source=source, integrated_commit=first,
            attempt_id="integration-attempt", merge_command_id=config.command_id,
        )
    assert auto is not None
    waiting, resume = Event(), Event()
    calls = []

    def local_git(args, *, cwd, credential, timeout=120):
        assert args[-2] == "https://example.invalid/handbook.git" and credential is None
        calls.append(args[0])
        if args[0] == "push":
            assert args[-1].startswith(first + ":refs/heads/")
            if args[-1].endswith("/auto"):
                raise subprocess.TimeoutExpired("git", timeout)
            waiting.set()
            assert resume.wait(10)
        result = subprocess.run(["git", *args[:-2], str(remote), args[-1]], cwd=cwd,
                                capture_output=True, encoding="utf-8", umask=0o077, check=True)
        if args[0] == "push":
            # 远端已经写入，客户端没有收到响应。
            raise subprocess.TimeoutExpired("git", timeout)
        return result

    with patch.object(source_push_git, "_run_controlled_git", local_git):
        with ThreadPoolExecutor(max_workers=2) as pool, closing(GitObjectStore(root)) as git_store:
            pushing = pool.submit(execute_source_push, runtime, manual.operation_id)
            try:
                assert waiting.wait(10)
                assert pool.submit(git_store.read_commit_metadata, other).result(timeout=5).sha == first
            finally:
                resume.set()
            assert pushing.result()["state"] == "pushed"
        assert git(remote, "rev-parse", "refs/heads/manual") == first
        assert execute_source_push(runtime, manual.operation_id)["pushed_commit"] == first
        assert calls == ["push", "ls-remote"]
        assert execute_source_push(runtime, auto)["state"] == "unknown"
        assert execute_source_push(runtime, auto)["state"] == "unknown"
        views = app.list_pushes(hub.actor, project, repository_id).items
        assert next(view for view in views if view.operation_id == auto).code == "git_push_result_unknown"
        git(remote, "update-ref", "refs/heads/auto", first)
        assert reconcile_pending_push(runtime, datetime.now(UTC))["pushed_commit"] == first
        assert execute_source_push(runtime, auto)["pushed_commit"] == first
        assert reconcile_pending_push(runtime, datetime.now(UTC)) is None
        assert calls[2:] == ["push", "ls-remote", "ls-remote", "ls-remote"]
    print("手动和自动推送都只发送指定提交。推送等待期间另一项目可读，超时按原操作查询远端，没有重推。")


if __name__ == "__main__":
    with isolated_hub() as (fixture, session), services(fixture, session) as hub:
        check(hub)
