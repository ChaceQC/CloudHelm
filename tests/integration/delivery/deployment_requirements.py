"""在临时 PostgreSQL 和托管 Git 中核对部署要求查询。无需网络、模型或常驻服务。"""

import subprocess
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource, _authenticated_actor
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.operations.repair_source import register_task_commit
from modules.projects.commands import ProjectApplication
from modules.projects.source_commands import SourceImportApplication
from modules.workspaces.git_url_import import ExternalGitSourceImporter
from packages.contracts.identity.sessions import CreateUserRequest, IssueSessionRequest
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.samples.static_site import prepare


def _import(hub, repo, *, source_prefix=""):
    project = ProjectApplication(hub.api.normal).create_project(
        hub.actor, CreateProjectApiRequest(project_id="handbook", name="观星手册"), idempotency_key="project",
    ).body.project
    source = SourceImportApplication(hub.api.normal, hub.api.control).import_git_repository(
        hub.actor, project.project_id, ImportGitSourceRequest(expected_project_revision=project.revision,
            repository_url="https://example.invalid/handbook.git", git_ref="dev", source_prefix=source_prefix),
        idempotency_key="source",
    ).body
    executor = SourceImportApplication(hub.worker.normal, hub.worker.control)
    with closing(ExternalGitSourceImporter(hub.directory / "git", executor.resolve_import_operation)) as importer:
        # 只替换测试的传输地址，保留 Git fetch、导入核对和登记事件。
        def local_git(args, *, cwd):
            if args[0] == "fetch":
                args[-2] = str(repo)
            return subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", umask=0o077)

        with patch.object(importer, "_run_git", local_git):
            assert importer.import_repository(source.operation_id).state == "published"
        return executor.finish_import(source.operation_id, importer)


def _check_reports(hub, outsider):
    repo = hub.directory / "handbook"
    prepare(repo)
    original = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, encoding="utf-8").strip()
    (repo / "cloudhelm.project.json").write_text('{\n  "compose_path": }', encoding="utf-8")
    (repo / "compose.yaml").write_text("""services:
  site:
    build: site
    ports: ["127.0.0.1:58120:8080"]
    privileged: true
    environment:
      LABEL: do-not-echo
""", encoding="utf-8")
    (repo / "compose.dev.yaml").write_text("services:\n  web:\n    volumes: ['./src:/srv']\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "invalid descriptor"], cwd=repo, check=True)
    entry = _import(hub, repo)
    app = import_module("services.hub-api.app").create_app()
    installation = SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid")
    app.state.runtime = SimpleNamespace(pools=hub.api, agents=SimpleNamespace(engineering_registration=None),
                                        preview_environments=SimpleNamespace(installation=installation))
    actor = import_module("services.hub-api.auth").control_actor
    app.dependency_overrides[actor] = lambda: hub.actor
    route = f"/api/projects/handbook/source-imports/{entry.operation_id}/deployment-requirements"
    registry = import_module("services.dev-runner.engineering_registry")
    storage = SimpleNamespace(git_root=hub.directory / "git")
    with closing(TestClient(app)) as client, patch.object(registry.EngineeringRegistry, "admit",
                                                         return_value=nullcontext(storage)):
        unknown = client.post(route, json={"commit": original})
        assert unknown.status_code == 404 and unknown.json()["code"] == "source_commit_not_registered", unknown.status_code
        assert client.post(route, json={"compose_path": "../outside.yaml"}).status_code == 422
        with UnitOfWork(hub.api.normal) as uow:
            auth = authorize_current(uow, hub.actor, AuthoritativeResource("handbook", "project", "handbook"),
                                     "fact.archive")
            register_task_commit(uow.connection, "handbook", entry.source_ref.object_id, original,
                                 datetime.now(UTC), auth.envelope)
        first = client.post(route, json={"commit": original}).json()
        assert first["commit"] == original and first["descriptor_status"] == "missing"
        assert "suggested_descriptor" in first
        assert first["application_dirs"] == ["site"] and not first["services"]
        assert first["dependency_files"] == ["site/package-lock.json", "site/package.json"]
        draft = client.post(route, json={"commit": original, "compose_path": "site/compose.yaml",
                                         "compose_draft": "services:\n  site:\n    build: .\n"}).json()
        assert draft["selection"] == "draft" and draft["services"][0]["name"] == "site"
        assert "build_dockerfile_missing" in {issue["code"] for issue in draft["issues"]}
        assert client.post(route, json={"commit": original}).json() == first
        second = client.post(route, json={}).json()
        assert second["commit"] == entry.source_ref.revision and second["descriptor_status"] == "invalid"
        assert second["selection"] == "none" and set(second["registered_commits"]) == {original, second["commit"]}
        assert any(i["code"] == "descriptor_invalid_json" and "第 2 行" in i["message"] for i in second["issues"])
        manual = client.post(route, json={"compose_path": "compose.yaml"})
        assert "do-not-echo" not in manual.text
        view = manual.json()
        assert view["selection"] == "manual" and view["descriptor_status"] == "invalid"
        assert view["services"] == [{"name": "site", "image_source": "build",
                                     "depends_on": [], "ports": ["127.0.0.1:58120:8080"]}]
        assert any(i["field"].startswith("$.services.site") and i["code"] == "unsupported_compose_feature" for i in view["issues"])
        dev = client.post(route, json={"compose_path": "compose.dev.yaml"}).json()
        assert any(i["field"] == "$.services.web.volumes[0]" and i["code"] == "bind_mount_or_device_unsupported"
                   for i in dev["issues"])
        hidden = client.post(route, json={"compose_path": ".env"})
        assert ".env" not in hidden.text and any(i["code"] == "compose_restricted" for i in hidden.json()["issues"])
        app.dependency_overrides[actor] = lambda: outsider
        assert client.post(route, json={}).status_code == 403


if __name__ == "__main__":
    with isolated_hub() as (fixture, session), services(fixture, session) as hub:
        engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        try:
            identity = IdentityMaintenance(engine)
            identity.create_user(CreateUserRequest(user_id="outsider", display_name="非项目成员"))
            issued = identity.issue_session(IssueSessionRequest(user_id="outsider",
                credential_file=str(fixture.runtime_dir / "outsider-session")))
        finally:
            engine.dispose()
        _check_reports(hub, _authenticated_actor("outsider", issued.session_id, 1))
    print("已验证登记提交切换、描述缺失和无效、手动检查、执行限制、路径与权限。")
