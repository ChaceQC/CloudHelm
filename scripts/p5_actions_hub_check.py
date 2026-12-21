"""用空库、真实项目导入和 Hub API 核对 Actions。GitHub 端只走内存传输。"""

from contextlib import ExitStack, closing
from importlib import import_module
import json
import os
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap import IdentityMaintenance, _insert_session
from modules.identity.tables import audit_records
from modules.integration import github_actions
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workflow.recovery import current_task_inventory, inspect_hub, isolate_restored_hub
from modules.workspaces.source_import import ReferenceSourceImporter
from packages.contracts.p1.github_actions import MAX_LOOKUPS
from packages.contracts.p1.identity_requests import CreateProjectApiRequest, CreateUserRequest
from packages.contracts.p1.source_requests import ImportReferenceSourceRequest
from scripts.p4_sessions_fixture import PROJECT, ROOT, client_for, isolated_hub, services

PROJECT_PATH = f"/api/projects/{PROJECT}"
PATH = PROJECT_PATH + "/github-actions"


def import_notes(hub):
    project = ProjectApplication(hub.api.normal).create_project(hub.actor, CreateProjectApiRequest(
        project_id=PROJECT, name="便签"), idempotency_key="project").body.project
    sources = SourceImportApplication(hub.api.normal, hub.api.control)
    accepted = sources.import_reference(hub.actor, PROJECT,
        ImportReferenceSourceRequest(expected_project_revision=project.revision), idempotency_key="import")
    assert accepted.status_code == 202
    operation_id = accepted.body.operation_id
    worker = SourceImportApplication(hub.worker.normal, hub.worker.control)
    with closing(ReferenceSourceImporter(hub.directory / "git", ROOT, worker.resolve_import_operation)) as importer:
        importer.import_reference(operation_id)
        registered = worker.finish_import(operation_id, importer)
    return registered.source_ref.revision


class Github:
    def __init__(self, commit):
        repo = {"full_name": "example/notes"}
        self.run = dict(id=5000000001, workflow_id=9, head_sha=commit, repository=repo, head_repository=repo,
                        event="workflow_dispatch", display_title="便签", status="queued", conclusion=None)
        self.calls = []
        self.delivered = []
        self.visible = False

    def respond(self, request):
        path = request.url.path.removeprefix("/repos/example/notes/")
        self.calls.append((request.method, path))
        if request.method == "POST":
            assert path == "actions/workflows/9/dispatches"
            self.delivered.append(json.loads(request.content)["inputs"]["cloudhelm_id"])
            self.run["display_title"] = "CloudHelm " + self.delivered[-1]
            if len(self.delivered) == 1:
                raise httpx.ReadTimeout("模拟请求已受理但响应丢失")
            return httpx.Response(204)
        if path.startswith("git/ref/"):
            return httpx.Response(200, json={"ref": "refs/tags/cloudhelm-" + self.run["head_sha"],
                "object": {"type": "commit", "sha": self.run["head_sha"]}})
        if path == "actions/workflows/9/runs":
            runs = [self.run] if self.visible else []
            return httpx.Response(200, json={"total_count": len(runs), "workflow_runs": runs})
        assert path == f"actions/runs/{self.run['id']}"
        return httpx.Response(200, json=self.run)


def _allowed_audits(admin):
    with admin.begin() as db:
        audit = audit_records.c
        return dict(db.execute(select(audit.decision_id, audit.action).where(audit.outcome == "allowed")).all())


def _new_allowed(admin, before):
    return [action for decision_id, action in _allowed_audits(admin).items() if decision_id not in before]


def check_routes(api, headers, github, admin):
    def post(path, key, body, status=200, user="owner"):
        response = api.post(path, json=body, headers=headers[user] | {"Idempotency-Key": key})
        assert response.status_code == status, (path, response.status_code, response.json().get("code"))
        return response.json()

    def grant(actions):
        project = api.get(PROJECT_PATH, headers=headers["owner"]).json()
        post(PROJECT_PATH + "/role-bindings", uuid4().hex, {
            "expected_project_revision": project["revision"], "expected_permission_revision": project["permission_revision"],
            "user_id": "operator", "role": "deployment_approver", "actions": actions,
        })

    def overview(user="owner"):
        response = api.get(PATH, headers=headers[user])
        assert response.status_code == 200, response.status_code
        return response.json()

    assert api.get(PATH, headers=headers["operator"]).status_code == 403
    with patch.dict(os.environ, CLOUDHELM_ACTIONS_COMMIT="b" * 40):
        assert overview()["reason"] == "source_mismatch"
        assert post(PATH + "/link", "bad", {"run_id": 42}, 409)["code"] == "actions_source_mismatch"
    target = overview()["target"]
    dispatch = PATH + "/dispatch"
    with patch.dict(os.environ, CLOUDHELM_ACTIONS_ALLOW_DISPATCH="0"):
        assert not overview()["can_dispatch"]
        post(dispatch, "off", target, 403)
    grant(["resource.read"])
    assert not overview("operator")["can_dispatch"]
    post(dispatch, "read-only", target, 403, "operator")
    assert post(dispatch, "stale", target | {"workflow_id": 10}, 409)["code"] == "actions_target_changed"
    assert not github.calls
    linked = post(PATH + "/link", "link", {"run_id": github.run["id"]}, user="operator")
    assert linked["result"]["state"] == "matched" and linked["correlation_id"] is None
    assert post(PATH + "/link", "link", {"run_id": 10}, 409, "operator")["code"] == "idempotency_digest_conflict"
    grant(["resource.read", "actions.dispatch"])
    assert overview("operator")["can_dispatch"]
    before = _allowed_audits(admin)
    first = post(dispatch, "first", target, user="operator")
    assert _new_allowed(admin, before) == ["actions.dispatch"]
    assert first["result"]["state"] == "manual_review" and first["result"]["reason"] == "missing_run"
    assert (first["dispatch_limit"], first["dispatch_timeout_seconds"], first["lookup_timeout_seconds"]) == (1, 32, 22)
    assert github.calls.count(("GET", "actions/workflows/9/runs")) == MAX_LOOKUPS
    count = len(github.calls)
    before = _allowed_audits(admin)
    assert post(dispatch, "first", target, user="operator") == first
    assert _new_allowed(admin, before) == ["actions.dispatch"]
    assert not overview()["can_dispatch"]
    assert post(dispatch, "second", target, 409)["code"] == "actions_dispatch_active"
    grant(["resource.read"])
    post(dispatch, "first", target, 403, "operator")
    assert len(github.calls) == count
    return first


