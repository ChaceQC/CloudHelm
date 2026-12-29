"""独立源码验证（commands/acceptance/ai_review）、验收列表与直接交付增强测试套件。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import importlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
from sqlalchemy import func, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.artifacts.content_store import ArtifactStore
from modules.builds.commands import BuildApplication
from modules.builds.definition import definition_for_source_revision
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import deployment_plans
from modules.orchestration.delivery_handlers import register_delivery_autopilot_handlers
from modules.projects.commands import ProjectApplication
from modules.projects.tables import project_deliveries, projects
from modules.queries.delivery_progress import delivery_progress_in_uow
from modules.releases.commands import ReleaseApplication
from modules.releases.source_verification_ai import build_readonly_review_context
from modules.releases.source_verification_runner import execute_source_verification
from modules.releases.tables import release_validations, releases, source_acceptances, source_verifications
from modules.releases.validation import execute_release_validation
from modules.repositories.commands import RepositoryApplication
from modules.workflow.autopilot import (
    AutopilotRuntime,
    clear_autopilot_handlers,
    run_autopilot_job,
)
from modules.workflow.version import SOURCE_VERIFICATION_WORKFLOW, WORKFLOW_QUEUES, queue_for
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workspaces.tables import workspaces
from packages.contracts.agent.model_configs import (
    CustomModelPricing,
    CustomModelSpec,
    UpsertModelConfigRequest,
)
from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.execution.protocol import LIFECYCLE_PROTOCOL, ExecutorReceipt
from packages.contracts.projects.settings import CreateProjectApiRequest
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from packages.contracts.releases.source_verifications import StartSourceVerificationRequest
from packages.contracts.releases.validations import (
    RecordSourceAcceptanceRequest,
    StartProjectDeliveryRequest,
)
from tests.fixtures.hub import isolated_hub, services
from tests.fixtures.runner import configuration as runner_configuration
from tests.fixtures.workspace import TemporaryRegistry, engineering
from tests.integration.execution.resource_access import register_host
from tests.integration.queries._support import create_secret_key_file
from tests.integration.releases.source_build_and_release import (
    COMPOSE_AUTO_V1,
    SAMPLE_DOCKERFILE,
    _complete_build_in_hub,
    _execute_import_or_fetch,
    _init_git_repo,
    _publish_oci_to_store,
)

API_SCHEMA = importlib.import_module("services.hub-api.contracts").API_SCHEMA_REVISION
AUTH_MOD = importlib.import_module("services.hub-api.auth")
LIMITS_MOD = importlib.import_module("services.dev-runner.resource_limits")
REMOTE_VAL_MOD = importlib.import_module("services.remote-agent.release_validation")
RESOURCE_CHANNEL_MOD = importlib.import_module("services.dev-runner.resource_channel")
WORKER_RUNTIME_MOD = importlib.import_module("services.hub-worker.runtime")

DESCRIPTOR_COMMANDS_APP = {
    "schema_revision": "project-descriptor-r2",
    "project_kind": "api-service",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {
        "mode": "commands",
        "commands": [
            {
                "id": "unit-check",
                "command": ["python3", "test_ok.py"],
                "working_dir": ".",
                "timeout_seconds": 30,
            }
        ],
    },
}

DESCRIPTOR_COMMANDS_ONLY_NO_DOCKER = {
    "schema_revision": "project-descriptor-r2",
    "project_kind": "script-lib",
    "compose_path": "compose.yaml",
    "preview": {"mode": "none"},
    "acceptance": {
        "mode": "commands",
        "commands": [
            {
                "id": "script-check",
                "command": ["python3", "check_script.py"],
                "working_dir": ".",
                "timeout_seconds": 30,
            }
        ],
    },
}


def test_contracts_and_queue_invariants() -> list[str]:
    """纯内存验证契约约束、DBOS 队列复用与只读 AI 审查脱敏上下文。"""
    passed: list[str] = []

    # 1. StartSourceVerificationRequest 校验
    try:
        StartSourceVerificationRequest(source_revision_id="srev-1", mode="commands", commands=())
    except ValidationError:
        pass
    else:
        raise AssertionError("commands 模式缺少命令列表时应拒绝")

    try:
        StartSourceVerificationRequest(
            source_revision_id="srev-1",
            mode="acceptance",
            commands=("echo hi",),
        )
    except ValidationError:
        pass
    else:
        raise AssertionError("非 commands 模式传入 commands 时应拒绝")

    req_cmd = StartSourceVerificationRequest(
        source_revision_id="srev-1",
        mode="commands",
        commands=("python3 -m unittest",),
    )
    assert req_cmd.mode == "commands" and req_cmd.commands == ("python3 -m unittest",)

    req_ai = StartSourceVerificationRequest(
        source_revision_id="srev-1",
        mode="ai_review",
        prompt="重点排查认证与注入风险",
        model_config_id="cfg-1",
    )
    assert req_ai.mode == "ai_review" and req_ai.prompt == "重点排查认证与注入风险"

    # 2. StartProjectDeliveryRequest 默认值与新参数校验
    default_deliv = StartProjectDeliveryRequest(source_revision_id="srev-1")
    assert default_deliv.stop_after == "deploy"
    assert default_deliv.auto_run_acceptance is True

    release_only_deliv = StartProjectDeliveryRequest(
        source_revision_id="srev-1",
        stop_after="release",
        auto_run_acceptance=False,
    )
    assert release_only_deliv.stop_after == "release"
    assert release_only_deliv.auto_run_acceptance is False

    # 3. 确认未新增任何 DBOS 队列，且独立源码验证复用 validation 队列
    assert queue_for(SOURCE_VERIFICATION_WORKFLOW) == "validation"
    assert WORKFLOW_QUEUES[SOURCE_VERIFICATION_WORKFLOW] == "validation"
    assert "validation" in WORKER_RUNTIME_MOD.WORKER_QUEUES
    assert len(WORKER_RUNTIME_MOD.WORKER_QUEUES) == 10, WORKER_RUNTIME_MOD.WORKER_QUEUES

    # 4. 只读 AI 审查上下文跳过 .env 并脱敏密钥
    ctx_text, total_files, included = build_readonly_review_context(
        {
            ".env": b"API_SECRET=super-secret-value-123456\n",
            "app.py": b"TOKEN = 'sk-live-secret-1234567890abcdef'\nprint('ok')\n",
            "README.md": b"# Demo\n",
        },
        commit_sha="a" * 40,
        branch="refs/heads/main",
        source_revision_id="srev-demo",
        focus_prompt="检查硬编码凭据",
    )
    assert total_files == 2
    assert ".env" not in included and ".env" not in ctx_text
    assert "super-secret-value-123456" not in ctx_text
    assert "sk-live-secret-1234567890abcdef" not in ctx_text
    assert "[REDACTED]" in ctx_text
    assert "检查硬编码凭据" in ctx_text
    passed.append("contracts_queue_and_readonly_ai_context")
    return passed


def _build_api_client(hub, *, delivery_app: DeliveryApplication, registry_reg):
    app = importlib.import_module("services.hub-api.app").create_app()
    repo_app = RepositoryApplication(
        hub.api.normal,
        hub.api.control,
        enqueue_operation=None,
        engineering_registration=registry_reg,
    )
    build_app = BuildApplication(hub.api.normal, hub.api.control, enqueue_operation=None)
    release_app = ReleaseApplication(
        hub.api.normal,
        hub.api.control,
        enqueue_build=None,
        enqueue_validation=None,
        autopilot_client=hub.client,
        engineering_registration=registry_reg,
    )
    app.state.runtime = SimpleNamespace(
        pools=hub.api,
        client=hub.client,
        projects=ProjectApplication(hub.api.normal),
        tasks=hub.tasks,
        repositories=repo_app,
        builds=build_app,
        releases=release_app,
        delivery=delivery_app,
        preview_environments=SimpleNamespace(
            installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
        ),
        sync_epoch="src-ver-test-epoch",
    )
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA}), app.state.runtime


def _run_mocked_release_validation(hub, operation_id: str, process_runner, backing_runner):
    receipts: dict[str, ExecutorReceipt] = {}

    class _Channel:
        def __init__(self, registration):
            self.registration = registration

        def accept(self, request, *, backend):
            self.request = request
            receipts[request.identity.reservation_id] = ExecutorReceipt(
                protocol_revision=LIFECYCLE_PROTOCOL,
                identity=request.identity,
                request_digest=request.request_digest,
                sequence=1,
                state="accepted",
            )

        def start(self, key, check):
            check()
            receipts[key] = receipts[key].model_copy(update={
                "sequence": 2,
                "state": "running",
                "process_binding": LIMITS_MOD.process_binding(self.request),
            })

        def query(self, key):
            return receipts.get(key)

        def stop(self, key):
            cur = receipts.get(key)
            if cur is None:
                return
            receipts[key] = cur.model_copy(update={
                "sequence": cur.sequence + 1,
                "state": "stopped",
                "disk_reclaimed": True,
                "disk_remaining_bytes": 0,
                "evidence": {
                    "process_group_removed": True,
                    "runtime_tmpfs_reclaimed": True,
                    "backing_owner_retained": True,
                },
            })

    def _fake_container_run(resources, storage, group, run_id, build, configuration: ComposeEnvironmentConfig, progress):
        from modules.compose.validation_recipe import delivery_digest

        progress("service_update")
        artifacts = {item.role: item for item in build.content.artifacts}
        started_at = datetime.now(UTC) - timedelta(seconds=35)
        finished_at = datetime.now(UTC) - timedelta(seconds=2)
        services_state = {
            role: ObservedService(
                manifest_digest=art.manifest_digest,
                config_digest=art.config_digest,
                loaded_image_id=art.config_digest,
                docker_identity_kind="oci_config",
                state="running",
            )
            for role, art in artifacts.items()
        }
        return {
            "step_input_digests": {"artifact_prepare": delivery_digest({"op": operation_id, "step": "prepare"})},
            "archive_digests": {role: art.archive_digest for role, art in artifacts.items()},
            "configuration_digest": delivery_digest(configuration),
            "database_postchecks": (),
            "state": EnvironmentState(
                environment_revision=1,
                config_revision_id=configuration.config_revision_id,
                services=services_state,
            ).model_dump(mode="json"),
            "health_started_at": started_at.isoformat(),
            "health_finished_at": finished_at.isoformat(),
            "health_samples": 3,
        }

    with engineering(hub) as worker_rt:
        worker_rt.resources._configuration = lambda: (process_runner, backing_runner)
        worker_rt.registry.storage.archive_root = hub.directory / "artifacts"
        worker_rt.registry.storage.admission = SimpleNamespace(
            directory=hub.directory,
            snapshot=SimpleNamespace(accounted_backing_bytes=backing_runner.maximum.disk_bytes),
        )
        with (
            patch.object(RESOURCE_CHANNEL_MOD, "ResourceChannel", _Channel),
            patch.object(REMOTE_VAL_MOD, "run", side_effect=_fake_container_run),
        ):
            return execute_release_validation(worker_rt, operation_id)


def test_db_source_verifications_acceptances_and_delivery() -> list[str]:
    """在真实隔离 PostgreSQL 与 Git 裸仓上验证全部 API、三模式执行器与直接交付增强。"""
    passed: list[str] = []
    with TemporaryDirectory(prefix="ch-src-ver-") as root:
        root_path = Path(root)
        delivery_key = create_secret_key_file(root_path, "delivery-secret.key")
        model_key = create_secret_key_file(root_path, "model-secret.key")
        with patch.dict(os.environ, {
            "CLOUDHELM_STATE_ROOT": root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
            "CLOUDHELM_MODEL_SECRET_KEY_FILE": str(model_key),
            "CLOUDHELM_TEST_HOST_SECRET": "top-secret-host-env-987654",
        }):
            with isolated_hub() as source, services(*source) as hub:
                fixture, _ = source
                admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
                try:
                    # 1. 注册本地开发 Runner 资源池
                    with UnitOfWork(admin_engine) as uow:
                        process_runner, backing_runner = register_host(
                            uow, runner_configuration().registrations[0], preview=True,
                        )

                    # 2. 创建项目
                    project_id = "src-ver-proj"
                    proj_res = ProjectApplication(hub.api.normal).create_project(
                        hub.actor,
                        CreateProjectApiRequest(project_id=project_id, name="独立源码验证与发布项目"),
                        idempotency_key="create-src-ver-proj",
                    )
                    assert proj_res.status_code == 201, proj_res.body
                    proj_rev = proj_res.body.project.revision

                    registry = TemporaryRegistry(hub.directory)
                    delivery_app = DeliveryApplication(
                        hub.api.normal,
                        hub.api.control,
                        enqueue_deployment=None,
                        autopilot_client=hub.client,
                    )
                    api, api_rt = _build_api_client(
                        hub, delivery_app=delivery_app, registry_reg=registry.registration,
                    )

                    # 3. 导入 Repo A（具备 Compose + Dockerfile + acceptance.commands）
                    repo_a_dir = root_path / "repo-a"
                    _init_git_repo(repo_a_dir, {
                        "compose.yaml": COMPOSE_AUTO_V1,
                        "cloudhelm.project.json": json.dumps(DESCRIPTOR_COMMANDS_APP, ensure_ascii=False, indent=2),
                        "Dockerfile": SAMPLE_DOCKERFILE,
                        "app.py": "def add(a, b):\n    return a + b\n",
                        "test_ok.py": (
                            "import os\n"
                            "from app import add\n"
                            "assert add(2, 3) == 5\n"
                            "assert 'CLOUDHELM_TEST_HOST_SECRET' not in os.environ\n"
                            "print('unit-check passed')\n"
                        ),
                        ".env": "SECRET_KEY=env-file-secret-should-not-leak\n",
                    })
                    imp_a = api_rt.repositories.import_git_repository(
                        hub.actor,
                        project_id,
                        ImportGitSourceRequest(
                            source_kind="git_url",
                            repository_url="https://example.invalid/org/repo-a.git",
                            git_ref="main",
                            expected_project_revision=proj_rev,
                        ),
                        idempotency_key="imp-repo-a",
                    )
                    assert imp_a.status_code == 202, imp_a.body
                    state_a, _, reg_a = _execute_import_or_fetch(hub, imp_a.body.operation_id, repo_a_dir)
                    assert state_a == "registered" and reg_a is not None
                    rev_a = reg_a.source_revision_id

                    # 4. 导入 Repo B（仅 acceptance.commands，无 Dockerfile 与 Compose）
                    with hub.api.control.connect() as conn:
                        proj_rev = int(conn.scalar(
                            select(projects.c.revision).where(projects.c.project_id == project_id)
                        ))
                    repo_b_dir = root_path / "repo-b"
                    _init_git_repo(repo_b_dir, {
                        "cloudhelm.project.json": json.dumps(
                            DESCRIPTOR_COMMANDS_ONLY_NO_DOCKER, ensure_ascii=False, indent=2,
                        ),
                        "check_script.py": "print('script acceptance ok')\n",
                    })
                    imp_b = api_rt.repositories.import_git_repository(
                        hub.actor,
                        project_id,
                        ImportGitSourceRequest(
                            source_kind="git_url",
                            repository_url="https://example.invalid/org/repo-b.git",
                            git_ref="main",
                            expected_project_revision=proj_rev,
                        ),
                        idempotency_key="imp-repo-b",
                    )
                    assert imp_b.status_code == 202, imp_b.body
                    state_b, _, reg_b = _execute_import_or_fetch(hub, imp_b.body.operation_id, repo_b_dir)
                    assert state_b == "registered" and reg_b is not None
                    rev_b = reg_b.source_revision_id

                    # ------------------------------------------------------------------
                    # 场景 1：mode == "commands"（环境隔离、输出脱敏、失败、超时、查询、幂等）
                    # ------------------------------------------------------------------
                    # 请求命令包含明文令牌时直接被 422 拒绝
                    bad_secret_req = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="commands",
                            commands=("echo Authorization: Bearer sk-leak-token-abcdef1234567890",),
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-cmd-secret-reject"},
                    )
                    assert bad_secret_req.status_code == 422, (bad_secret_req.status_code, bad_secret_req.text)
                    assert bad_secret_req.json()["code"] == "source_verification_sensitive_value"

                    cmd_list = (
                        "python3 test_ok.py",
                        "python3 -c \"print('Authorization: Bearer ' + 'sk-' + 'leak-token-abcdef1234567890')\"",
                    )
                    cmd_start = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="commands",
                            commands=cmd_list,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-cmd-pass"},
                    )
                    assert cmd_start.status_code == 202, (cmd_start.status_code, cmd_start.text)
                    cmd_ver_id = cmd_start.json()["verification_id"]
                    assert cmd_start.json()["status"] == "queued"

                    # 幂等重放返回同一 verification_id
                    cmd_replay = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="commands",
                            commands=cmd_list,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-cmd-pass"},
                    )
                    assert cmd_replay.status_code == 202, (cmd_replay.status_code, cmd_replay.text)
                    assert cmd_replay.json()["verification_id"] == cmd_ver_id

                    # 验证同事务写入 workflow_bindings 且绑定 validation 队列
                    with hub.api.control.connect() as conn:
                        wb = conn.execute(select(workflow_bindings).where(
                            workflow_bindings.c.workflow_id == f"engineering-{cmd_ver_id}",
                        )).mappings().one_or_none()
                    assert wb is not None
                    assert wb["workflow_name"] == SOURCE_VERIFICATION_WORKFLOW
                    assert wb["queue_name"] == "validation"

                    with engineering(hub) as worker_rt:
                        settled_cmd = execute_source_verification(worker_rt, cmd_ver_id)
                    assert settled_cmd.status == "succeeded", settled_cmd
                    assert settled_cmd.error_code is None
                    assert settled_cmd.summary["total_commands"] == 2
                    assert settled_cmd.summary["passed_commands"] == 2
                    assert settled_cmd.output_markdown is not None
                    assert "unit-check passed" in settled_cmd.output_markdown
                    assert "sk-leak-token-abcdef1234567890" not in settled_cmd.output_markdown
                    assert "[REDACTED]" in settled_cmd.output_markdown

                    # 命令失败与超时
                    fail_start = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="commands",
                            commands=("python3 -c 'import sys; sys.exit(2)'",),
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-cmd-fail"},
                    )
                    assert fail_start.status_code == 202
                    with engineering(hub) as worker_rt:
                        settled_fail = execute_source_verification(worker_rt, fail_start.json()["verification_id"])
                    assert settled_fail.status == "failed"
                    assert settled_fail.error_code == "source_verification_command_failed"

                    timeout_start = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="commands",
                            commands=("python3 -c 'import time; time.sleep(5)'",),
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-cmd-timeout"},
                    )
                    assert timeout_start.status_code == 202
                    with engineering(hub) as worker_rt:
                        settled_timeout = execute_source_verification(
                            worker_rt,
                            timeout_start.json()["verification_id"],
                            command_timeout_seconds=1,
                        )
                    assert settled_timeout.status == "failed"
                    assert settled_timeout.error_code == "source_verification_command_timeout"

                    # GET 列表与详情查询
                    list_resp = api.get(
                        f"/api/projects/{project_id}/source-verifications?source_revision_id={rev_a}",
                    )
                    assert list_resp.status_code == 200, list_resp.text
                    listed_ids = [item["verification_id"] for item in list_resp.json()["items"]]
                    assert cmd_ver_id in listed_ids and len(listed_ids) == 3

                    detail_resp = api.get(
                        f"/api/projects/{project_id}/source-verifications/{cmd_ver_id}",
                    )
                    assert detail_resp.status_code == 200, detail_resp.text
                    assert detail_resp.json()["status"] == "succeeded"
                    passed.append("commands_mode_isolation_redaction_failure_timeout_and_queries")

                    # ------------------------------------------------------------------
                    # 场景 2：mode == "acceptance"（无 Docker 构建直接沙箱跑 acceptance.commands）
                    # ------------------------------------------------------------------
                    acc_b_start = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_b,
                            mode="acceptance",
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-acc-b"},
                    )
                    assert acc_b_start.status_code == 202, acc_b_start.text
                    with engineering(hub) as worker_rt:
                        settled_acc_b = execute_source_verification(worker_rt, acc_b_start.json()["verification_id"])
                    assert settled_acc_b.status == "succeeded", settled_acc_b
                    assert settled_acc_b.build_operation_id is None
                    assert settled_acc_b.acceptance_id is None
                    assert settled_acc_b.summary["passed_checks"] == ["script-check"]
                    assert "script acceptance ok" in (settled_acc_b.output_markdown or "")
                    passed.append("acceptance_mode_commands_only_without_docker")

                    # ------------------------------------------------------------------
                    # 场景 3：mode == "ai_review"（未配置模型清晰报错 + 配置模型只读审查）
                    # ------------------------------------------------------------------
                    ai_no_cfg = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="ai_review",
                            prompt="检查核心逻辑",
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-ai-nocfg"},
                    )
                    assert ai_no_cfg.status_code == 202, ai_no_cfg.text
                    with engineering(hub) as worker_rt:
                        settled_ai_nocfg = execute_source_verification(worker_rt, ai_no_cfg.json()["verification_id"])
                    assert settled_ai_nocfg.status == "failed"
                    assert settled_ai_nocfg.error_code == "model_config_required"

                    # 注册一个项目级无鉴权测试模型配置并验证只读 AI 审查成功且未建工作区
                    model_app = ModelConfigApplication(hub.api.normal, hub.api.control, client=hub.client)
                    upsert_status, upsert_res = model_app.upsert_config(
                        hub.actor,
                        UpsertModelConfigRequest(
                            config_id="review-local",
                            display_name="Local Review Model",
                            api_protocol="openai_chat_completions",
                            base_url="https://api.example.com/v1",
                            auth_mode="none",
                            models=(
                                CustomModelSpec(
                                    model_id="reviewer-v1",
                                    pricing=CustomModelPricing(basis="free"),
                                ),
                            ),
                            default_model_name="reviewer-v1",
                            set_as_default=True,
                        ),
                        project_id=project_id,
                        idempotency_key="upsert-review-model",
                    )
                    assert upsert_status == 201, upsert_res

                    captured_prompts: list[str] = []

                    def _mock_model_handler(request: httpx.Request) -> httpx.Response:
                        payload = json.loads(request.content.decode("utf-8"))
                        captured_prompts.append(json.dumps(payload, ensure_ascii=False))
                        return httpx.Response(
                            200,
                            json={
                                "id": "chatcmpl-test",
                                "choices": [
                                    {
                                        "index": 0,
                                        "message": {
                                            "role": "assistant",
                                            "content": "## 代码审查结论\n\n- 风险等级：低\n- `app.py` 逻辑清晰，未见注入风险。\n",
                                        },
                                        "finish_reason": "stop",
                                    }
                                ],
                            },
                        )

                    ai_ok_start = api.post(
                        f"/api/projects/{project_id}/source-verifications",
                        json=StartSourceVerificationRequest(
                            source_revision_id=rev_a,
                            mode="ai_review",
                            prompt="重点关注函数健壮性",
                            model_config_id="review-local",
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "srcver-ai-ok"},
                    )
                    assert ai_ok_start.status_code == 202, ai_ok_start.text
                    with engineering(hub) as worker_rt:
                        worker_rt.ai_review_transport = httpx.MockTransport(_mock_model_handler)
                        settled_ai_ok = execute_source_verification(worker_rt, ai_ok_start.json()["verification_id"])
                    assert settled_ai_ok.status == "succeeded", settled_ai_ok
                    assert settled_ai_ok.error_code is None
                    assert "代码审查结论" in (settled_ai_ok.output_markdown or "")
                    assert settled_ai_ok.summary["model_config_id"] == "review-local"
                    assert settled_ai_ok.summary["files_reviewed"] >= 1
                    assert captured_prompts and "重点关注函数健壮性" in captured_prompts[0]
                    assert "env-file-secret-should-not-leak" not in captured_prompts[0]
                    with hub.api.control.connect() as conn:
                        ws_count = conn.scalar(select(func.count()).select_from(workspaces))
                    assert ws_count == 0
                    passed.append("ai_review_missing_model_and_readonly_review_success")

                    # ------------------------------------------------------------------
                    # 场景 4：为 Repo A 完成一次已核验构建，测试 GET /source-acceptances 与
                    # POST /deliveries(stop_after="release", auto_run_acceptance=False/True)
                    # ------------------------------------------------------------------
                    definition_a = definition_for_source_revision(
                        {
                            "compose.yaml": COMPOSE_AUTO_V1.encode("utf-8"),
                            "cloudhelm.project.json": json.dumps(DESCRIPTOR_COMMANDS_APP).encode("utf-8"),
                            "Dockerfile": SAMPLE_DOCKERFILE.encode("utf-8"),
                            "app.py": b"def add(a, b):\n    return a + b\n",
                            "test_ok.py": b"print('ok')\n",
                        },
                        platform="linux/amd64",
                    )
                    build_res = api_rt.builds.request(
                        hub.actor,
                        project_id,
                        RequestBuildRequest(
                            source_kind="source_revision",
                            source_revision_id=rev_a,
                            definition=definition_a,
                            build_args={},
                        ),
                        idempotency_key="build-repo-a-1",
                    )
                    assert build_res.status_code == 202, build_res.body
                    build_op_a = build_res.body.operation_id

                    hub_artifacts_dir = hub.directory / "artifacts"
                    hub_artifacts_dir.mkdir(mode=0o700, exist_ok=True)
                    with ArtifactStore(hub_artifacts_dir) as store:
                        api_content, _ = _publish_oci_to_store(store, root_path, "srcver-repo-a-api")
                        _complete_build_in_hub(hub, store, build_op_a, {"api": api_content})

                    # 4.1 初始 GET /source-acceptances 为空
                    empty_acc = api.get(
                        f"/api/projects/{project_id}/source-acceptances?source_revision_id={rev_a}",
                    )
                    assert empty_acc.status_code == 200, empty_acc.text
                    assert empty_acc.json() == {"items": []}

                    # 4.2 auto_run_acceptance=False + stop_after="release" 保持显式等待人工验收
                    deliv_manual = api.post(
                        f"/api/projects/{project_id}/deliveries",
                        json=StartProjectDeliveryRequest(
                            source_revision_id=rev_a,
                            stop_after="release",
                            auto_run_acceptance=False,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "deliv-manual-acc"},
                    )
                    assert deliv_manual.status_code == 202, deliv_manual.text
                    manual_body = deliv_manual.json()
                    assert manual_body["binding_ids"] == []
                    assert manual_body["stop_after"] == "release"
                    assert manual_body["auto_run_acceptance"] is False
                    assert manual_body["source_verification_id"] is None
                    assert manual_body["status"] == "waiting_user"

                    # 4.3 auto_run_acceptance=True + stop_after="release"（即使请求带了 binding_ids 也强制清空）
                    deliv_auto = api.post(
                        f"/api/projects/{project_id}/deliveries",
                        json=StartProjectDeliveryRequest(
                            source_revision_id=rev_a,
                            binding_ids=("ignored-env-binding",),
                            stop_after="release",
                            auto_run_acceptance=True,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "deliv-auto-release-only"},
                    )
                    assert deliv_auto.status_code == 202, deliv_auto.text
                    auto_body = deliv_auto.json()
                    delivery_id = auto_body["delivery_id"]
                    auto_ver_id = auto_body["source_verification_id"]
                    assert auto_body["binding_ids"] == []
                    assert auto_body["stop_after"] == "release"
                    assert auto_body["auto_run_acceptance"] is True
                    assert auto_body["status"] == "accepted"
                    assert auto_ver_id is not None
                    assert auto_body["reused_build_operation_id"] == build_op_a

                    # 确认 project_deliveries.policy_json 仍可被 delivery_progress_in_uow 正常解析
                    with UnitOfWork(hub.api.control) as uow:
                        progress_view = delivery_progress_in_uow(uow, hub.actor, project_id, delivery_id)
                        assert progress_view.delivery_id == delivery_id
                        assert progress_view.binding_ids == ()

                    # 4.4 执行自动拉起的 source_verification(mode="acceptance") -> 自动写 SourceAcceptance + 唤醒交付
                    with engineering(hub) as worker_rt:
                        settled_auto_ver = execute_source_verification(worker_rt, auto_ver_id)
                    assert settled_auto_ver.status == "succeeded", settled_auto_ver
                    assert settled_auto_ver.build_operation_id == build_op_a
                    assert settled_auto_ver.acceptance_id is not None
                    assert settled_auto_ver.delivery_id == delivery_id

                    # 验证 GET /source-acceptances（无过滤、按 source_revision_id、按 build_operation_id）
                    acc_list_rev = api.get(
                        f"/api/projects/{project_id}/source-acceptances?source_revision_id={rev_a}",
                    )
                    assert acc_list_rev.status_code == 200, acc_list_rev.text
                    acc_items = acc_list_rev.json()["items"]
                    assert len(acc_items) == 1
                    assert acc_items[0]["acceptance_id"] == settled_auto_ver.acceptance_id
                    assert acc_items[0]["status"] == "passed"
                    assert acc_items[0]["passed_checks"] == ["unit-check"]

                    acc_list_build = api.get(
                        f"/api/projects/{project_id}/source-acceptances?build_operation_id={build_op_a}",
                    )
                    assert acc_list_build.status_code == 200
                    assert [item["acceptance_id"] for item in acc_list_build.json()["items"]] == [
                        settled_auto_ver.acceptance_id,
                    ]

                    # 再手动登记一条验证列表倒序返回
                    manual_acc = api.post(
                        f"/api/projects/{project_id}/source-acceptances",
                        json=RecordSourceAcceptanceRequest(
                            source_revision_id=rev_a,
                            build_operation_id=build_op_a,
                            status="passed",
                            required_checks=("unit-check",),
                            passed_checks=("unit-check",),
                            summary="manual record",
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "manual-acc-2"},
                    )
                    assert manual_acc.status_code == 201, manual_acc.text
                    acc_list_two = api.get(
                        f"/api/projects/{project_id}/source-acceptances?source_revision_id={rev_a}",
                    )
                    assert acc_list_two.status_code == 200
                    assert len(acc_list_two.json()["items"]) == 2
                    assert acc_list_two.json()["items"][0]["acceptance_id"] == manual_acc.json()["acceptance_id"]
                    passed.append("source_acceptances_list_and_auto_record")

                    # 4.5 续推 autopilot: delivery.advance_source -> release_validation -> delivery.after_release_validation -> Release（不建部署计划）
                    clear_autopilot_handlers()
                    register_delivery_autopilot_handlers()
                    with hub.api.control.connect() as conn:
                        wake_wf_id = conn.scalar(select(autopilot_jobs.c.workflow_id).where(
                            autopilot_jobs.c.project_id == project_id,
                            autopilot_jobs.c.action == "delivery.advance_source",
                            autopilot_jobs.c.subject_id == delivery_id,
                            autopilot_jobs.c.trigger_kind == "source_verification_passed",
                        ))
                    assert wake_wf_id is not None

                    with engineering(hub) as worker_rt:
                        ap_rt = AutopilotRuntime(
                            engine=hub.worker.normal,
                            control_engine=hub.worker.control,
                            client=hub.client,
                            tasks=hub.tasks,
                            engineering=worker_rt,
                        )
                        wake_res = run_autopilot_job(
                            hub.worker.normal, hub.worker.control, hub.client, wake_wf_id, runtime=ap_rt,
                        )
                    assert (wake_res["state"], wake_res["reason_code"]) == (
                        "waiting_external",
                        "release_validation_queued",
                    ), wake_res

                    with hub.api.control.connect() as conn:
                        rv_op_id = conn.scalar(select(release_validations.c.operation_id).where(
                            release_validations.c.project_id == project_id,
                            release_validations.c.delivery_id == delivery_id,
                        ))
                    assert rv_op_id is not None

                    rv_settled = _run_mocked_release_validation(hub, rv_op_id, process_runner, backing_runner)
                    assert rv_settled.state == "succeeded", rv_settled

                    with hub.api.control.connect() as conn:
                        after_rv_wf_id = conn.scalar(select(autopilot_jobs.c.workflow_id).where(
                            autopilot_jobs.c.project_id == project_id,
                            autopilot_jobs.c.action == "delivery.after_release_validation",
                            autopilot_jobs.c.subject_id == delivery_id,
                        ))
                    assert after_rv_wf_id is not None

                    with engineering(hub) as worker_rt:
                        ap_rt = AutopilotRuntime(
                            engine=hub.worker.normal,
                            control_engine=hub.worker.control,
                            client=hub.client,
                            tasks=hub.tasks,
                            engineering=worker_rt,
                        )
                        after_rv_res = run_autopilot_job(
                            hub.worker.normal, hub.worker.control, hub.client, after_rv_wf_id, runtime=ap_rt,
                        )
                    assert (after_rv_res["state"], after_rv_res["reason_code"]) == (
                        "completed",
                        "release_created",
                    ), after_rv_res

                    # 严格校验：已生成 Release 并回填 delivery.release_id，但未入队任何部署准备且零部署计划！
                    with hub.api.control.connect() as conn:
                        deliv_row = conn.execute(select(project_deliveries).where(
                            project_deliveries.c.delivery_id == delivery_id,
                        )).mappings().one()
                        assert deliv_row["release_id"] is not None
                        assert deliv_row["binding_ids"] == []
                        rel_exists = conn.scalar(select(releases.c.release_id).where(
                            releases.c.release_id == deliv_row["release_id"],
                        ))
                        assert rel_exists == deliv_row["release_id"]
                        prepare_jobs = conn.scalar(select(func.count()).select_from(autopilot_jobs).where(
                            autopilot_jobs.c.project_id == project_id,
                            autopilot_jobs.c.action == "release.prepare_deployments",
                        ))
                        assert prepare_jobs == 0
                        plan_count = conn.scalar(select(func.count()).select_from(deployment_plans).where(
                            deployment_plans.c.project_id == project_id,
                        ))
                        assert plan_count == 0
                        sv_count = conn.scalar(select(func.count()).select_from(source_verifications).where(
                            source_verifications.c.project_id == project_id,
                        ))
                        assert sv_count >= 6
                        sa_count = conn.scalar(select(func.count()).select_from(source_acceptances).where(
                            source_acceptances.c.project_id == project_id,
                        ))
                        assert sa_count == 2
                    passed.append("delivery_auto_acceptance_and_stop_after_release_e2e")
                finally:
                    clear_autopilot_handlers()
                    admin_engine.dispose()
                    artifacts_dir = hub.directory / "artifacts"
                    if artifacts_dir.exists():
                        for cur, dirs, files in os.walk(artifacts_dir, topdown=True):
                            cur_path = Path(cur)
                            try:
                                os.chmod(cur_path, 0o700)
                            except OSError:
                                pass
                            for name in files:
                                try:
                                    os.chmod(cur_path / name, 0o600)
                                except OSError:
                                    pass
                            for name in dirs:
                                try:
                                    os.chmod(cur_path / name, 0o700)
                                except OSError:
                                    pass
    return passed


def main() -> int:
    passed = []
    passed.extend(test_contracts_and_queue_invariants())
    passed.extend(test_db_source_verifications_acceptances_and_delivery())
    print(json.dumps({
        "status": "passed",
        "method": "source-verifications-and-delivery-enhancements",
        "cases": passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
