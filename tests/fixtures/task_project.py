"""把 PRE-02 的静态站点导入临时 Hub，生成可以重复提交的开发请求。"""

from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import select

from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.bootstrap_hooks import register_all_hooks
from modules.execution import engineering_registry as registry

register_all_hooks()
from modules.projects.tables import projects
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.tasks.requests import CreateProjectTask
from tests.fixtures.samples.__main__ import export, git, start
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import

PROJECT = "handbook"


@contextmanager
def task_project(hub):
    repo = hub.directory / "static-site"
    export(repo, "static-site", "site")
    export(repo, "static-site/delivery")
    start(repo)
    # 复用观星手册的外部导入用例。它从 dev 拉取同一份提交。
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    assert source.source_ref.revision == git(repo, "rev-parse", "main")

    config = UpsertModelConfigRequest(
        config_id="start-check", display_name="离线启动检查", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="config",
    )
    assert code == 201, saved.code
    with hub.api.normal.connect() as db:
        revision = db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT))
    with engineering(hub) as executor, patch.object(registry, "EngineeringRegistry", return_value=executor.registry):
        yield CreateProjectTask(
            title="更新观星手册", goal="给首页增加观测地点说明", budget={"amount": "1", "currency": "USD"},
            expected_project_revision=revision, source_ref=source.source_ref,
            resource_policy="project-development", human_test="disabled",
        )