def refresh(api, owner, github, first, admin):
    path = f"{PATH}/{first['operation_id']}/refresh"
    github.visible = True
    linked = api.post(path, json={}, headers=owner | {"Idempotency-Key": "find"}).json()
    assert linked["operation_id"] == first["operation_id"] and linked["command_id"] != first["command_id"]
    assert linked["run_id"] == github.run["id"] and linked["result"]["status"] == "queued"
    github.run.update(status="completed", conclusion="success", display_title="另一条运行")
    mismatch = api.post(path, json={}, headers=owner | {"Idempotency-Key": "wrong-title"}).json()
    assert mismatch["result"]["reason"] == "run_mismatch"
    assert not api.get(PATH, headers=owner).json()["can_dispatch"]
    github.run.update(display_title="CloudHelm " + first["operation_id"])
    done = api.post(path, json={}, headers=owner | {"Idempotency-Key": "done"}).json()
    assert done["result"]["conclusion"] == "success" and done["revision"] == 5
    assert github.delivered == [first["correlation_id"]]
    assert api.get(PATH, headers=owner).json()["can_dispatch"]
    github.run.update(id=5000000002, status="in_progress", conclusion=None)
    before = _allowed_audits(admin)
    second = api.post(PATH + "/dispatch", json=first["target"], headers=owner | {"Idempotency-Key": "new"}).json()
    assert _new_allowed(admin, before) == ["actions.dispatch"]
    assert second["result"]["status"] == "in_progress" and second["run_id"] == github.run["id"]
    assert github.delivered == [first["correlation_id"], second["correlation_id"]]
    return second


def main():
    with isolated_hub() as source, ExitStack() as stack:
        fixture, _ = source
        with services(*source) as hub:
            commit = import_notes(hub)
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        stack.callback(admin.dispose)
        IdentityMaintenance(admin).create_user(CreateUserRequest(user_id="operator", display_name="工作流操作员"))
        headers = {}
        with UnitOfWork(admin) as uow:
            for user in ("owner", "operator"):
                token = SecretStr(TOKEN_PREFIX + token_urlsafe(32))
                _insert_session(uow, user, uuid4().hex, _token_digest(token), 900)
                headers[user] = {"Authorization": "Bearer " + token.get_secret_value()}

        github = Github(commit)
        transport = httpx.MockTransport(github.respond)
        original = httpx.AsyncClient
        stack.enter_context(patch.object(httpx, "AsyncClient", lambda **kw: original(**(kw | {"transport": transport}))))
        stack.enter_context(patch.object(github_actions, "_token", SecretStr))
        stack.enter_context(patch.object(github_actions, "LOOKUP_INTERVAL_SECONDS", 0))
        stack.enter_context(patch.dict(os.environ, CLOUDHELM_ACTIONS_PROJECT_ID=PROJECT,
            CLOUDHELM_ACTIONS_REPOSITORY="example/notes", CLOUDHELM_ACTIONS_WORKFLOW_ID="9",
            CLOUDHELM_ACTIONS_COMMIT=commit, CLOUDHELM_ACTIONS_ALLOW_DISPATCH="1"))
        app = import_module("services.hub-api.app")
        with TestClient(app.create_app(fixture.settings("api"))) as api:
            first = check_routes(api, headers, github, admin)
        with TestClient(app.create_app(fixture.settings("api"))) as api:
            pending = refresh(api, headers["owner"], github, first, admin)
        count = len(github.calls)
        client = client_for(admin)
        stack.callback(client.destroy)
        with admin.begin() as db:
            audit = audit_records.c
            denials = db.scalars(select(audit.action).where(audit.outcome == "denied")).all()
            assert sorted(denials) == ["actions.dispatch"] * 3 + ["resource.read"]
            current = current_task_inventory(db)
            assert "github_actions" in current.operations
            isolate_restored_hub(db, installation_id=fixture.baseline.installation_id)
        with admin.begin() as db:
            report = inspect_hub(db, client, current_tasks=current)
            assert report["blockers"] == {"backup_verification_missing": True}
            assert report["pending_actions"] == [{key: pending[key] for key in
                ("operation_id", "project_id", "target", "correlation_id", "run_id", "result")}]
        try:
            with TestClient(app.create_app(fixture.settings("api"))):
                raise AssertionError("隔离中的 Hub 不应接受请求")
        except app.ApiStartupError as exc:
            assert str(exc) == "database_recovery_gate_closed"
        assert len(github.calls) == count
    print("Actions 空库检查通过，提交", commit, "，两次触发，4 条拒绝审计，重启仅查询，隔离盘点 1 条未决、零外发。")


if __name__ == "__main__":
    main()
