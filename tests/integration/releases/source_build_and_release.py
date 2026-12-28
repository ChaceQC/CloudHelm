"""源码版本、独立构建、制品路由、发布验证与顺序交付端到端集成验证套件。

在真实隔离 PostgreSQL 临时库 + 隔离 Git 裸仓 + 本地/节点 OCI 制品库 + 真实 DBOS 队列上，
端到端验证 6 组核心场景：
1. 仓库与源码版本：仓库登记、强推/前移后只读 SourceRevision 读取、跨项目隔离、候选分离、Compose 逐服务清单与 diff、核对失败不覆盖最新可用版本。
2. 独立构建与复用：空项目零任务独立构建（tasks / agent_runs 行数为 0）、相同输入复用与 build_args 变更隔离、candidate 构建入口的任务取消与输入变更校验。
3. 多位置制品与镜像源：多副本位置登记（同机 node_archive_store + hub）、同机/异机路由选择、平台不匹配拒绝、坏副本自动切换与已规划路径失效拒绝、全坏精确报 role+archive_digest、RegistryImageSource 仅标签拒绝及未拉回校验拒绝（registry_artifact_unverified）。
4. 验收与发布验证隔离：直接提交缺少必检项拒绝、独立验收 + 发布验证成功（含隔离测试样本 http://validation.internal）、首次 config-preview 与 prepare_deployment 返回 config_needed 且绝不泄漏测试地址、验收或验证撤销后拒绝创建 Release。
5. 独立 Release 与撤销分流：仅凭 validation_operation_id 创建无任务 Release、不同幂等键同输入去重、无任务 Release 在列表/有效性/收件箱/删除检查/双环境规划审批正常工作、审批后撤销验证证据立刻令 check_approval_current 与 issue_permit 失效、部署失败三路分流及代码返工幂等复用。
6. 双环境顺序交付与待办恢复：双环境 env-a（配齐+预授权）与 env-b（缺外部证书/参数）严格顺序推进、env-a 上线观察通过后推进 env-b 落持久化待办、再发 Release V2 后 V1 待办仍在、在 env-b 采用 V1 配置后唤醒原交付继续部署 V1 而非 V2、仅改普通参数复用原 Release/镜像不重做构建验证。
"""

from __future__ import annotations

import base64
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.locations import (
    check_planned_artifact_routes,
    list_artifact_locations,
    resolve_artifact_delivery_routes,
    verify_registry_artifacts_registered,
)
from modules.artifacts.registry_store import (
    mark_artifact_location_corrupted_in_uow,
    register_artifact_location_in_uow,
    verify_and_disable_corrupted_hub_location,
)
from modules.builds.commands import BuildApplication, resolve_build_operation_in_uow
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import find_reusable_build, read_build_intent
from modules.builds.receipts import (
    register_verified_build_content,
    register_verified_build_observation,
    verify_build_content,
    verify_build_observation,
)
from modules.builds.tables import build_runs
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.delivery import deployment_readiness
from modules.compose.compose_compiler import diff_config_manifests
from modules.delivery.deployment_application import DeliveryApplication, delivery_context
from modules.delivery.deployment_control import check_approval_current
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_plans,
    environment_bindings,
)
from modules.delivery.registry import fetch_and_register_registry_artifact
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_build import register_build_binding
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.identity.actors import _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import release_validations, releases
from modules.releases.validation import execute_release_validation
from modules.compose.validation_recipe import delivery_digest
from modules.repositories.commands import RepositoryApplication
from modules.repositories.operations import SourceImportVerificationError
from modules.repositories.revisions import read_source_revision
from modules.queries.application import QueryApplication
from modules.workflow.engineering_enqueuers import build_enqueuer, engineering_enqueuer
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.common.git_objects import GitObjectStore
from modules.repositories.git_url_import import ExternalGitSourceImporter
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    TimeMapping,
)
from packages.contracts.deployments.preauthorization import (
    EnvironmentAuthorization,
    EnvironmentScope,
    SetEnvironmentAuthorization,
)
from packages.contracts.deployments.prepare import EnvironmentConfigPreview, PrepareDeploymentRequest
from packages.contracts.deployments.records import (
    EnvironmentState,
    ObservedService,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CreateDeploymentReworkRequest,
    CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest,
    CreateReleaseRequest,
)
from packages.contracts.deployments.secrets import (
    CreateEnvironmentConfigFileRequest,
    CreateEnvironmentSecretRequest,
)
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    ExecutorReceipt,
    PoolRegistration,
    RunnerRegistration,
)
from packages.contracts.execution.resources import HostResourcePool, ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.identity.sessions import CreateUserRequest, IssueSessionRequest
from packages.contracts.nodes.remote_channel import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.projects.deployment_requirements import DeploymentRequirements
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.projects.sources import (
    FetchGitSourceRequest,
    ImportGitSourceRequest,
)
from packages.contracts.releases.artifacts import ArtifactContent
from packages.contracts.releases.build_records import (
    BuildArtifactLocator,
    BuildExecutionArtifact,
    BuildExecutionObservation,
    BuildFixedInputs,
    BuildSourceSpec,
    build_artifact_record,
    build_digest,
    compute_variant_digest,
)
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.releases.compose import (
    ComposeEnvironmentConfig,
    EnvironmentConfigFileRef,
)
from packages.contracts.releases.registry import RegistryImageSource
from packages.contracts.releases.validations import (
    RecordSourceAcceptanceRequest,
    ReleaseValidationRecord,
    StartProjectDeliveryRequest,
    StartReleaseValidationRequest,
)
from packages.contracts.tasks.requests import CancelTaskRequest, CreateProjectTask, DeleteTaskRequest
from packages.contracts.tasks.results import InvalidateTaskInputRequest
from packages.contracts.workspaces.requests import (
    CreateWorkspaceRequest,
    MaterializeWorkspaceRequest,
    SubmitWorkspaceCandidateRequest,
)
from tests.contracts.artifact_content import archive as build_tar_archive
from tests.contracts.artifact_content import digest as sha256_bytes
from tests.contracts.artifact_content import encoded as json_encoded
from tests.contracts.artifact_content import descriptor as oci_descriptor
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.runner import configuration as runner_configuration
from tests.fixtures.workspace import TemporaryRegistry, engineering, execute, workspace_guard
from tests.integration.execution.resource_access import register_host

API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
DEFINITION_MOD = import_module("modules.builds.definition")
REGISTRY_MOD = import_module("modules.execution.engineering_registry")
LIMITS_MOD = import_module("services.dev-runner.resource_limits")
REMOTE_VAL_MOD = import_module("services.remote-agent.release_validation")
RESOURCE_CHANNEL_MOD = import_module("services.dev-runner.resource_channel")

DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=64)
HOST_CAPACITY = ResourceVector(memory_mib=2048, cpu_millicores=4000, disk_bytes=8 * 1024**3, pids=512)


# ==============================================================================
# 样本文件构造（C1 / C2 以及场景 6 简化双服务）
# ==============================================================================

COMPOSE_C1 = """\
name: signing-suite
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
      args:
        PUBLIC_API_BASE: "${PUBLIC_API_BASE:-https://cdn.example.invalid}"
        APP_CHANNEL: "stable"
    ports:
      - "127.0.0.1:18080:8080"
    env_file:
      - ".env"
    environment:
      SIGN_API_URL: "${SIGN_API_URL}"
      LOG_LEVEL: "${LOG_LEVEL:-info}"
      API_TOKEN: "${API_SERVICE_TOKEN}"
    secrets:
      - source: client_cert
        target: /run/secrets/client.p12
        mode: "0400"
    configs:
      - source: app_cfg
        target: /etc/app/settings.yaml
        mode: "0444"
    user: "10001:10001"
  jobs:
    build:
      context: .
      dockerfile: Dockerfile
    environment:
      API_TOKEN: "${JOBS_SERVICE_TOKEN}"
      WORKER_MODE: "${WORKER_MODE:-batch}"
    user: "10001:10001"
secrets:
  client_cert:
    file: ./secrets/client.p12
configs:
  app_cfg:
    file: ./config/settings.yaml
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    SIGN_API_URL:
      services: ["api"]
      kind: url
      purpose: "签章服务正式地址"
  secret_refs:
    API_SERVICE_TOKEN:
      services: ["api"]
      kind: env
      target: environment.API_TOKEN
      purpose: "api 调用外部签章服务的令牌"
    JOBS_SERVICE_TOKEN:
      services: ["jobs"]
      kind: env
      target: environment.API_TOKEN
      purpose: "jobs 归档上传的独立外部令牌"
"""

COMPOSE_C2 = COMPOSE_C1.replace(
    '      WORKER_MODE: "${WORKER_MODE:-batch}"\n',
    '      WORKER_MODE: "${WORKER_MODE:-batch}"\n      BATCH_SIZE: "${BATCH_SIZE:-50}"\n',
)

DESCRIPTOR_WITH_ACCEPTANCE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {
        "mode": "http_checks",
        "http_checks": [
            {
                "id": "api-health",
                "service": "api",
                "path": "/health",
                "expected_statuses": [200],
            }
        ],
    },
}

COMPOSE_AUTO_V1 = """\
name: ordered-delivery
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18090:8080"
    environment:
      SIGN_API_URL: "${SIGN_API_URL}"
      LOG_LEVEL: "${LOG_LEVEL:-info}"
    secrets:
      - source: client_cert
        target: /run/secrets/client.p12
        mode: "0400"
    user: "10001:10001"
secrets:
  client_cert:
    file: ./secrets/client.p12
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    SIGN_API_URL:
      services: ["api"]
      kind: url
      purpose: "签章服务正式地址"
"""

DESCRIPTOR_AUTO_NONE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

SAMPLE_DOCKERFILE = "FROM scratch\nCOPY app.py /app/app.py\n"
SAMPLE_ENV_EXAMPLE = "EXTRA_HINT_KEY=demo-value\nSECONDARY_HINT=1\n"


# ==============================================================================
# 通用隔离夹具与辅助函数
# ==============================================================================

class LocalTestRegistry(TemporaryRegistry):
    """把临时目录注入 EngineeringRegistry，同时兼容 git / workspace / archive 访问。"""

    def __init__(self, directory: Path, *, archive_root: Path | None = None):
        super().__init__(directory)
        self.storage = SimpleNamespace(
            git_root=directory / "git",
            workspace_root=directory / "workspaces",
            archive_root=archive_root or (directory / "artifacts"),
            admission=None,
            observe=lambda: SimpleNamespace(allocatable_bytes=16 * 1024**3),
        )

    @contextmanager
    def pin(self):
        with self.admit(0) as storage:
            yield storage


def _run_git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path, files: dict[str, str], *, message: str = "commit C1") -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _run_git(repo_dir, "init", "-b", "main")
    for rel, content in files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    _run_git(repo_dir, "add", ".")
    _run_git(
        repo_dir,
        "-c", "user.name=ReleaseTest",
        "-c", "user.email=release-test@example.invalid",
        "commit", "-m", message,
    )
    return _run_git(repo_dir, "rev-parse", "HEAD")


def _force_push_orphan_commit(repo_dir: Path, files: dict[str, str], *, message: str = "force-push C2") -> str:
    """在源仓库上创建无共同祖先的孤立提交并强推覆盖 main，模拟远端强推改写历史。"""
    _run_git(repo_dir, "checkout", "--orphan", "rewritten-main")
    _run_git(repo_dir, "rm", "-rf", ".")
    for rel, content in files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    _run_git(repo_dir, "add", ".")
    _run_git(
        repo_dir,
        "-c", "user.name=ReleaseTest",
        "-c", "user.email=release-test@example.invalid",
        "commit", "-m", message,
    )
    commit = _run_git(repo_dir, "rev-parse", "HEAD")
    _run_git(repo_dir, "branch", "-f", "main", commit)
    _run_git(repo_dir, "checkout", "main")
    _run_git(repo_dir, "branch", "-D", "rewritten-main")
    return commit


def _commit_update(repo_dir: Path, files: dict[str, str], *, message: str = "update commit") -> str:
    for rel, content in files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    _run_git(repo_dir, "add", ".")
    _run_git(
        repo_dir,
        "-c", "user.name=ReleaseTest",
        "-c", "user.email=release-test@example.invalid",
        "commit", "-m", message,
    )
    return _run_git(repo_dir, "rev-parse", "HEAD")


def _make_oci_archive_bytes(tag_payload: str, *, architecture: str = "amd64") -> bytes:
    """构造完全符合 OCI Image Layout 规范的 tar 归档字节，用于真实 ArtifactStore 校验与登记。"""
    from packages.contracts.releases.artifacts import OCI_CONFIG, OCI_LAYER, OCI_MANIFEST

    layer = build_tar_archive([(f"payload-{tag_payload}.txt", f"cloudhelm-{tag_payload}\n".encode("utf-8"), tarfile.REGTYPE)])
    config = json_encoded({
        "architecture": architecture,
        "os": "linux",
        "config": {"Env": [f"CLOUDHELM_SAMPLE={tag_payload}"]},
        "rootfs": {"type": "layers", "diff_ids": [sha256_bytes(layer)]},
    })
    manifest = json_encoded({
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": oci_descriptor(config, OCI_CONFIG),
        "layers": [oci_descriptor(layer, OCI_LAYER)],
    })
    members = [
        ("oci-layout", json_encoded({"imageLayoutVersion": "1.0.0"}), tarfile.REGTYPE),
        ("index.json", json_encoded({"schemaVersion": 2, "manifests": [oci_descriptor(manifest, OCI_MANIFEST)]}), tarfile.REGTYPE),
        ("blobs/sha256/" + sha256_bytes(manifest)[7:], manifest, tarfile.REGTYPE),
        ("blobs/sha256/" + sha256_bytes(config)[7:], config, tarfile.REGTYPE),
        ("blobs/sha256/" + sha256_bytes(layer)[7:], layer, tarfile.REGTYPE),
    ]
    return build_tar_archive(members)


def _publish_oci_to_store(store: ArtifactStore, scratch_dir: Path, payload_tag: str, *, platform: str = "linux/amd64") -> tuple[ArtifactContent, bytes]:
    arch = "arm64" if platform == "linux/arm64" else "amd64"
    raw = _make_oci_archive_bytes(payload_tag, architecture=arch)
    incoming = scratch_dir / f"incoming-{uuid4().hex}.oci.tar"
    incoming.write_bytes(raw)
    try:
        content = store.publish(incoming, expected_archive_digest=sha256_bytes(raw), expected_platform=platform)
    finally:
        incoming.unlink(missing_ok=True)
    return content, raw


def _create_delivery_secret_key_file(directory: Path) -> Path:
    path = directory / "delivery-secret.key"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(secrets.token_hex(32).encode("ascii"))
    return path


def _build_api_client(hub, *, delivery_app: DeliveryApplication, registry_reg=None):
    """组装挂载全部真实发布路由的 FastAPI TestClient（不触发外部 lifespan）。"""
    app = import_module("services.hub-api.app").create_app()
    auth = import_module("services.hub-api.auth")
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
    agents_proxy = SimpleNamespace(
        engine=hub.api.normal,
        control_engine=hub.api.control,
        client=hub.client,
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
        agents=agents_proxy,
        preview_environments=SimpleNamespace(
            installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
        ),
        sync_epoch="release-pipeline-sync-epoch",
    )
    actor_box = {"actor": hub.actor}
    app.dependency_overrides[auth.control_actor] = lambda: actor_box["actor"]
    app.dependency_overrides[auth.normal_actor] = lambda: actor_box["actor"]
    client = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
    return client, actor_box, app.state.runtime


def _create_project(hub, project_id: str, name: str, *, automation: ProjectAutomationSettings | None = None):
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name, automation=automation),
        idempotency_key=f"create-project-{project_id}",
    )
    assert res.status_code == 201, res.body
    return res.body.project


def _project_revision(hub, project_id: str) -> int:
    from modules.projects.tables import projects

    with hub.api.control.connect() as db:
        return int(db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id)))


def _execute_import_or_fetch(hub, operation_id: str, local_repo: Path, *, tamper_receipt: bool = False):
    """执行 ExternalGitSourceImporter（仅替换本地 git fetch URL）并调用 finish_import / finish_failed。"""
    worker_repos = RepositoryApplication(hub.worker.normal, hub.worker.control)
    with closing(ExternalGitSourceImporter(hub.directory / "git", worker_repos.resolve_import_operation)) as importer:
        def local_git(args, *, cwd=None, timeout=120, credential=None):
            rewritten = list(args)
            if rewritten and rewritten[0] in {"fetch", "ls-remote"}:
                for idx, val in enumerate(rewritten):
                    if isinstance(val, str) and val.startswith("https://example.invalid/"):
                        rewritten[idx] = str(local_repo)
            return subprocess.run(
                ["git", *rewritten],
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                umask=0o077,
                timeout=timeout,
                check=False,
            )

        with patch.object(importer, "_run_git", local_git):
            status = importer.import_repository(operation_id)
            if status.state == "failed":
                code = worker_repos.finish_failed_git_import(operation_id, importer)
                return "failed", code, None
            assert status.state == "published", status
            if tamper_receipt:
                # 故意返回篡改后的 tree_id 触发 verify_published_import 内容核对失败
                bad_receipt = status.receipt.model_copy(update={"tree_id": "0" * 40})
                bad_status = status.model_copy(update={"receipt": bad_receipt})
                with patch.object(importer, "query", return_value=bad_status):
                    try:
                        worker_repos.finish_import(operation_id, importer)
                    except SourceImportVerificationError as exc:
                        return "failed", str(exc), None
                    raise AssertionError("篡改收据 tree_id 后未触发 SourceImportVerificationError")
            registration = worker_repos.finish_import(operation_id, importer)
            return "registered", "source_import_registered", registration


def _complete_build_in_hub(
    hub,
    store: ArtifactStore,
    operation_id: str,
    role_contents: dict[str, ArtifactContent],
    *,
    executor_instance_id: str = "release-local-builder",
) -> None:
    """走真实 resolve_build_operation_in_uow -> verify_build_content -> verify_build_observation -> 事务登记。"""
    with UnitOfWork(hub.worker.control) as uow:
        record = resolve_build_operation_in_uow(uow, operation_id)
    locators = tuple(
        BuildArtifactLocator(role=role, storage_id=content.storage_id)
        for role, content in sorted(role_contents.items())
    )
    verified_content = verify_build_content(record, store, locators, runner_id=executor_instance_id)
    exec_artifacts = tuple(
        BuildExecutionArtifact(
            role=role,
            storage_id=content.storage_id,
            manifest_digest=content.manifest.digest,
            config_digest=content.config.digest,
            loaded_image_id=content.config.digest,
            docker_identity_kind="oci_config",
            platform=content.platform,
        )
        for role, content in sorted(role_contents.items())
    )
    method_ref = EngineeringRef(
        kind="method",
        object_id="release-build-method",
        revision="1",
        authority="builds",
        digest=sha256_bytes(b"release-build-method"),
        digest_algorithm="sha256",
    )
    observation = BuildExecutionObservation(
        observation_id="obs-" + uuid4().hex[:24],
        operation_id=record.operation_id,
        request_digest=record.request_digest,
        build_input_digest=record.build_input_digest,
        executor_instance_id=executor_instance_id,
        executor_generation=1,
        closure="ended_reconciled",
        exit_code=0,
        artifacts=exec_artifacts,
        method_ref=method_ref,
        observed_at=datetime.now(UTC),
    )
    producer = SimpleNamespace(read_verified_build_observation=lambda op_id, predecessor=False: observation)
    verified_obs = verify_build_observation(record.operation_id, producer)
    with UnitOfWork(hub.worker.normal) as uow:
        register_verified_build_content(uow, operation_id, verified_content)
        register_verified_build_observation(uow, operation_id, verified_obs)


def _run_validation_executor(
    fixture,
    hub,
    operation_id: str,
    *,
    process_runner,
    backing_runner,
    captured_configs: list[ComposeEnvironmentConfig] | None = None,
) -> ReleaseValidationRecord:
    """走真实 execute_release_validation（真实资源预留+释放+证据归档），仅模拟底层容器启动。"""
    receipts: dict[str, ExecutorReceipt] = getattr(hub, "_release_validation_receipts", None)
    if receipts is None:
        receipts = {}
        setattr(hub, "_release_validation_receipts", receipts)

    class _ValidationChannel:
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
            current = receipts.get(key)
            if current is None:
                return
            receipts[key] = current.model_copy(update={
                "sequence": current.sequence + 1,
                "state": "stopped",
                "disk_reclaimed": True,
                "disk_remaining_bytes": 0,
                "evidence": {
                    "process_group_removed": True,
                    "runtime_tmpfs_reclaimed": True,
                    "backing_owner_retained": True,
                },
            })

    def _fake_container_run(resources, storage, group, run_id, build, configuration, progress):
        if captured_configs is not None:
            captured_configs.append(configuration)
        # 触发真实进度核对回调，确认底层证据仍然有效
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
            patch.object(RESOURCE_CHANNEL_MOD, "ResourceChannel", _ValidationChannel),
            patch.object(REMOTE_VAL_MOD, "run", side_effect=_fake_container_run),
        ):
            return execute_release_validation(worker_rt, operation_id)


def _observe_and_send(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
    state: EnvironmentState,
) -> TargetObservation:
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:16],
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=True,
        state=state,
        observed_at=datetime.now(UTC),
    )
    remote.observe(SecretStr(token), RemoteObservationRequest(observation=obs))
    return obs


def _create_target_and_env(
    hub,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    project_id: str,
    env_name: str,
    *,
    host_id: str | None = None,
    platform: str = "linux/amd64",
    capacity: ResourceVector = HOST_CAPACITY,
    register_pool: bool = True,
) -> tuple[str, TargetRegistration, str]:
    suffix = f"{project_id}-{env_name}"
    physical_host = host_id or f"host-{suffix}"
    target = TargetRegistration(
        physical_host_id=physical_host,
        target_id=f"target-{suffix}",
        installation_id=f"inst-{suffix}-{secrets.token_hex(6)}",
        executor_instance=f"exec-{suffix}",
        generation=1,
        platform=platform,
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=capacity,
    )
    if register_pool:
        hub.register_target_hosts(target)
    token = "chra1_" + secrets.token_urlsafe(32)
    with UnitOfWork(hub.api.normal) as uow:
        producer = SimpleNamespace(read_registration=lambda: target)
        register_target(uow, project_id, collect_target_registration(producer), allow_api_bootstrap=True)
        enroll_remote(
            uow,
            credential_id=f"cred-{suffix}-{secrets.token_hex(4)}",
            project_id=project_id,
            target_id=target.target_id,
            installation_id=target.installation_id,
            token=SecretStr(token),
            expires_at=datetime.now(UTC) + timedelta(hours=2),
            allow_api_bootstrap=True,
        )
    req = CreateEnvironmentRequest(
        environment_id=env_name,
        target_id=target.target_id,
        installation_id=target.installation_id,
    )
    res = delivery_app.command(hub.actor, project_id, req, idempotency_key=f"env-{suffix}")
    assert res.status_code == 201, res.body
    binding_id = res.body.object_id
    _observe_and_send(remote, token, target, binding_id, EnvironmentState(environment_revision=0))
    return binding_id, target, token


def _issue_permit(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
    step_id: str,
    expected_state: EnvironmentState,
    prev_results: list[RemoteStepResult],
):
    hello = RemoteHello(
        executor_instance=target.executor_instance,
        generation=target.generation,
        mapping_epoch="m-epoch-p4",
        clock_continuity_id="clk-p4",
        sample_nonce=uuid4().hex,
    )
    sample = remote.sample(SecretStr(token), hello)
    mapping = TimeMapping(
        mapping_id="map-" + uuid4().hex[:12],
        executor_instance=target.executor_instance,
        hub_incarnation=sample.hub_incarnation,
        time_epoch=sample.time_epoch,
        mapping_epoch=hello.mapping_epoch,
        clock_continuity_id=hello.clock_continuity_id,
        channel_binding_id=sample.channel_binding_id,
        sample_nonce=hello.sample_nonce,
        sent_mono_us=0,
        received_mono_us=10,
        hub_sample_us=sample.hub_sample_us,
        hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
        local_read_error_us=ONLINE_READ_ERROR_US,
        relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
    )
    predecessors = [item.model_dump(mode="json") for item in prev_results]
    return remote.permit(
        SecretStr(token),
        RemotePermitRequest(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step_id,
            actual_state_digest=delivery_digest(expected_state),
            predecessor_results_digest=delivery_digest(predecessors),
            mapping=mapping,
        ),
    )


def _complete_deployment_via_remote(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
) -> tuple[str, EnvironmentState]:
    """按 Remote Agent 真实协议走完 poll -> 逐步 permit -> report（含 health_verify 观察窗口）-> observe。"""
    poll_req = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
    polled = remote.poll(SecretStr(token), poll_req)
    assert polled.code == "original_operation" and polled.deployment is not None, polled
    deployment = polled.deployment
    plan = deployment.plan
    state = plan.expected_state
    prev_results: list[RemoteStepResult] = []
    svc_inputs = plan.step_inputs["service_update"]
    target_rev = plan.expected_state.environment_revision + 1

    final_services = {
        role: ObservedService(
            manifest_digest=plan.normalized_spec.services[role].image.partition("@")[2],
            config_digest=svc_inputs["expected_config_digests"][role],
            loaded_image_id=svc_inputs["expected_loaded_image_ids"][role],
            docker_identity_kind=plan.docker_identity_kind,
            state="running",
            release_id=plan.release_id,
            config_revision_id=plan.configuration.configuration.config_revision_id,
            operation_id=deployment.operation_id,
        )
        for role in svc_inputs["order"]
    }
    final_state = EnvironmentState(
        environment_revision=target_rev,
        release_id=plan.release_id,
        config_revision_id=plan.configuration.configuration.config_revision_id,
        services=final_services,
        database_revision=plan.step_inputs["health_verify"].get("database_revision"),
    )

    for step in plan.steps:
        _observe_and_send(remote, token, target, binding_id, state)
        permit = _issue_permit(remote, token, target, deployment, step.step_id, state, prev_results)
        next_state = final_state if step.kind in {"service_update", "health_verify"} else state
        now = datetime.now(UTC)
        extra = {}
        if step.kind == "health_verify":
            extra = {
                "health_started_at": now - timedelta(seconds=35),
                "health_finished_at": now - timedelta(seconds=1),
                "health_samples": 3,
            }
        step_result = RemoteStepResult(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step.step_id,
            input_digest=step.input_digest,
            grant_id=permit.grant.grant_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            status="succeeded",
            state=next_state,
            observed_at=now,
            evidence_digest=delivery_digest({"step": step.step_id, "op": deployment.operation_id}),
            **extra,
        )
        rep = remote.report(SecretStr(token), step_result)
        assert rep["status"] == "succeeded", rep
        prev_results.append(step_result)
        state = next_state

    _observe_and_send(remote, token, target, binding_id, final_state)
    return deployment.operation_id, final_state


def _fail_deployment_at_step(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
    *,
    fail_step_id: str,
    reason_code: str,
) -> str:
    """按真实协议推进到指定步骤并上报 failed_known 与具体 reason_code。"""
    poll_req = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
    polled = remote.poll(SecretStr(token), poll_req)
    assert polled.code == "original_operation" and polled.deployment is not None, polled
    deployment = polled.deployment
    plan = deployment.plan
    state = plan.expected_state
    prev_results: list[RemoteStepResult] = []

    for step in plan.steps:
        _observe_and_send(remote, token, target, binding_id, state)
        permit = _issue_permit(remote, token, target, deployment, step.step_id, state, prev_results)
        now = datetime.now(UTC)
        if step.step_id == fail_step_id:
            failed_result = RemoteStepResult(
                operation_id=deployment.operation_id,
                plan_digest=deployment.plan_digest,
                step_id=step.step_id,
                input_digest=step.input_digest,
                grant_id=permit.grant.grant_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                status="failed_known",
                reason_code=reason_code,
                state=state,
                observed_at=now,
                evidence_digest=delivery_digest({"step": step.step_id, "fail": reason_code}),
            )
            rep = remote.report(SecretStr(token), failed_result)
            assert rep["status"] == "failed_known", rep
            return deployment.operation_id
        ok_result = RemoteStepResult(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step.step_id,
            input_digest=step.input_digest,
            grant_id=permit.grant.grant_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            status="succeeded",
            state=state,
            observed_at=now,
            evidence_digest=delivery_digest({"step": step.step_id, "op": deployment.operation_id}),
        )
        rep = remote.report(SecretStr(token), ok_result)
        assert rep["status"] == "succeeded", rep
        prev_results.append(ok_result)
    raise AssertionError(f"计划中未找到目标失败步骤 {fail_step_id}")


def _wait_workflow(hub, workflow_id: str, *, timeout: float = 30.0):
    handle = hub.client.retrieve_workflow(workflow_id)
    until = time.monotonic() + timeout
    while (status := handle.get_status().status) in {"ENQUEUED", "PENDING"}:
        assert time.monotonic() < until, (workflow_id, status)
        time.sleep(0.1)
    return handle.get_result()


@contextmanager
def _autopilot_worker(fixture, hub):
    """启动只消费 autopilot / control 队列的真实 DBOS Worker。"""
    worker_runtime = import_module("services.hub-worker.runtime")
    tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    agents_app = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    with ExitStack() as stack:
        executor = stack.enter_context(engineering(hub))
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        stack.enter_context(patch.multiple(worker_runtime, WORKER_QUEUES=("autopilot", "control"), MAINTENANCE_SCHEDULES={}))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        worker_runtime._start_dbos(
            tasks_app,
            system,
            fixture.baseline.installation_id,
            executor,
            agents_app,
            experimental_parallel_models=False,
        )
        yield


def _upload_full_env_materials(
    api: TestClient,
    project_id: str,
    binding_id: str,
    *,
    api_token: str,
    jobs_token: str,
    cert_bytes: bytes = b"FAKE-PKCS12-BINARY-CERT-PAYLOAD",
    cfg_text: str = "mode: production\n",
) -> dict[str, object]:
    """给环境上传两份独立环境变量密钥、一份二进制机密文件和一份只读配置文件。"""
    s1 = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/secrets",
        json={"name": "API_SERVICE_TOKEN", "kind": "env", "value": api_token},
    )
    assert s1.status_code == 201, s1.text
    s2 = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/secrets",
        json={"name": "JOBS_SERVICE_TOKEN", "kind": "env", "value": jobs_token},
    )
    assert s2.status_code == 201, s2.text
    s3 = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/secrets",
        json={
            "name": "client_cert",
            "kind": "file",
            "content_base64": base64.b64encode(cert_bytes).decode("ascii"),
            "filename": "client.p12",
        },
    )
    assert s3.status_code == 201, s3.text
    cf = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/config-files",
        json=CreateEnvironmentConfigFileRequest(slot_name="app_cfg", content_utf8=cfg_text).model_dump(mode="json"),
    )
    assert cf.status_code == 201, cf.text
    return {
        "secret_refs": {
            "API_SERVICE_TOKEN": s1.json()["secret_ref"],
            "JOBS_SERVICE_TOKEN": s2.json()["secret_ref"],
            "client_cert": s3.json()["secret_ref"],
        },
        "config_files": {
            "app_cfg": EnvironmentConfigFileRef(
                file_version_id=cf.json()["file_version_id"],
                content_sha256=cf.json()["content_sha256"],
            ),
        },
    }


# ==============================================================================
# 场景 1：仓库、只读 SourceRevision、候选分离与 Compose 配置清单
# ==============================================================================

def scenario_1_repositories_revisions_and_compose(
    hub,
    api: TestClient,
    actor_box: dict,
    outsider_actor,
    scratch: Path,
) -> dict:
    proj_a = _create_project(hub, "p4-alpha", "阶段四主项目").project_id
    proj_b = _create_project(hub, "p4-beta", "阶段四隔离项目").project_id

    upstream = scratch / "upstream-alpha"
    c1_files = {
        "cloudhelm.project.json": json.dumps(DESCRIPTOR_WITH_ACCEPTANCE, indent=2),
        "compose.yaml": COMPOSE_C1,
        "Dockerfile": SAMPLE_DOCKERFILE,
        "app.py": 'VERSION = "C1"\n',
        ".env.example": SAMPLE_ENV_EXAMPLE,
    }
    c1_sha = _init_git_repo(upstream, c1_files, message="initial C1")

    # 1.1 导入提交 C1 得到 srev1
    rev = _project_revision(hub, proj_a)
    imp_res = api.post(
        f"/api/projects/{proj_a}/repositories",
        json=ImportGitSourceRequest(
            expected_project_revision=rev,
            source_kind="git_url",
            repository_url="https://example.invalid/p4-alpha.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-import-c1"},
    )
    assert imp_res.status_code == 202, imp_res.text
    imp_body = imp_res.json()
    repo_id = imp_body["repository_id"]
    imp_op = imp_body["operation_id"]
    st1, _, _ = _execute_import_or_fetch(hub, imp_op, upstream)
    assert st1 == "registered"

    op1_view = api.get(f"/api/projects/{proj_a}/repositories/{repo_id}/operations/{imp_op}")
    assert op1_view.status_code == 200, op1_view.text
    srev1 = op1_view.json()["source_revision_id"]
    assert srev1 and srev1.startswith("srev-")
    assert op1_view.json()["state"] == "registered"

    # 1.2 远端分支强推（孤立提交改写 main）到 C2 并拉取得到 srev2
    c2_files = {
        **c1_files,
        "compose.yaml": COMPOSE_C2,
        "app.py": 'VERSION = "C2"\n',
    }
    c2_sha = _force_push_orphan_commit(upstream, c2_files, message="force-push C2")
    assert c2_sha != c1_sha

    rev = _project_revision(hub, proj_a)
    fetch_res = api.post(
        f"/api/projects/{proj_a}/repositories/{repo_id}/fetches",
        json=FetchGitSourceRequest(expected_project_revision=rev, git_ref="main").model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-fetch-c2"},
    )
    assert fetch_res.status_code == 202, fetch_res.text
    fetch_op = fetch_res.json()["operation_id"]
    st2, _, _ = _execute_import_or_fetch(hub, fetch_op, upstream)
    assert st2 == "registered"

    op2_view = api.get(f"/api/projects/{proj_a}/repositories/{repo_id}/operations/{fetch_op}")
    assert op2_view.status_code == 200, op2_view.text
    srev2 = op2_view.json()["source_revision_id"]
    assert srev2 and srev2 != srev1

    # 验证远端强推后，按旧 srev1 依然能读出 C1 的完整原文件
    with UnitOfWork(hub.api.control) as uow:
        resolved1 = read_source_revision(uow.connection, proj_a, srev1)
        resolved2 = read_source_revision(uow.connection, proj_a, srev2)
    assert resolved1.record.commit_sha == c1_sha
    assert resolved2.record.commit_sha == c2_sha
    with closing(GitObjectStore(hub.directory / "git")) as git_store:
        git_store.register_source(resolved1.source)
        assert git_store.has_revision_ref(resolved1.source, srev1, c1_sha)
        with git_store.open_revision(resolved1.source, srev1, c1_sha) as (tree1, read_file1):
            c1_read_files = {entry.path: read_file1(entry).decode("utf-8") for entry in tree1.files}
        with git_store.open_revision(resolved2.source, srev2, c2_sha) as (tree2, read_file2):
            c2_read_files = {entry.path: read_file2(entry).decode("utf-8") for entry in tree2.files}
    assert c1_read_files["app.py"] == 'VERSION = "C1"\n', c1_read_files["app.py"]
    assert c2_read_files["app.py"] == 'VERSION = "C2"\n', c2_read_files["app.py"]
    assert tree1.tree_id == resolved1.record.tree_id
    assert tree1.manifest_digest == resolved1.record.file_manifest_digest

    # 1.3 跨项目引用 repository_id / source_revision_id 被拒绝（403/404）
    assert api.get(f"/api/projects/{proj_b}/repositories/{repo_id}").status_code == 404
    assert api.get(f"/api/projects/{proj_b}/source-revisions/{srev1}").status_code == 404
    assert api.post(
        f"/api/projects/{proj_b}/source-revisions/{srev1}/deployment-requirements",
        json={},
    ).status_code == 404
    cross_fetch = api.post(
        f"/api/projects/{proj_b}/repositories/{repo_id}/fetches",
        json=FetchGitSourceRequest(expected_project_revision=_project_revision(hub, proj_b), git_ref="main").model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-cross-fetch"},
    )
    assert cross_fetch.status_code in {403, 404, 409} and cross_fetch.json().get("code") == "project_source_not_registered"

    # 非项目成员访问返回 403
    saved_actor = actor_box["actor"]
    try:
        actor_box["actor"] = outsider_actor
        assert api.get(f"/api/projects/{proj_a}/repositories/{repo_id}").status_code == 403
        assert api.get(f"/api/projects/{proj_a}/source-revisions/{srev1}").status_code == 403
    finally:
        actor_box["actor"] = saved_actor

    # 1.4 候选 ID 传入 read_source_revision 或直接构建接口被明确拒绝（场景 2 还会用真实冻结的 CandidateSnapshot 复测）
    fake_cand_id = "cand-" + "a" * 32
    with UnitOfWork(hub.api.control) as uow:
        try:
            read_source_revision(uow.connection, proj_a, fake_cand_id)
        except TaskBoundaryError as err:
            assert err.status_code == 404 and err.code == "source_revision_not_found"
        else:
            raise AssertionError("候选 ID 传入 read_source_revision 必须被拒绝")

    defn_c1 = DEFINITION_MOD.definition_for_source_revision(
        {k: v.encode("utf-8") for k, v in c1_read_files.items()},
        platform="linux/amd64",
    )
    cand_as_srev_build = api.post(
        f"/api/projects/{proj_a}/builds",
        json=RequestBuildRequest(
            source_kind="source_revision",
            source_revision_id=fake_cand_id,
            definition=defn_c1,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-reject-cand-as-srev"},
    )
    assert cand_as_srev_build.status_code == 404 and cand_as_srev_build.json()["code"] == "source_revision_not_found", (
        cand_as_srev_build.status_code, cand_as_srev_build.text,
    )

    # 1.5 Compose 逐服务配置清单与 diff_config_manifests
    req1_resp = api.post(f"/api/projects/{proj_a}/source-revisions/{srev1}/deployment-requirements", json={})
    assert req1_resp.status_code == 200, req1_resp.text
    req1 = DeploymentRequirements.model_validate(req1_resp.json())
    assert not req1.issues, req1.issues
    assert req1.source_revision_id == srev1 and req1.commit == c1_sha

    build_arg_names = {item.name for item in req1.build_args}
    assert {"PUBLIC_API_BASE", "APP_CHANNEL"} <= build_arg_names, build_arg_names

    manifest_index = {(item.service, item.scope, item.name, item.source_name): item for item in req1.config_manifest}
    # ${LOG_LEVEL:-info} 插值来源
    log_item = manifest_index[("api", "runtime_parameter", "LOG_LEVEL", "LOG_LEVEL")]
    assert log_item.default_source == "compose_interpolation" and log_item.default_value == "info"
    # 无默认值必填 URL 参数
    sign_item = manifest_index[("api", "runtime_parameter", "SIGN_API_URL", "SIGN_API_URL")]
    assert sign_item.required is True and sign_item.default_value is None and sign_item.parameter_type == "url"
    # 不同服务不同密钥映射到同名 API_TOKEN
    assert ("api", "runtime_secret_env", "API_TOKEN", "API_SERVICE_TOKEN") in manifest_index
    assert ("jobs", "runtime_secret_env", "API_TOKEN", "JOBS_SERVICE_TOKEN") in manifest_index
    # 原生 secrets 转为机密文件槽
    cert_item = manifest_index[("api", "runtime_secret_file", "/run/secrets/client.p12", "client_cert")]
    assert cert_item.mode == "0400" and cert_item.target == "/run/secrets/client.p12"
    # 原生 configs.file 转为配置文件槽
    cfg_item = manifest_index[("api", "runtime_config_file", "/etc/app/settings.yaml", "app_cfg")]
    assert cfg_item.mode == "0444" and cfg_item.target == "/etc/app/settings.yaml"
    # env_file 提示
    env_hints = [h for h in req1.config_hints if h.source == "env_file" and h.path == ".env"]
    assert len(env_hints) == 1 and "api" in env_hints[0].services and "EXTRA_HINT_KEY" in env_hints[0].keys, req1.config_hints

    req2_resp = api.post(f"/api/projects/{proj_a}/source-revisions/{srev2}/deployment-requirements", json={})
    assert req2_resp.status_code == 200, req2_resp.text
    req2 = DeploymentRequirements.model_validate(req2_resp.json())
    manifest_diff = diff_config_manifests(req1.config_manifest, req2.config_manifest)
    assert manifest_diff.affected_services == ("jobs",), manifest_diff
    assert any(item.name == "BATCH_SIZE" and item.service == "jobs" for item in manifest_diff.added), manifest_diff

    # 1.6 拉取内容核对失败时不覆盖已有 latest_source_revision_id / latest_commit
    repo_before = api.get(f"/api/projects/{proj_a}/repositories/{repo_id}").json()
    assert repo_before["latest_source_revision_id"] == srev2 and repo_before["latest_commit"] == c2_sha

    # 1.6a 远端分支不存在导致 git_import_fetch_failed
    bad_ref_fetch = api.post(
        f"/api/projects/{proj_a}/repositories/{repo_id}/fetches",
        json=FetchGitSourceRequest(expected_project_revision=_project_revision(hub, proj_a), git_ref="no-such-branch").model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-fetch-missing-ref"},
    )
    assert bad_ref_fetch.status_code == 202, bad_ref_fetch.text
    st_bad_ref, code_bad_ref, _ = _execute_import_or_fetch(hub, bad_ref_fetch.json()["operation_id"], upstream)
    assert st_bad_ref == "failed" and code_bad_ref == "git_import_fetch_failed"

    # 1.6b 内容核对失败（篡改收据 tree_id -> source_import_verification_failed）
    c3_sha = _commit_update(upstream, {"app.py": 'VERSION = "C3-tampered"\n'}, message="C3 for tamper check")
    tamper_fetch = api.post(
        f"/api/projects/{proj_a}/repositories/{repo_id}/fetches",
        json=FetchGitSourceRequest(expected_project_revision=_project_revision(hub, proj_a), git_ref="main").model_dump(mode="json"),
        headers={"Idempotency-Key": "s1-fetch-tamper"},
    )
    assert tamper_fetch.status_code == 202, tamper_fetch.text
    st_tamper, code_tamper, _ = _execute_import_or_fetch(
        hub, tamper_fetch.json()["operation_id"], upstream, tamper_receipt=True,
    )
    assert st_tamper == "failed" and code_tamper == "source_import_verification_failed"
    tamper_view = api.get(
        f"/api/projects/{proj_a}/repositories/{repo_id}/operations/{tamper_fetch.json()['operation_id']}",
    ).json()
    assert tamper_view["state"] == "failed" and tamper_view["code"] == "source_import_verification_failed"
    assert tamper_view["source_revision_id"] is None

    repo_after = api.get(f"/api/projects/{proj_a}/repositories/{repo_id}").json()
    assert repo_after["latest_source_revision_id"] == srev2, repo_after
    assert repo_after["latest_commit"] == c2_sha and repo_after["latest_commit"] != c3_sha, repo_after

    # 把 upstream 的 main 恢复指回 C2（与已登记的 C2 保持干净一致，便于后续使用）
    _run_git(upstream, "reset", "--hard", c2_sha)

    return {
        "proj_a": proj_a,
        "proj_b": proj_b,
        "upstream": upstream,
        "repo_id": repo_id,
        "c1_sha": c1_sha,
        "c2_sha": c2_sha,
        "srev1": srev1,
        "srev2": srev2,
        "c1_files": c1_read_files,
        "c2_files": c2_read_files,
        "defn_c1": defn_c1,
        "summary": {
            "srev1": srev1,
            "srev2": srev2,
            "c1_readable_after_force_push": True,
            "cross_project_and_outsider_rejected": True,
            "compose_manifest_items": len(req1.config_manifest),
            "diff_affected_services": list(manifest_diff.affected_services),
            "failed_verification_preserved_latest": repo_after["latest_source_revision_id"] == srev2,
        },
    }


# ==============================================================================
# 场景 2：独立构建与可复用构建（零任务 + 候选入口校验）
# ==============================================================================

def scenario_2_independent_and_reusable_builds(
    hub,
    api: TestClient,
    store: ArtifactStore,
    s1: dict,
    scratch: Path,
) -> dict:
    proj_a = s1["proj_a"]
    proj_b = s1["proj_b"]
    srev1 = s1["srev1"]
    defn_c1 = s1["defn_c1"]

    # 2.1 空项目零任务直接提交构建
    with hub.api.control.connect() as db:
        assert db.scalar(select(func.count()).select_from(tasks)) == 0
        assert db.scalar(select(func.count()).select_from(agent_runs)) == 0
        assert db.scalar(select(func.count()).select_from(agent_sessions)) == 0

    build_args_v1 = {"PUBLIC_API_BASE": "https://cdn-v1.example.invalid"}
    build_req_1 = RequestBuildRequest(
        source_kind="source_revision",
        source_revision_id=srev1,
        definition=defn_c1,
        build_args=build_args_v1,
    )
    resp1 = api.post(
        f"/api/projects/{proj_a}/builds",
        json=build_req_1.model_dump(mode="json"),
        headers={"Idempotency-Key": "s2-build-srev1-v1"},
    )
    assert resp1.status_code == 202, resp1.text
    b1_cmd = resp1.json()
    assert b1_cmd["outcome"] == "accepted" and b1_cmd["source_kind"] == "source_revision"
    assert b1_cmd["task_id"] is None and b1_cmd["operation_id"]
    build1_op = b1_cmd["operation_id"]

    api_content, api_tar = _publish_oci_to_store(store, scratch, "p4-api-v1", platform="linux/amd64")
    jobs_content, jobs_tar = _publish_oci_to_store(store, scratch, "p4-jobs-v1", platform="linux/amd64")
    _complete_build_in_hub(hub, store, build1_op, {"api": api_content, "jobs": jobs_content})

    q1 = api.get(f"/api/projects/{proj_a}/builds/{build1_op}")
    assert q1.status_code == 200, q1.text
    b1_view = q1.json()
    assert b1_view["state"] == "succeeded" and b1_view["content_verified"] is True
    assert b1_view["record"]["task_context"] is None and b1_view["record"]["source_kind"] == "source_revision"

    # 严格断言：整个 tasks / agent_runs / agent_sessions 表行数全部为 0
    with hub.api.control.connect() as db:
        tasks_count = db.scalar(select(func.count()).select_from(tasks))
        runs_count = db.scalar(select(func.count()).select_from(agent_runs))
        sessions_count = db.scalar(select(func.count()).select_from(agent_sessions))
    assert tasks_count == 0 and runs_count == 0 and sessions_count == 0, (tasks_count, runs_count, sessions_count)

    # 2.2 相同源码+编译参数命中 find_reusable_build；修改 build_args 后不误复用并触发新构建
    with UnitOfWork(hub.api.control) as uow:
        _, b1_rec = read_build_intent(uow.connection, build1_op)
        reused = find_reusable_build(
            uow.connection,
            proj_a,
            source_revision_id=srev1,
            build_input_digest=b1_rec.build_input_digest,
        )
    assert reused is not None and reused.record.operation_id == build1_op

    build_args_v2 = {"PUBLIC_API_BASE": "https://cdn-v2.example.invalid"}
    variant_v2 = compute_variant_digest(defn_c1, build_args_v2)
    assert variant_v2 != b1_rec.variant_digest
    fixed_v2 = BuildFixedInputs(
        source_kind="source_revision",
        source=BuildSourceSpec(
            source_kind="source_revision",
            repository_id=b1_rec.source.repository_id,
            source_revision_id=srev1,
            commit_sha=b1_rec.source.commit_sha,
            subdirectory=b1_rec.source.subdirectory,
            tree_id=b1_rec.source.tree_id,
            file_manifest_digest=b1_rec.source.file_manifest_digest,
        ),
        definition=defn_c1,
        build_args=build_args_v2,
        variant_digest=variant_v2,
        task_context=None,
    )
    digest_v2 = build_digest(fixed_v2)
    assert digest_v2 != b1_rec.build_input_digest
    with UnitOfWork(hub.api.control) as uow:
        assert find_reusable_build(
            uow.connection, proj_a, source_revision_id=srev1, build_input_digest=digest_v2,
        ) is None

    resp2 = api.post(
        f"/api/projects/{proj_a}/builds",
        json=RequestBuildRequest(
            source_kind="source_revision",
            source_revision_id=srev1,
            definition=defn_c1,
            build_args=build_args_v2,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s2-build-srev1-v2-args"},
    )
    assert resp2.status_code == 202, resp2.text
    build2_op = resp2.json()["operation_id"]
    assert build2_op != build1_op and resp2.json()["variant_digest"] == variant_v2
    api_content_v2, _ = _publish_oci_to_store(store, scratch, "p4-api-v2-args", platform="linux/amd64")
    _complete_build_in_hub(hub, store, build2_op, {"api": api_content_v2, "jobs": jobs_content})

    # 2.3 在隔离项目 proj_b 验证真实 CandidateSnapshot 不能冒充 SourceRevision，以及 candidate 构建入口校验任务取消和输入变化
    upstream_b = scratch / "upstream-beta"
    _init_git_repo(upstream_b, {
        "cloudhelm.project.json": json.dumps(DESCRIPTOR_WITH_ACCEPTANCE, indent=2),
        "compose.yaml": COMPOSE_C1,
        "Dockerfile": SAMPLE_DOCKERFILE,
        "app.py": 'VERSION = "B1"\n',
        ".env.example": SAMPLE_ENV_EXAMPLE,
    }, message="beta C1")
    imp_b = api.post(
        f"/api/projects/{proj_b}/repositories",
        json=ImportGitSourceRequest(
            expected_project_revision=_project_revision(hub, proj_b),
            source_kind="git_url",
            repository_url="https://example.invalid/p4-beta.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s2-import-beta"},
    )
    assert imp_b.status_code == 202, imp_b.text
    st_b, _, reg_b = _execute_import_or_fetch(hub, imp_b.json()["operation_id"], upstream_b)
    assert st_b == "registered" and reg_b is not None

    with engineering(hub) as worker_rt:
        created_task = create_project_task(
            SimpleNamespace(
                engine=hub.api.normal,
                control_engine=hub.api.control,
                client=hub.client,
                engineering_registration=worker_rt.registry.registration,
            ),
            hub.actor,
            proj_b,
            CreateProjectTask(
                title="验证候选构建守卫",
                goal="冻结未合入候选并测试输入变更与任务取消拦截",
                budget={"amount": "2", "currency": "USD"},
                expected_project_revision=_project_revision(hub, proj_b),
                source_ref=reg_b.source_ref,
                resource_policy="project-development",
                human_test="disabled",
            ),
            "s2-beta-task",
        )
        task_b_id = created_task.task.task_id
        task_b = hub.tasks.query(hub.actor, task_b_id)
        ws_created = hub.spaces.create(
            hub.actor,
            task_b_id,
            CreateWorkspaceRequest(**guard(task_b), input_set_ref=created_task.input_set_ref),
            idempotency_key="s2-ws-create",
        )
        assert ws_created.status_code == 201 and ws_created.body.binding is not None, ws_created.body
        ws_binding = ws_created.body.binding
        mat_req = MaterializeWorkspaceRequest(**workspace_guard(hub, ws_binding, created_task.input_set_ref))
        mat_res = hub.spaces.materialize(hub.actor, ws_binding.workspace_id, mat_req, idempotency_key="s2-mat")
        mat_receipt = execute(hub, worker_rt, mat_res)
        ws_binding = hub.spaces.query(hub.actor, ws_binding.workspace_id).workspace.binding
        cap_req = SubmitWorkspaceCandidateRequest(
            **workspace_guard(hub, ws_binding, created_task.input_set_ref),
            expected_manifest_digest=mat_receipt.manifest_digest,
        )
        cap_res = hub.spaces.submit_candidate(hub.actor, ws_binding.workspace_id, cap_req, idempotency_key="s2-cap")
        cap_receipt = execute(hub, worker_rt, cap_res)
        real_candidate_id = cap_receipt.snapshot.candidate_id
        assert real_candidate_id

        # 真实未合入 CandidateSnapshot ID 传入 read_source_revision 和 source_revision 构建被拒绝
        with UnitOfWork(hub.api.control) as uow:
            try:
                read_source_revision(uow.connection, proj_b, real_candidate_id)
            except TaskBoundaryError as err:
                assert err.status_code == 404 and err.code == "source_revision_not_found"
            else:
                raise AssertionError("真实 CandidateSnapshot ID 不得通过 read_source_revision")

        rej_cand_as_srev = api.post(
            f"/api/projects/{proj_b}/builds",
            json=RequestBuildRequest(
                source_kind="source_revision",
                source_revision_id=real_candidate_id,
                definition=defn_c1,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s2-real-cand-as-srev"},
        )
        assert rej_cand_as_srev.status_code == 404 and rej_cand_as_srev.json()["code"] == "source_revision_not_found"

        # 构造带 acceptance_assets_ref 的候选构建定义
        task_b = hub.tasks.query(hub.actor, task_b_id)
        defn_cand = DEFINITION_MOD.definition_for_candidate(
            {k: v.encode("utf-8") for k, v in s1["c1_files"].items()},
            task_b.declaration.acceptance_assets_ref,
            platform="linux/amd64",
        )

        # (a) 正常 candidate 构建先受理一次，验证有效路径工作
        ok_cand_build = api.post(
            f"/api/projects/{proj_b}/builds",
            json=RequestBuildRequest(
                source_kind="candidate",
                task_id=task_b_id,
                candidate_id=real_candidate_id,
                expected_version=task_b.version,
                expected_control_revision=task_b.control_revision,
                expected_input_validity_revision=task_b.input_validity_revision,
                input_set_ref=created_task.input_set_ref,
                definition=defn_cand,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s2-cand-build-ok"},
        )
        assert ok_cand_build.status_code == 202, ok_cand_build.text
        cand_build_op = ok_cand_build.json()["operation_id"]

        # (b) 输入失效（invalidate_input）后，candidate 构建入口必须拒绝
        task_b = hub.tasks.query(hub.actor, task_b_id)
        inv_res = hub.tasks.invalidate_input(
            hub.actor,
            task_b_id,
            InvalidateTaskInputRequest(
                **guard(task_b),
                change_ref=task_b.declaration.requirement_ref,
                reason="input_changed_for_test",
            ),
            idempotency_key="s2-invalidate-input",
        )
        assert inv_res.status_code == 200, inv_res.body
        task_b_inv = hub.tasks.query(hub.actor, task_b_id)
        rej_inv = api.post(
            f"/api/projects/{proj_b}/builds",
            json=RequestBuildRequest(
                source_kind="candidate",
                task_id=task_b_id,
                candidate_id=real_candidate_id,
                expected_version=task_b_inv.version,
                expected_control_revision=task_b_inv.control_revision,
                expected_input_validity_revision=task_b_inv.input_validity_revision,
                input_set_ref=created_task.input_set_ref,
                definition=defn_cand,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s2-cand-build-invalid-input"},
        )
        assert rej_inv.status_code == 409 and rej_inv.json()["outcome"] == "rejected", rej_inv.text

        # (c) 取消任务后，candidate 构建入口与 resolve_build_operation_in_uow 均必须拒绝
        cancel_res = hub.tasks.cancel(
            hub.actor,
            task_b_id,
            CancelTaskRequest(
                expected_version=task_b_inv.version,
                expected_control_revision=task_b_inv.control_revision,
                cancel_reason="cancel_for_build_guard",
            ),
            idempotency_key="s2-cancel-task",
        )
        assert cancel_res.status_code in {200, 202}, cancel_res.body
        task_b_cancelled = hub.tasks.query(hub.actor, task_b_id)
        rej_cancel = api.post(
            f"/api/projects/{proj_b}/builds",
            json=RequestBuildRequest(
                source_kind="candidate",
                task_id=task_b_id,
                candidate_id=real_candidate_id,
                expected_version=task_b_cancelled.version,
                expected_control_revision=task_b_cancelled.control_revision,
                expected_input_validity_revision=task_b_cancelled.input_validity_revision,
                input_set_ref=created_task.input_set_ref,
                definition=defn_cand,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s2-cand-build-cancelled"},
        )
        assert rej_cancel.status_code == 409 and rej_cancel.json()["outcome"] == "rejected", rej_cancel.text

        with UnitOfWork(hub.worker.control) as uow:
            try:
                resolve_build_operation_in_uow(uow, cand_build_op)
            except (BuildBoundaryError, TaskBoundaryError):
                pass
            else:
                raise AssertionError("任务取消后原候选构建仍通过 resolve_build_operation_in_uow")

    return {
        "build1_op": build1_op,
        "build2_op": build2_op,
        "api_content": api_content,
        "api_tar": api_tar,
        "jobs_content": jobs_content,
        "jobs_tar": jobs_tar,
        "api_content_v2": api_content_v2,
        "beta_task_id": task_b_id,
        "beta_srev": reg_b.source_revision_id,
        "summary": {
            "build1_operation_id": build1_op,
            "build2_operation_id": build2_op,
            "zero_tasks_zero_agent_runs_verified": True,
            "reusable_build_hit": True,
            "build_args_change_isolated_variant": True,
            "real_candidate_rejected_as_source_revision": True,
            "candidate_build_rejected_on_invalid_input_and_cancel": True,
        },
    }


# ==============================================================================
# 场景 3：制品内容与多位置副本、坏副本切换与镜像仓库登记
# ==============================================================================

def scenario_3_artifact_locations_failover_and_registry(
    fixture,
    hub,
    store: ArtifactStore,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    s1: dict,
    s2: dict,
    scratch: Path,
) -> dict:
    proj_a = s1["proj_a"]
    api_content: ArtifactContent = s2["api_content"]
    jobs_content: ArtifactContent = s2["jobs_content"]
    artifacts = (
        build_artifact_record("api", api_content),
        build_artifact_record("jobs", jobs_content),
    )

    # 3.1 准备同机安装（含同机 node_archive_store）、异机安装、arm64 安装
    local_host_id = "host-s3-local"
    local_runner_id = "runner-s3-local"
    local_store_id = "store-s3-local"
    local_target_exec = "exec-s3-local"
    local_inst_id = f"inst-s3-local-{secrets.token_hex(6)}"

    local_target = TargetRegistration(
        physical_host_id=local_host_id,
        target_id="target-s3-local",
        installation_id=local_inst_id,
        executor_instance=local_target_exec,
        generation=1,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=HOST_CAPACITY,
    )
    admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        with UnitOfWork(admin_engine) as uow:
            pool = HostResourcePool(
                host_resource_pool_id=f"pool-{local_host_id}",
                physical_host_id=local_host_id,
                executor_instance_ids=(local_target_exec, local_runner_id),
                capacity_revision=1,
                configured_budget=HOST_CAPACITY,
                measured_allocatable_capacity=HOST_CAPACITY,
                unknown_occupancy_upper_bound=ResourceVector(),
                host_identity_evidence_ref="s3-host",
                capacity_evidence_ref="s3-cap",
                group_limits_evidence_ref="s3-limits",
            )
            register_pool_in_uow(uow, PoolRegistration(pool=pool, hub_incarnation="fixture-hub", resource_generation=1))
            runner_reg = RunnerRegistration(
                protocol_revision=LIFECYCLE_PROTOCOL,
                executor_instance_id=local_runner_id,
                host_resource_pool_id=pool.host_resource_pool_id,
                physical_host_id=local_host_id,
                hub_incarnation="fixture-hub",
                resource_generation=1,
                backend=DEVELOPMENT_BACKEND,
                platform="linux/amd64",
                archive_store_id=local_store_id,
                cpu_period_us=100000,
                capability_evidence_ref="s3-runner-cap-ev",
                recipe_digest=sha256_bytes(b"s3-runner-recipe"),
                maximum=HOST_CAPACITY,
                storage=DevelopmentStorageRef(
                    storage_id="dev-storage-" + "3" * 32,
                    instance_revision="4" * 32,
                    purpose="workspace",
                ),
                storage_owner_reservation_id="s3-owner-res",
            )
            register_runner_in_uow(uow, runner_reg)
            register_target(
                uow,
                proj_a,
                collect_target_registration(SimpleNamespace(read_registration=lambda: local_target)),
            )
            register_build_binding(
                uow,
                proj_a,
                target_id=local_target.target_id,
                installation_id=local_target.installation_id,
                runner_id=local_runner_id,
                archive_store_id=local_store_id,
            )
    finally:
        admin_engine.dispose()

    remote_binding_id, remote_target, _ = _create_target_and_env(
        hub, delivery_app, remote, proj_a, "s3-remote", platform="linux/amd64",
    )
    arm_binding_id, arm_target, _ = _create_target_and_env(
        hub, delivery_app, remote, proj_a, "s3-arm64", platform="linux/arm64",
    )

    # 将 api & jobs 两份制品同时登记到同机 node_archive_store（Hub 副本已在场景 2 登记）
    with UnitOfWork(hub.worker.normal) as uow:
        api_hub_loc = register_artifact_location_in_uow(uow, proj_a, api_content, store_kind="hub")
        jobs_hub_loc = register_artifact_location_in_uow(uow, proj_a, jobs_content, store_kind="hub")
        api_node_loc = register_artifact_location_in_uow(
            uow, proj_a, api_content,
            store_kind="node_archive_store", archive_store_id=local_store_id, runner_id=local_runner_id,
        )
        jobs_node_loc = register_artifact_location_in_uow(
            uow, proj_a, jobs_content,
            store_kind="node_archive_store", archive_store_id=local_store_id, runner_id=local_runner_id,
        )

    with UnitOfWork(hub.api.control) as uow:
        assert len(list_artifact_locations(uow.connection, proj_a, api_content.archive_digest)) == 2
        # 同机安装优先选中 node_local
        res_local = resolve_artifact_delivery_routes(
            uow.connection, proj_a, artifacts,
            installation_id=local_inst_id, target_platform="linux/amd64", hub_store=store,
        )
        assert res_local.ok, res_local.missing
        assert all(route.mode == "node_local" and route.archive_store_id == local_store_id for route in res_local.routes), res_local.routes
        # 异机安装选中 hub_pull
        res_remote = resolve_artifact_delivery_routes(
            uow.connection, proj_a, artifacts,
            installation_id=remote_target.installation_id, target_platform="linux/amd64", hub_store=store,
        )
        assert res_remote.ok, res_remote.missing
        assert all(route.mode == "hub_pull" and route.archive_store_id is None for route in res_remote.routes), res_remote.routes
        # 目标平台不匹配被拒绝
        res_arm = resolve_artifact_delivery_routes(
            uow.connection, proj_a, artifacts,
            installation_id=arm_target.installation_id, target_platform="linux/arm64", hub_store=store,
        )
        assert not res_arm.ok and len(res_arm.missing) == 2
        assert all(item.reason == "artifact_platform_mismatch" for item in res_arm.missing), res_arm.missing
        # 初始已规划路径有效
        ok_before, err_before = check_planned_artifact_routes(
            uow.connection, proj_a, res_local.routes,
            installation_id=local_inst_id, target_platform="linux/amd64", expected_artifacts=artifacts,
        )
        assert ok_before and err_before is None

    # 3.2 标坏同机节点副本 -> 自动切到 hub_pull，已绑定坏副本的计划被 check_planned_artifact_routes 拒绝
    with UnitOfWork(hub.worker.normal) as uow:
        mark_artifact_location_corrupted_in_uow(
            uow, proj_a, api_node_loc.location_id, error_code="artifact_blob_digest_mismatch",
        )
        mark_artifact_location_corrupted_in_uow(
            uow, proj_a, jobs_node_loc.location_id, error_code="artifact_blob_digest_mismatch",
        )

    with UnitOfWork(hub.api.control) as uow:
        res_failover = resolve_artifact_delivery_routes(
            uow.connection, proj_a, artifacts,
            installation_id=local_inst_id, target_platform="linux/amd64", hub_store=store,
        )
        assert res_failover.ok, res_failover.missing
        assert all(route.mode == "hub_pull" for route in res_failover.routes), res_failover.routes

        ok_planned, planned_err = check_planned_artifact_routes(
            uow.connection, proj_a, res_local.routes,
            installation_id=local_inst_id, target_platform="linux/amd64", expected_artifacts=artifacts,
        )
        assert not ok_planned and planned_err == "artifact_location_corrupted", (ok_planned, planned_err)

    # 3.3 破坏 Hub 盘面副本并校验停用，全部副本均损坏时精确报出缺失的 role 和 archive_digest
    api_disk_file = (hub.directory / "artifacts" / api_content.storage_id / "archive.oci.tar")
    original_api_bytes = api_disk_file.read_bytes()
    try:
        api_disk_file.chmod(0o600)
        api_disk_file.write_bytes(original_api_bytes.replace(b"p4-api-v1", b"CORRUPTED", 1))
        api_disk_file.chmod(0o400)
        with UnitOfWork(hub.worker.normal) as uow:
            disk_ok = verify_and_disable_corrupted_hub_location(uow, proj_a, store, api_hub_loc)
            assert disk_ok is False
            mark_artifact_location_corrupted_in_uow(
                uow, proj_a, jobs_hub_loc.location_id, error_code="artifact_blob_digest_mismatch",
            )

        with UnitOfWork(hub.api.control) as uow:
            res_all_bad = resolve_artifact_delivery_routes(
                uow.connection, proj_a, artifacts,
                installation_id=local_inst_id, target_platform="linux/amd64", hub_store=store,
            )
        assert not res_all_bad.ok
        missing_pairs = {(m.role, m.archive_digest, m.reason) for m in res_all_bad.missing}
        assert missing_pairs == {
            ("api", api_content.archive_digest, "artifact_location_corrupted"),
            ("jobs", jobs_content.archive_digest, "artifact_location_corrupted"),
        }, missing_pairs
    finally:
        # 恢复 Hub 盘面原文件并重新核验为 verified，供后续场景正常使用
        api_disk_file.chmod(0o600)
        api_disk_file.write_bytes(original_api_bytes)
        api_disk_file.chmod(0o400)
        with UnitOfWork(hub.worker.normal) as uow:
            register_artifact_location_in_uow(uow, proj_a, api_content, store_kind="hub")
            register_artifact_location_in_uow(uow, proj_a, jobs_content, store_kind="hub")

    # 3.4 RegistryImageSource 仅凭标签/无摘要被拒绝；未经 fetch_and_register_registry_artifact 登记被拒绝
    for bad_payload, expected_fragment in (
        (
            {
                "role": "api",
                "registry_host": "ghcr.io",
                "repository": "acme/signing",
                "tag": "latest",
                "manifest_digest": api_content.manifest.digest,
                "config_digest": api_content.config.digest,
            },
            "registry_tag_reference_rejected",
        ),
        (
            {
                "role": "api",
                "registry_host": "ghcr.io",
                "repository": "acme/signing:v1.0",
                "manifest_digest": api_content.manifest.digest,
                "config_digest": api_content.config.digest,
            },
            "registry_tag_reference_rejected",
        ),
        (
            {
                "role": "api",
                "registry_host": "ghcr.io",
                "repository": "acme/signing",
                "manifest_digest": "",
                "config_digest": api_content.config.digest,
            },
            "registry_manifest_digest_required",
        ),
    ):
        try:
            RegistryImageSource.model_validate(bad_payload)
        except ValidationError as exc:
            assert expected_fragment in str(exc), str(exc)
        else:
            raise AssertionError(f"期望拒绝非法镜像源: {bad_payload}")

    # 未经 fetch_and_register_registry_artifact 拉回校验登记的镜像仓库来源在规划校验中被拒绝
    unverified_reg_source = RegistryImageSource(
        role="api",
        registry_host="ghcr.io",
        repository="acme/signing",
        manifest_digest=api_content.manifest.digest,
        config_digest=api_content.config.digest,
        platform="linux/amd64",
    )
    with UnitOfWork(hub.api.control) as uow:
        ok_reg, unverified = verify_registry_artifacts_registered(
            uow.connection, proj_a, (unverified_reg_source,), artifacts=artifacts,
        )
    assert not ok_reg and unverified == (f"api:{api_content.manifest.digest}",), (ok_reg, unverified)

    # 模拟拉回一份独立镜像并经 fetch_and_register_registry_artifact 登记后通过校验
    reg_only_raw = _make_oci_archive_bytes("p4-registry-pulled", architecture="amd64")
    reg_incoming = scratch / f"reg-{uuid4().hex}.oci.tar"
    reg_incoming.write_bytes(reg_only_raw)
    from modules.artifacts.oci_archive import inspect_oci_archive
    from packages.contracts.releases.artifacts import ArtifactLimits
    with reg_incoming.open("rb") as f:
        reg_expected = inspect_oci_archive(f, ArtifactLimits(), expected_platform="linux/amd64")
    reg_incoming.unlink(missing_ok=True)
    reg_source_valid = RegistryImageSource(
        role="api",
        registry_host="ghcr.io",
        repository="acme/signing-verified",
        manifest_digest=reg_expected.manifest.digest,
        config_digest=reg_expected.config.digest,
        platform="linux/amd64",
    )

    def _fake_download(source, output, credential=None, **kwargs):
        output.write(reg_only_raw)
        output.flush()
        output.seek(0)
        return inspect_oci_archive(output, ArtifactLimits(), expected_platform=source.platform)

    with patch("modules.delivery.registry.download_registry_image", side_effect=_fake_download):
        pulled_content, pulled_loc = fetch_and_register_registry_artifact(
            lambda: UnitOfWork(hub.worker.normal),
            project_id=proj_a,
            source=reg_source_valid,
            artifact_store=store,
        )
    assert pulled_content.archive_digest == reg_expected.archive_digest and pulled_loc.status == "verified"
    with UnitOfWork(hub.api.control) as uow:
        ok_reg2, unverified2 = verify_registry_artifacts_registered(
            uow.connection, proj_a, (reg_source_valid,),
        )
    assert ok_reg2 and not unverified2, (ok_reg2, unverified2)

    return {
        "unverified_reg_source": unverified_reg_source,
        "remote_binding_id": remote_binding_id,
        "remote_target": remote_target,
        "summary": {
            "local_selected_node_local": True,
            "remote_selected_hub_pull": True,
            "platform_mismatch_rejected": True,
            "corrupted_failover_to_hub_pull": True,
            "planned_corrupted_route_rejected": planned_err,
            "all_corrupted_missing_reported": sorted(list(missing_pairs)),
            "tag_only_registry_rejected": True,
            "unverified_registry_rejected": True,
            "fetched_registry_verified": True,
        },
    }


# ==============================================================================
# 场景 4：发布验证分离与测试输入不泄漏进正式环境
# ==============================================================================

def scenario_4_release_validation_and_no_leak(
    fixture,
    hub,
    api: TestClient,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    s1: dict,
    s2: dict,
    s3: dict,
    process_runner,
    backing_runner,
) -> dict:
    proj_a = s1["proj_a"]
    srev1 = s1["srev1"]
    build1_op = s2["build1_op"]
    build2_op = s2["build2_op"]

    # 4.1 缺少必检项（未登记 source_acceptances 且非 none 模式）发起发布验证被拒绝
    no_acc = api.post(
        f"/api/projects/{proj_a}/release-validations",
        json=StartReleaseValidationRequest(
            build_operation_id=build1_op,
            source_kind="source_revision",
            expected_project_revision=_project_revision(hub, proj_a),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-val-missing-acc"},
    )
    assert no_acc.status_code == 409 and no_acc.json()["code"] == "source_acceptance_required", (
        no_acc.status_code, no_acc.text,
    )

    # 4.2 登记通过的独立验收后，启动并跑通发布验证
    acc1_resp = api.post(
        f"/api/projects/{proj_a}/source-acceptances",
        json=RecordSourceAcceptanceRequest(
            source_revision_id=srev1,
            build_operation_id=build1_op,
            status="passed",
            required_checks=("api-health",),
            passed_checks=("api-health",),
            test_environment={"runner": "release-validation-isolated"},
            summary="独立验收脚本全部通过",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-acc1"},
    )
    assert acc1_resp.status_code == 201, acc1_resp.text
    acc1_id = acc1_resp.json()["acceptance_id"]

    val1_start = api.post(
        f"/api/projects/{proj_a}/release-validations",
        json=StartReleaseValidationRequest(
            build_operation_id=build1_op,
            source_kind="source_revision",
            source_acceptance_id=acc1_id,
            expected_project_revision=_project_revision(hub, proj_a),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-val1"},
    )
    assert val1_start.status_code == 202, val1_start.text
    val1_op = val1_start.json()["operation_id"]
    assert val1_start.json()["task_id"] is None

    captured: list[ComposeEnvironmentConfig] = []
    val1_done = _run_validation_executor(
        fixture, hub, val1_op,
        process_runner=process_runner, backing_runner=backing_runner,
        captured_configs=captured,
    )
    assert val1_done.state == "succeeded", val1_done
    assert captured and captured[0].parameters.get("SIGN_API_URL") == "http://validation.internal", captured

    val1_query = api.get(f"/api/projects/{proj_a}/release-validations/{val1_op}")
    assert val1_query.status_code == 200, val1_query.text
    val1_json = val1_query.json()
    assert val1_json["state"] == "succeeded"
    assert val1_json["verification_configuration"]["parameters"]["SIGN_API_URL"] == "http://validation.internal"

    # 先基于 val1 生成 Release V1（场景 5 也会对其做完整去重与查询核对）
    rel1_resp = api.post(
        f"/api/projects/{proj_a}/releases",
        json=CreateReleaseRequest(validation_operation_id=val1_op).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-create-release-v1"},
    )
    assert rel1_resp.status_code == 201, rel1_resp.text
    release_v1_id = rel1_resp.json()["object_id"]

    # 同时验证未校验镜像源在真实 prepare_deployment 中被拒绝为 registry_artifact_unverified
    env_preview_id, env_preview_target, env_preview_token = _create_target_and_env(
        hub, delivery_app, remote, proj_a, "s4-preview-env",
    )

    # 4.3 首次 config-preview 与首次 prepare_deployment：必须返回 config_needed 且绝不泄漏 http://validation.internal
    preview_resp = api.get(
        f"/api/projects/{proj_a}/environments/{env_preview_id}/config-preview",
        params={"release_id": release_v1_id},
    )
    assert preview_resp.status_code == 200, preview_resp.text
    assert "validation.internal" not in preview_resp.text, preview_resp.text
    preview = EnvironmentConfigPreview.model_validate(preview_resp.json())
    assert preview.compatible is False
    missing_param_names = {item.name for item in preview.missing_parameters}
    assert "SIGN_API_URL" in missing_param_names, preview.missing_parameters
    sign_preview_items = [item for item in preview.items if item.source_name == "SIGN_API_URL"]
    assert sign_preview_items and all(
        item.status == "missing" and item.next_value is None for item in sign_preview_items
    ), sign_preview_items

    prep_resp = api.post(
        f"/api/projects/{proj_a}/environments/{env_preview_id}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v1_id,
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-first-prepare"},
    )
    assert prep_resp.status_code == 200, prep_resp.text
    assert "validation.internal" not in prep_resp.text, prep_resp.text
    prep_body = prep_resp.json()
    assert prep_body["outcome"] == "config_needed" and prep_body["code"] == "deployment_configuration_required"
    assert prep_body["plan_id"] is None
    assert any(item["name"] == "SIGN_API_URL" for item in prep_body["missing_parameters"]), prep_body["missing_parameters"]

    # 补充验证 在真实 prepare_deployment 传入未经 fetch_and_register_registry_artifact 的镜像源被拒绝 registry_artifact_unverified
    env_reg_id, _, _ = _create_target_and_env(hub, delivery_app, remote, proj_a, "s4-reg-check")
    reg_materials = _upload_full_env_materials(
        api, proj_a, env_reg_id, api_token="reg-api-tok", jobs_token="reg-jobs-tok",
    )
    reg_prep = api.post(
        f"/api/projects/{proj_a}/environments/{env_reg_id}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v1_id,
            parameters={"SIGN_API_URL": "https://sign.prod.example.invalid"},
            secret_refs=reg_materials["secret_refs"],
            config_files=reg_materials["config_files"],
            resources=DEFAULT_QUOTA,
            registry_sources=(s3["unverified_reg_source"],),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-unverified-registry-plan"},
    )
    assert reg_prep.status_code == 409 and reg_prep.json()["code"] == "registry_artifact_unverified", (
        reg_prep.status_code, reg_prep.text,
    )

    # 4.4 验证验收记录被撤销 / 发布验证被撤销后均无法创建 Release
    # 4.4a 撤销 source_acceptance
    acc2a_resp = api.post(
        f"/api/projects/{proj_a}/source-acceptances",
        json=RecordSourceAcceptanceRequest(
            source_revision_id=srev1,
            build_operation_id=build2_op,
            status="passed",
            required_checks=("api-health",),
            passed_checks=("api-health",),
            summary="待撤销的独立验收",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-acc2a"},
    )
    assert acc2a_resp.status_code == 201, acc2a_resp.text
    acc2a = acc2a_resp.json()["acceptance_id"]
    val2a_resp = api.post(
        f"/api/projects/{proj_a}/release-validations",
        json=StartReleaseValidationRequest(
            build_operation_id=build2_op,
            source_kind="source_revision",
            source_acceptance_id=acc2a,
            expected_project_revision=_project_revision(hub, proj_a),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-val2a"},
    )
    assert val2a_resp.status_code == 202, val2a_resp.text
    val2a_op = val2a_resp.json()["operation_id"]
    val2a_done = _run_validation_executor(
        fixture, hub, val2a_op, process_runner=process_runner, backing_runner=backing_runner,
    )
    assert val2a_done.state == "succeeded", val2a_done
    rev_acc = api.post(
        f"/api/projects/{proj_a}/source-acceptances/{acc2a}/revoke",
        json={"reason": "acceptance_revoked_in_test"},
        headers={"Idempotency-Key": "s4-revoke-acc2a"},
    )
    assert rev_acc.status_code == 200 and rev_acc.json()["status"] == "revoked", (rev_acc.status_code, rev_acc.text)
    rel_after_acc_rev = api.post(
        f"/api/projects/{proj_a}/releases",
        json=CreateReleaseRequest(validation_operation_id=val2a_op).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-rel-after-acc-rev"},
    )
    assert rel_after_acc_rev.status_code == 409 and rel_after_acc_rev.json()["code"] == "source_acceptance_revoked", (
        rel_after_acc_rev.status_code, rel_after_acc_rev.text,
    )

    # 4.4b 撤销 release_validation
    acc2b_resp = api.post(
        f"/api/projects/{proj_a}/source-acceptances",
        json=RecordSourceAcceptanceRequest(
            source_revision_id=srev1,
            build_operation_id=build2_op,
            status="passed",
            required_checks=("api-health",),
            passed_checks=("api-health",),
            summary="用于发布验证撤销测试",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-acc2b"},
    )
    assert acc2b_resp.status_code == 201, acc2b_resp.text
    acc2b = acc2b_resp.json()["acceptance_id"]
    val2b_resp = api.post(
        f"/api/projects/{proj_a}/release-validations",
        json=StartReleaseValidationRequest(
            build_operation_id=build2_op,
            source_kind="source_revision",
            source_acceptance_id=acc2b,
            expected_project_revision=_project_revision(hub, proj_a),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-val2b"},
    )
    assert val2b_resp.status_code == 202, val2b_resp.text
    val2b_op = val2b_resp.json()["operation_id"]
    val2b_done = _run_validation_executor(
        fixture, hub, val2b_op, process_runner=process_runner, backing_runner=backing_runner,
    )
    assert val2b_done.state == "succeeded", val2b_done
    rev_val = api.post(
        f"/api/projects/{proj_a}/release-validations/{val2b_op}/revoke",
        json={"reason": "validation_revoked_in_test"},
        headers={"Idempotency-Key": "s4-revoke-val2b"},
    )
    assert rev_val.status_code == 200 and rev_val.json()["state"] == "revoked", (rev_val.status_code, rev_val.text)
    rel_after_val_rev = api.post(
        f"/api/projects/{proj_a}/releases",
        json=CreateReleaseRequest(validation_operation_id=val2b_op).model_dump(mode="json"),
        headers={"Idempotency-Key": "s4-rel-after-val-rev"},
    )
    assert rel_after_val_rev.status_code == 409 and rel_after_val_rev.json()["code"] == "release_validation_revoked", (
        rel_after_val_rev.status_code, rel_after_val_rev.text,
    )

    return {
        "acc1_id": acc1_id,
        "val1_op": val1_op,
        "release_v1_id": release_v1_id,
        "acc2b_id": acc2b,
        "summary": {
            "missing_acceptance_rejected": True,
            "validation_succeeded_with_isolated_sample": "http://validation.internal",
            "config_preview_config_needed_without_leak": True,
            "prepare_deployment_config_needed_without_leak": True,
            "unverified_registry_rejected_in_prepare": True,
            "revoked_acceptance_blocked_release": True,
            "revoked_validation_blocked_release": True,
        },
    }


# ==============================================================================
# 场景 5：独立 Release、去重、证据撤销阻止许可与三路失败分流
# ==============================================================================

def scenario_5_independent_release_dedup_revoke_and_triage(
    fixture,
    hub,
    api: TestClient,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    s1: dict,
    s2: dict,
    s4: dict,
    process_runner,
    backing_runner,
) -> dict:
    proj_a = s1["proj_a"]
    proj_b = s1["proj_b"]
    srev1 = s1["srev1"]
    build2_op = s2["build2_op"]
    val1_op = s4["val1_op"]
    release_v1_id = s4["release_v1_id"]

    # 5.1 核对无任务 Release 字段与结构
    rel1_view = api.get(f"/api/projects/{proj_a}/releases/{release_v1_id}")
    assert rel1_view.status_code == 200, rel1_view.text
    rel1_json = rel1_view.json()
    manifest = rel1_json["value"]
    assert manifest["task_id"] is None
    assert manifest["source_kind"] == "source_revision"
    assert len(manifest["config_manifest"]) > 0
    assert "node_runner_id" not in manifest and "archive_store_id" not in manifest

    # 5.2 不同幂等键对同一发布输入重复调用 create_release -> 返回同一 release_id，releases 表只增加 1 行
    with hub.api.control.connect() as db:
        releases_before = db.scalar(select(func.count()).select_from(releases).where(releases.c.project_id == proj_a))
    dup_resp = api.post(
        f"/api/projects/{proj_a}/releases",
        json=CreateReleaseRequest(validation_operation_id=val1_op).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-dedup-different-key"},
    )
    assert dup_resp.status_code == 201, dup_resp.text
    assert dup_resp.json()["object_id"] == release_v1_id
    with hub.api.control.connect() as db:
        releases_after = db.scalar(select(func.count()).select_from(releases).where(releases.c.project_id == proj_a))
    assert releases_after == releases_before == 1, (releases_before, releases_after)

    # 5.3 列表、有效性、收件箱、删除检查、跨两环境规划与审批均不崩 500
    list_resp = api.get(f"/api/projects/{proj_a}/releases")
    assert list_resp.status_code == 200 and any(item["object_id"] == release_v1_id for item in list_resp.json()["items"])
    validity_resp = api.get(f"/api/projects/{proj_a}/releases/{release_v1_id}/validity")
    assert validity_resp.status_code == 200 and validity_resp.json()["valid"] is True and not validity_resp.json()["reasons"]

    # 跨两个环境规划与审批
    env_1, target_1, token_1 = _create_target_and_env(hub, delivery_app, remote, proj_a, "s5-env-1")
    env_2, target_2, token_2 = _create_target_and_env(hub, delivery_app, remote, proj_a, "s5-env-2")
    mat_1 = _upload_full_env_materials(api, proj_a, env_1, api_token="s5-env1-api", jobs_token="s5-env1-jobs")
    mat_2 = _upload_full_env_materials(api, proj_a, env_2, api_token="s5-env2-api", jobs_token="s5-env2-jobs")

    prep_1 = api.post(
        f"/api/projects/{proj_a}/environments/{env_1}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v1_id,
            parameters={"SIGN_API_URL": "https://sign-1.example.invalid"},
            secret_refs=mat_1["secret_refs"],
            config_files=mat_1["config_files"],
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-prep-env1"},
    )
    assert prep_1.status_code == 201 and prep_1.json()["outcome"] == "planned", prep_1.text
    plan_1_id = prep_1.json()["plan_id"]
    plan_1_digest = prep_1.json()["plan_digest"]

    prep_2 = api.post(
        f"/api/projects/{proj_a}/environments/{env_2}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v1_id,
            parameters={"SIGN_API_URL": "https://sign-2.example.invalid"},
            secret_refs=mat_2["secret_refs"],
            config_files=mat_2["config_files"],
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-prep-env2"},
    )
    assert prep_2.status_code == 201 and prep_2.json()["outcome"] == "planned", prep_2.text
    plan_2_id = prep_2.json()["plan_id"]
    plan_2_digest = prep_2.json()["plan_digest"]

    # 此时两个待审批计划均无 task_id，查收件箱必须 200 正常返回
    inbox_resp = api.get(f"/api/projects/{proj_a}/inbox")
    assert inbox_resp.status_code == 200, inbox_resp.text
    inbox_data = inbox_resp.json()
    pending_ids = {item["plan_id"] for item in inbox_data["pending_approvals"]}
    assert {plan_1_id, plan_2_id} <= pending_ids, pending_ids
    for item in inbox_data["pending_approvals"]:
        if item["plan_id"] in {plan_1_id, plan_2_id}:
            assert item["task_id"] is None and item["source_revision_id"] == srev1

    # 审批两份计划
    for pid, pdig, key in ((plan_1_id, plan_1_digest, "s5-app-1"), (plan_2_id, plan_2_digest, "s5-app-2")):
        ap = api.post(
            f"/api/projects/{proj_a}/deployment-plans/{pid}/approvals",
            json=ApproveDeploymentPlanRequest(plan_digest=pdig).model_dump(mode="json"),
            headers={"Idempotency-Key": key},
        )
        assert ap.status_code == 200 and ap.json()["outcome"] == "approved", ap.text

    # 核对删除检查在存在无任务 Release 时正常工作（在 proj_b 删除已取消的 beta_task_id）
    beta_task = hub.tasks.query(hub.actor, s2["beta_task_id"])
    del_res = hub.tasks.delete(
        hub.actor,
        s2["beta_task_id"],
        DeleteTaskRequest(**guard(beta_task)),
        idempotency_key="s5-delete-beta-task",
    )
    assert del_res.status_code in {200, 409}, del_res.body

    # 5.4 审批后撤销发布验证证据 -> check_approval_current 立刻判失效、issue_permit 立刻拒绝签发新许可
    val_rev_resp = api.post(
        f"/api/projects/{proj_a}/release-validations",
        json=StartReleaseValidationRequest(
            build_operation_id=build2_op,
            source_kind="source_revision",
            source_acceptance_id=s4["acc2b_id"],
            expected_project_revision=_project_revision(hub, proj_a),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-val-for-revoke"},
    )
    assert val_rev_resp.status_code == 202, val_rev_resp.text
    val_rev_op = val_rev_resp.json()["operation_id"]
    val_rev_done = _run_validation_executor(
        fixture, hub, val_rev_op, process_runner=process_runner, backing_runner=backing_runner,
    )
    assert val_rev_done.state == "succeeded", val_rev_done
    rel_rev_resp = api.post(
        f"/api/projects/{proj_a}/releases",
        json=CreateReleaseRequest(validation_operation_id=val_rev_op).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-rel-for-revoke"},
    )
    assert rel_rev_resp.status_code == 201, rel_rev_resp.text
    rel_rev_id = rel_rev_resp.json()["object_id"]

    env_rev, target_rev, token_rev = _create_target_and_env(hub, delivery_app, remote, proj_a, "s5-env-revoke")
    mat_rev = _upload_full_env_materials(api, proj_a, env_rev, api_token="rev-api", jobs_token="rev-jobs")
    prep_rev = api.post(
        f"/api/projects/{proj_a}/environments/{env_rev}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=rel_rev_id,
            parameters={"SIGN_API_URL": "https://sign-rev.example.invalid"},
            secret_refs=mat_rev["secret_refs"],
            config_files=mat_rev["config_files"],
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-prep-revoke"},
    )
    assert prep_rev.status_code == 201 and prep_rev.json()["outcome"] == "planned", prep_rev.text
    plan_rev_id = prep_rev.json()["plan_id"]
    plan_rev_digest = prep_rev.json()["plan_digest"]
    ap_rev = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_rev_id}/approvals",
        json=ApproveDeploymentPlanRequest(plan_digest=plan_rev_digest).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-approve-revoke"},
    )
    assert ap_rev.status_code == 200 and ap_rev.json()["outcome"] == "approved", ap_rev.text

    # 先让节点 poll 拿到待执行的 deployment 包（还没签发任何许可）
    polled_rev = remote.poll(
        SecretStr(token_rev),
        RemotePoll(executor_instance=target_rev.executor_instance, generation=target_rev.generation),
    )
    assert polled_rev.code == "original_operation" and polled_rev.deployment is not None, polled_rev

    # 撤销该 Release 对应的发布验证证据
    revoke_val_resp = api.post(
        f"/api/projects/{proj_a}/release-validations/{val_rev_op}/revoke",
        json={"reason": "evidence_compromised"},
        headers={"Idempotency-Key": "s5-revoke-val-after-approve"},
    )
    assert revoke_val_resp.status_code == 200 and revoke_val_resp.json()["state"] == "revoked", (
        revoke_val_resp.status_code, revoke_val_resp.text,
    )

    val_after_rev = api.get(f"/api/projects/{proj_a}/releases/{rel_rev_id}/validity").json()
    assert val_after_rev["valid"] is False and "release_validation_revoked" in val_after_rev["reasons"]

    # 直接断言 check_approval_current 立即判失效
    with UnitOfWork(hub.api.control) as uow:
        ctx = delivery_context(uow, hub.actor, proj_a, "deployment.approve")
        plan_obj = read_object(uow.connection, proj_a, "plan", plan_rev_id)
        approval_obj = read_object(uow.connection, proj_a, "approval", plan_rev_id).value
        now = uow.connection.scalar(select(func.clock_timestamp()))
        try:
            check_approval_current(ctx, plan_obj, approval_obj, now)
        except TaskBoundaryError as err:
            assert err.code == "release_validation_revoked", err.code
        else:
            raise AssertionError("撤销发布验证证据后 check_approval_current 必须立刻判失效")

    # 直接断言 issue_permit 立刻拒绝签发新步骤许可
    _observe_and_send(remote, token_rev, target_rev, env_rev, polled_rev.deployment.plan.expected_state)
    try:
        _issue_permit(
            remote,
            token_rev,
            target_rev,
            polled_rev.deployment,
            polled_rev.deployment.plan.steps[0].step_id,
            polled_rev.deployment.plan.expected_state,
            [],
        )
    except TaskBoundaryError as err:
        assert err.code == "release_validation_revoked", err.code
    else:
        raise AssertionError("撤销发布验证证据后 issue_permit 必须立刻拒绝签发许可")

    # 5.5 三路失败分流：环境配置 / 节点容量 / 仓库代码（含同计划重复触发返回同一 task_id 且 already_exists=True）
    with hub.api.control.connect() as db:
        proj_a_tasks_before = db.scalar(select(func.count()).select_from(tasks).where(tasks.c.project_id == proj_a))
    assert proj_a_tasks_before == 0

    # 路 1：环境配置类失败（在 env_1 的 plan_1 上模拟 runtime_input_check 失败 -> remote_secret_reference_unavailable）
    _fail_deployment_at_step(
        remote, token_1, target_1, env_1,
        fail_step_id="runtime_input_check",
        reason_code="remote_secret_reference_unavailable",
    )
    triage_cfg = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_1_id}/rework",
        json=CreateDeploymentReworkRequest().model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-triage-cfg"},
    )
    assert triage_cfg.status_code in {200, 201}, triage_cfg.text
    cfg_body = triage_cfg.json()
    assert cfg_body["category"] == "environment_config", cfg_body
    assert cfg_body["task_id"] is None and cfg_body["todo_id"] is not None, cfg_body
    with hub.api.control.connect() as db:
        todo_row = db.execute(select(delivery_config_todos).where(
            delivery_config_todos.c.todo_id == cfg_body["todo_id"],
        )).mappings().one()
        assert todo_row["state"] == "open" and todo_row["binding_id"] == env_1
        assert db.scalar(select(func.count()).select_from(tasks).where(tasks.c.project_id == proj_a)) == 0

    # 路 2：节点/容量类失败（在 env_2 的 plan_2 上模拟 artifact_prepare 失败 -> remote_archive_space_insufficient）
    _fail_deployment_at_step(
        remote, token_2, target_2, env_2,
        fail_step_id="artifact_prepare",
        reason_code="remote_archive_space_insufficient",
    )
    triage_cap = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_2_id}/rework",
        json=CreateDeploymentReworkRequest().model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-triage-cap"},
    )
    assert triage_cap.status_code in {200, 201}, triage_cap.text
    cap_body = triage_cap.json()
    assert cap_body["category"] == "node_or_capacity", cap_body
    assert cap_body["task_id"] is None and cap_body["todo_id"] is None and cap_body["recommended_action"], cap_body
    with hub.api.control.connect() as db:
        assert db.scalar(select(func.count()).select_from(tasks).where(tasks.c.project_id == proj_a)) == 0

    # 路 3：仓库代码类失败（准备 env_3 审批计划并模拟 service_update 崩溃 -> remote_service_update_failed）
    env_3, target_3, token_3 = _create_target_and_env(hub, delivery_app, remote, proj_a, "s5-env-code-fail")
    mat_3 = _upload_full_env_materials(api, proj_a, env_3, api_token="s5-env3-api", jobs_token="s5-env3-jobs")
    prep_3 = api.post(
        f"/api/projects/{proj_a}/environments/{env_3}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v1_id,
            parameters={"SIGN_API_URL": "https://sign-3.example.invalid"},
            secret_refs=mat_3["secret_refs"],
            config_files=mat_3["config_files"],
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-prep-env3"},
    )
    assert prep_3.status_code == 201 and prep_3.json()["outcome"] == "planned", prep_3.text
    plan_3_id = prep_3.json()["plan_id"]
    ap_3 = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_3_id}/approvals",
        json=ApproveDeploymentPlanRequest(plan_digest=prep_3.json()["plan_digest"]).model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-app-3"},
    )
    assert ap_3.status_code == 200 and ap_3.json()["outcome"] == "approved", ap_3.text

    _fail_deployment_at_step(
        remote, token_3, target_3, env_3,
        fail_step_id="service_update",
        reason_code="remote_service_update_failed",
    )
    triage_code_1 = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_3_id}/rework",
        json=CreateDeploymentReworkRequest().model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-triage-code-1"},
    )
    assert triage_code_1.status_code in {200, 201}, (triage_code_1.status_code, triage_code_1.text)
    code_body_1 = triage_code_1.json()
    assert code_body_1["category"] == "repository_code", code_body_1
    assert code_body_1["task_id"] is not None and code_body_1["already_exists"] is False, code_body_1

    # 对同一计划用不同幂等键再次触发返工 -> 返回同一个 task_id 且 already_exists == True
    triage_code_2 = api.post(
        f"/api/projects/{proj_a}/deployment-plans/{plan_3_id}/rework",
        json=CreateDeploymentReworkRequest().model_dump(mode="json"),
        headers={"Idempotency-Key": "s5-triage-code-2-different-key"},
    )
    assert triage_code_2.status_code in {200, 201}, (triage_code_2.status_code, triage_code_2.text)
    code_body_2 = triage_code_2.json()
    assert code_body_2["category"] == "repository_code"
    assert code_body_2["task_id"] == code_body_1["task_id"] and code_body_2["already_exists"] is True, code_body_2

    return {
        "summary": {
            "release_v1_id": release_v1_id,
            "dedup_same_release_id_single_row": True,
            "no_task_release_views_and_dual_env_ok": True,
            "revoked_validation_blocked_check_approval_and_issue_permit": True,
            "triage_environment_config": {"todo_id": cfg_body["todo_id"], "task_created": False},
            "triage_node_or_capacity": {"recommended_action": cap_body["recommended_action"], "task_created": False},
            "triage_repository_code": {"task_id": code_body_1["task_id"], "second_call_already_exists": True},
        },
    }


# ==============================================================================
# 场景 6：按目标顺序逐环境部署与缺配置补齐后续跑原 Release
# ==============================================================================

def scenario_6_ordered_envs_config_todo_and_resume(
    fixture,
    hub,
    api: TestClient,
    store: ArtifactStore,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    scratch: Path,
    process_runner,
    backing_runner,
) -> dict:
    # 创建干净项目 proj_auto，开启 auto_deploy=True 并提供默认配额（仅缺外部参数 SIGN_API_URL 和证书 client_cert）
    proj_auto = _create_project(
        hub,
        "p4-auto",
        "阶段四顺序自动交付",
        automation=ProjectAutomationSettings(
            delivery_policy=DeliveryPolicy(
                target_branch="main",
                auto_deploy=True,
                default_resources=DEFAULT_QUOTA,
            ),
        ),
    ).project_id

    upstream_auto = scratch / "upstream-auto"
    base_files = {
        "cloudhelm.project.json": json.dumps(DESCRIPTOR_AUTO_NONE, indent=2),
        "compose.yaml": COMPOSE_AUTO_V1,
        "Dockerfile": SAMPLE_DOCKERFILE,
        "app.py": 'VERSION = "V0"\n',
    }
    _init_git_repo(upstream_auto, base_files, message="auto V0")

    # 导入 V0，再提交拉取 V1，便于用 V0 在 env-a 建立同配置预授权模板，确保 delivery_1 触发前 V1 零计划
    imp0 = api.post(
        f"/api/projects/{proj_auto}/repositories",
        json=ImportGitSourceRequest(
            expected_project_revision=_project_revision(hub, proj_auto),
            source_kind="git_url",
            repository_url="https://example.invalid/p4-auto.git",
            git_ref="main",
            target_branch="refs/heads/main",
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s6-import-v0"},
    )
    assert imp0.status_code == 202, imp0.text
    auto_repo_id = imp0.json()["repository_id"]
    st0, _, reg0 = _execute_import_or_fetch(hub, imp0.json()["operation_id"], upstream_auto)
    assert st0 == "registered" and reg0 is not None
    srev_v0 = reg0.source_revision_id

    _commit_update(upstream_auto, {"app.py": 'VERSION = "V1"\n'}, message="auto V1")
    f1 = api.post(
        f"/api/projects/{proj_auto}/repositories/{auto_repo_id}/fetches",
        json=FetchGitSourceRequest(expected_project_revision=_project_revision(hub, proj_auto), git_ref="main").model_dump(mode="json"),
        headers={"Idempotency-Key": "s6-fetch-v1"},
    )
    assert f1.status_code == 202, f1.text
    st1, _, reg1 = _execute_import_or_fetch(hub, f1.json()["operation_id"], upstream_auto)
    assert st1 == "registered" and reg1 is not None
    srev_v1 = reg1.source_revision_id

    def _build_validate_release(srev_id: str, files_dict: dict[str, str], label: str) -> str:
        defn = DEFINITION_MOD.definition_for_source_revision(
            {k: v.encode("utf-8") for k, v in files_dict.items()},
            platform="linux/amd64",
        )
        b_resp = api.post(
            f"/api/projects/{proj_auto}/builds",
            json=RequestBuildRequest(
                source_kind="source_revision",
                source_revision_id=srev_id,
                definition=defn,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": f"s6-build-{label}"},
        )
        assert b_resp.status_code == 202, b_resp.text
        b_op = b_resp.json()["operation_id"]
        c_api, _ = _publish_oci_to_store(store, scratch, f"auto-api-{label}", platform="linux/amd64")
        _complete_build_in_hub(hub, store, b_op, {"api": c_api})
        v_resp = api.post(
            f"/api/projects/{proj_auto}/release-validations",
            json=StartReleaseValidationRequest(
                build_operation_id=b_op,
                source_kind="source_revision",
                expected_project_revision=_project_revision(hub, proj_auto),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": f"s6-val-{label}"},
        )
        assert v_resp.status_code == 202, v_resp.text
        v_op = v_resp.json()["operation_id"]
        v_done = _run_validation_executor(
            fixture, hub, v_op, process_runner=process_runner, backing_runner=backing_runner,
        )
        assert v_done.state == "succeeded", v_done
        r_resp = api.post(
            f"/api/projects/{proj_auto}/releases",
            json=CreateReleaseRequest(validation_operation_id=v_op).model_dump(mode="json"),
            headers={"Idempotency-Key": f"s6-rel-{label}"},
        )
        assert r_resp.status_code == 201, r_resp.text
        return r_resp.json()["object_id"]

    # 先不开启 autopilot Worker，手动创建 V0 与 V1 避免创建 Release 时顺带抢跑
    saved_autopilot = api.app.state.runtime.releases.autopilot_client
    api.app.state.runtime.releases.autopilot_client = None
    try:
        release_v0_id = _build_validate_release(srev_v0, base_files, "v0")
        release_v1_id = _build_validate_release(srev_v1, {**base_files, "app.py": 'VERSION = "V1"\n'}, "v1")
    finally:
        api.app.state.runtime.releases.autopilot_client = saved_autopilot

    # 准备 env-a（配齐配置 + 预授权）与 env-b（缺外部证书/参数）
    env_a, target_a, token_a = _create_target_and_env(hub, delivery_app, remote, proj_auto, "env-a")
    env_b, target_b, token_b = _create_target_and_env(hub, delivery_app, remote, proj_auto, "env-b")

    # 给 env-a 上传证书并采用配置，用 V0 生成预授权基准计划（env-a 上 V1 尚未有任何计划）
    cert_a = api.post(
        f"/api/projects/{proj_auto}/environments/{env_a}/secrets",
        json={
            "name": "client_cert",
            "kind": "file",
            "content_base64": base64.b64encode(b"ENV-A-CLIENT-P12").decode("ascii"),
            "filename": "client.p12",
        },
    )
    assert cert_a.status_code == 201, cert_a.text
    cert_a_ref = cert_a.json()["secret_ref"]
    baseline_prep = api.post(
        f"/api/projects/{proj_auto}/environments/{env_a}/prepare-deployment",
        json=PrepareDeploymentRequest(
            release_id=release_v0_id,
            parameters={"SIGN_API_URL": "https://sign-a.prod.example.invalid"},
            secret_refs={"client_cert": cert_a_ref},
            resources=DEFAULT_QUOTA,
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s6-env-a-baseline-v0"},
    )
    assert baseline_prep.status_code == 201 and baseline_prep.json()["outcome"] == "planned", baseline_prep.text
    baseline_plan_id = baseline_prep.json()["plan_id"]

    # 为 env-a 设置环境预授权
    auth_resp = api.post(
        f"/api/projects/{proj_auto}/environments/{env_a}/preauthorization",
        json=SetEnvironmentAuthorization(
            expected_revision=0,
            scope=EnvironmentScope(
                source_id=auto_repo_id,
                target_branch="main",
                actions=("deploy",),
                resources=HOST_CAPACITY,
                migration="none",
                configuration_plan_id=baseline_plan_id,
                expires_at=datetime.now(UTC) + timedelta(hours=2),
            ),
        ).model_dump(mode="json"),
        headers={"Idempotency-Key": "s6-env-a-preauth"},
    )
    assert auth_resp.status_code == 200, auth_resp.text
    grant_a = EnvironmentAuthorization.model_validate(auth_resp.json())

    # 启动真实 DBOS Worker，消费 autopilot + control 队列
    with _autopilot_worker(fixture, hub):
        # 6.1 从 Release V1 发起顺序交付 delivery_1(binding_ids=(env-a, env-b))
        deliv_resp = api.post(
            f"/api/projects/{proj_auto}/deliveries",
            json=StartProjectDeliveryRequest(
                release_id=release_v1_id,
                binding_ids=(env_a, env_b),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s6-start-delivery-v1"},
        )
        assert deliv_resp.status_code == 202, deliv_resp.text
        delivery_1 = deliv_resp.json()["delivery_id"]

        # 找到入队的 release.prepare_deployments 工作流并等待执行完成
        with hub.api.control.connect() as db:
            wf1 = db.scalar(select(autopilot_jobs.c.workflow_id).where(
                autopilot_jobs.c.project_id == proj_auto,
                autopilot_jobs.c.action == "release.prepare_deployments",
                autopilot_jobs.c.dedupe_key == f"auto-prepare-deployments-{delivery_1}",
            ))
        assert wf1 is not None
        res_wf1 = _wait_workflow(hub, wf1)
        assert (res_wf1["state"], res_wf1["reason_code"]) == ("waiting_external", "deployment_queued"), res_wf1

        # 严格断言：只为 env-a 生成了 V1 计划并命中预授权批准；env-b 无计划也无待办！
        v1_plans = [
            item for item in delivery_app.list_deployments(hub.actor, proj_auto).items
            if item.plan.value.release_id == release_v1_id
        ]
        assert len(v1_plans) == 1, [p.plan.value.binding.binding_id for p in v1_plans]
        plan_a_view = v1_plans[0]
        assert plan_a_view.plan.value.binding.binding_id == env_a
        assert plan_a_view.status == "awaiting_remote_agent"
        assert plan_a_view.approval is not None and plan_a_view.approval.preauthorization_revision == grant_a.revision

        with hub.api.control.connect() as db:
            env_b_todos_before = db.scalar(select(func.count()).select_from(delivery_config_todos).where(
                delivery_config_todos.c.project_id == proj_auto,
                delivery_config_todos.c.binding_id == env_b,
            ))
        assert env_b_todos_before == 0

        # 等待 env-a 对应的 deployment 交接工作流完成入队 staging
        with hub.api.control.connect() as db:
            dep_wf_a = db.scalar(select(workflow_bindings.c.workflow_id).where(
                workflow_bindings.c.business_kind == "deployment",
                workflow_bindings.c.business_id == plan_a_view.plan.object_id,
            ))
        assert dep_wf_a is not None
        _wait_workflow(hub, dep_wf_a)

        # 6.2 模拟 env-a 完成部署并通过 health_verify 上线观察 -> 自动唤醒并推进到 env-b
        _complete_deployment_via_remote(remote, token_a, target_a, env_a)

        # 查找由 RemoteApplication.report 同事务入队的 auto-next-env 工作流并等待完成
        wf_next_b = None
        until = time.monotonic() + 10
        while wf_next_b is None and time.monotonic() < until:
            with hub.api.control.connect() as db:
                wf_next_b = db.scalar(select(autopilot_jobs.c.workflow_id).where(
                    autopilot_jobs.c.project_id == proj_auto,
                    autopilot_jobs.c.action == "release.prepare_deployments",
                    autopilot_jobs.c.dedupe_key.like("auto-next-env-%"),
                ))
            if wf_next_b is None:
                time.sleep(0.1)
        assert wf_next_b is not None, "env-a 通过上线观察后未自动入队下一环境推进任务"
        res_wf_b = _wait_workflow(hub, wf_next_b)
        assert (res_wf_b["state"], res_wf_b["reason_code"]) == ("waiting_user", "deployment_configuration_required"), res_wf_b

        # 验证写入了持久化 delivery_config_todos(delivery_id=delivery_1, binding_id=env-b, release_id=V1) 且收件箱可见
        with hub.api.control.connect() as db:
            todo_v1 = db.execute(select(delivery_config_todos).where(
                delivery_config_todos.c.project_id == proj_auto,
                delivery_config_todos.c.delivery_id == delivery_1,
                delivery_config_todos.c.binding_id == env_b,
                delivery_config_todos.c.release_id == release_v1_id,
                delivery_config_todos.c.state == "open",
            )).mappings().one_or_none()
        assert todo_v1 is not None, "env-b 未写入持久化缺配置待办"
        inbox_before_v2 = QueryApplication(hub.api.normal, "ordered-delivery-s6").inbox(hub.actor, proj_auto)
        matched_before = [
            item for item in inbox_before_v2.config_needed
            if item.delivery_id == delivery_1 and item.binding_id == env_b and item.release_id == release_v1_id
        ]
        assert len(matched_before) == 1, inbox_before_v2.config_needed
        assert any(p.name == "SIGN_API_URL" for p in matched_before[0].missing_parameters)
        assert any(s.name == "client_cert" for s in matched_before[0].missing_secret_slots)

        # 6.3 关键回归场景（08-deployment-config.md §7）：再发布一版新 Release V2！
        _commit_update(upstream_auto, {"app.py": 'VERSION = "V2"\n'}, message="auto V2")
        f2 = api.post(
            f"/api/projects/{proj_auto}/repositories/{auto_repo_id}/fetches",
            json=FetchGitSourceRequest(expected_project_revision=_project_revision(hub, proj_auto), git_ref="main").model_dump(mode="json"),
            headers={"Idempotency-Key": "s6-fetch-v2"},
        )
        assert f2.status_code == 202, f2.text
        st2, _, reg2 = _execute_import_or_fetch(hub, f2.json()["operation_id"], upstream_auto)
        assert st2 == "registered" and reg2 is not None
        srev_v2 = reg2.source_revision_id

        # 仅创建 V2（不额外发起新交付），再检查收件箱
        api.app.state.runtime.releases.autopilot_client = None
        try:
            release_v2_id = _build_validate_release(srev_v2, {**base_files, "app.py": 'VERSION = "V2"\n'}, "v2")
        finally:
            api.app.state.runtime.releases.autopilot_client = hub.client
        assert release_v2_id != release_v1_id

        # 断言收件箱里 delivery_1 在 env-b 针对 V1 的缺配置待办依然存在、没有消失！
        inbox_after_v2 = api.get(f"/api/projects/{proj_auto}/inbox")
        assert inbox_after_v2.status_code == 200, inbox_after_v2.text
        v1_todos_in_inbox = [
            item for item in inbox_after_v2.json()["config_needed"]
            if item["delivery_id"] == delivery_1
            and item["binding_id"] == env_b
            and item["release_id"] == release_v1_id
        ]
        assert len(v1_todos_in_inbox) == 1, inbox_after_v2.json()["config_needed"]

        # 6.4 用户在 env-b 上传证书并保存采用 V1 的配置修订（带 delivery_id=delivery_1）
        cert_b = api.post(
            f"/api/projects/{proj_auto}/environments/{env_b}/secrets",
            json={
                "name": "client_cert",
                "kind": "file",
                "content_base64": base64.b64encode(b"ENV-B-CLIENT-P12").decode("ascii"),
                "filename": "client.p12",
            },
        )
        assert cert_b.status_code == 201, cert_b.text
        cert_b_ref = cert_b.json()["secret_ref"]

        cfg_b_id = "cfg-envb-v1-" + uuid4().hex[:12]
        cfg_b_resp = api.post(
            f"/api/projects/{proj_auto}/environments/{env_b}/configurations",
            json=CreateEnvironmentConfigRequest(
                release_id=release_v1_id,
                expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id=cfg_b_id,
                    parameters={"SIGN_API_URL": "https://sign-b.prod.example.invalid", "LOG_LEVEL": "info"},
                    secret_refs={"client_cert": cert_b_ref},
                ),
                resources=DEFAULT_QUOTA,
                delivery_id=delivery_1,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s6-adopt-envb-v1-config"},
        )
        assert cfg_b_resp.status_code == 201, cfg_b_resp.text

        # 验证同事务已唤醒带新去重键（resume-cfg-*）的推进任务，且原待办已关闭为 resolved
        with hub.api.control.connect() as db:
            resolved_todo = db.execute(select(delivery_config_todos).where(
                delivery_config_todos.c.todo_id == todo_v1["todo_id"],
            )).mappings().one()
            assert resolved_todo["state"] == "resolved" and resolved_todo["resolved_config_revision_id"] == cfg_b_id
            resume_job = db.execute(select(autopilot_jobs).where(
                autopilot_jobs.c.project_id == proj_auto,
                autopilot_jobs.c.action == "release.prepare_deployments",
                autopilot_jobs.c.dedupe_key.like("resume-cfg-%"),
            )).mappings().one_or_none()
        assert (
            resume_job is not None
            and resume_job["subject_kind"] == "delivery"
            and resume_job["subject_id"] == delivery_1
        ), resume_job

        res_resume = _wait_workflow(hub, resume_job["workflow_id"])
        assert res_resume["state"] == "waiting_user" and res_resume["reason_code"] == "deployment_manual_approval_required", res_resume

        # 严格断言：为 env-b 生成的部署计划绑定的是原 V1（绝不是 V2！）
        env_b_plans = [
            item for item in delivery_app.list_deployments(hub.actor, proj_auto).items
            if item.plan.value.binding.binding_id == env_b
        ]
        assert len(env_b_plans) == 1, env_b_plans
        plan_b_v1 = env_b_plans[0].plan.value
        assert plan_b_v1.release_id == release_v1_id and plan_b_v1.release_id != release_v2_id, plan_b_v1.release_id
        assert plan_b_v1.configuration.configuration.config_revision_id == cfg_b_id

        # 6.5 只修改普通运行参数（LOG_LEVEL: info -> debug）时复用原 Release 和镜像，只重做部署计划，不重做构建和验证
        with hub.api.control.connect() as db:
            builds_before = db.scalar(select(func.count()).select_from(build_runs).where(build_runs.c.project_id == proj_auto))
            vals_before = db.scalar(select(func.count()).select_from(release_validations).where(release_validations.c.project_id == proj_auto))
            rels_before = db.scalar(select(func.count()).select_from(releases).where(releases.c.project_id == proj_auto))

        param_change_prep = api.post(
            f"/api/projects/{proj_auto}/environments/{env_b}/prepare-deployment",
            json=PrepareDeploymentRequest(
                release_id=release_v1_id,
                parameters={"SIGN_API_URL": "https://sign-b.prod.example.invalid", "LOG_LEVEL": "debug"},
                secret_refs={"client_cert": cert_b_ref},
                resources=DEFAULT_QUOTA,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "s6-runtime-param-only-change"},
        )
        assert param_change_prep.status_code == 201 and param_change_prep.json()["outcome"] == "planned", param_change_prep.text
        plan_b_v1_debug_id = param_change_prep.json()["plan_id"]
        assert plan_b_v1_debug_id != plan_b_v1.plan_id

        with UnitOfWork(hub.api.control) as uow:
            plan_debug = read_object(uow.connection, proj_auto, "plan", plan_b_v1_debug_id).value
        assert plan_debug.release_id == release_v1_id
        assert plan_debug.manifest_digest == plan_b_v1.manifest_digest
        assert plan_debug.normalized_spec.services["api"].image == plan_b_v1.normalized_spec.services["api"].image
        assert plan_debug.normalized_spec.services["api"].environment["LOG_LEVEL"] == "debug"

        with hub.api.control.connect() as db:
            builds_after = db.scalar(select(func.count()).select_from(build_runs).where(build_runs.c.project_id == proj_auto))
            vals_after = db.scalar(select(func.count()).select_from(release_validations).where(release_validations.c.project_id == proj_auto))
            rels_after = db.scalar(select(func.count()).select_from(releases).where(releases.c.project_id == proj_auto))
        assert (builds_after, vals_after, rels_after) == (builds_before, vals_before, rels_before), (
            (builds_before, vals_before, rels_before),
            (builds_after, vals_after, rels_after),
        )

    return {
        "summary": {
            "delivery_id": delivery_1,
            "release_v1_id": release_v1_id,
            "release_v2_id": release_v2_id,
            "env_a_auto_approved_first_only": True,
            "env_b_blocked_until_env_a_health_verify": True,
            "env_b_v1_todo_survived_v2_release": True,
            "resume_job_dedupe_key": resume_job["dedupe_key"],
            "env_b_resumed_original_v1_plan_id": plan_b_v1.plan_id,
            "runtime_param_change_reused_release_no_rebuild": True,
        },
    }


# ==============================================================================
# 套件入口
# ==============================================================================

def _make_tree_writable(root: Path) -> None:
    if not root.exists():
        return
    for current, dirs, files in os.walk(root):
        try:
            os.chmod(current, 0o700)
        except OSError:
            pass
        for name in dirs:
            try:
                os.chmod(os.path.join(current, name), 0o700)
            except OSError:
                pass
        for name in files:
            try:
                os.chmod(os.path.join(current, name), 0o600)
            except OSError:
                pass


def main() -> int:
    report: dict[str, object] = {
        "suite": "source_build_and_release",
        "status": "passed",
        "scenarios": {},
    }
    failures: list[str] = []

    with TemporaryDirectory(prefix="ch-release-state-") as state_root, TemporaryDirectory(prefix="ch-release-scratch-") as scratch_root:
        scratch = Path(scratch_root)
        secret_key_file = _create_delivery_secret_key_file(scratch)
        env_patch = {
            "CLOUDHELM_STATE_ROOT": state_root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(secret_key_file),
            "CLOUDHELM_REMOTE_PORT": "1",
        }
        with patch.dict(os.environ, env_patch):
            with isolated_hub() as source, services(*source) as hub:
                fixture, _ = source
                hub_artifacts_dir = hub.directory / "artifacts"
                hub_artifacts_dir.mkdir(mode=0o700, exist_ok=True)
                os.environ["CLOUDHELM_REMOTE_ARTIFACT_ROOT"] = str(hub_artifacts_dir)
                try:
                    # 注册非项目成员用户 outsider 与验证用本地资源宿主
                    admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
                    try:
                        identity = IdentityMaintenance(admin_engine)
                        identity.create_user(CreateUserRequest(user_id="outsider", display_name="非项目成员"))
                        outsider_sess = identity.issue_session(IssueSessionRequest(
                            user_id="outsider",
                            credential_file=str(fixture.runtime_dir / "outsider-session"),
                        ))
                        outsider_actor = _authenticated_actor("outsider", outsider_sess.session_id, 1)
                        with UnitOfWork(admin_engine) as uow:
                            process_runner, backing_runner = register_host(
                                uow, runner_configuration().registrations[0], preview=True,
                            )
                    finally:
                        admin_engine.dispose()

                    local_registry = LocalTestRegistry(hub.directory, archive_root=hub_artifacts_dir)
                    delivery_app = DeliveryApplication(
                        hub.api.normal,
                        hub.api.control,
                        enqueue_deployment=engineering_enqueuer(hub.client, "deployment"),
                        autopilot_client=hub.client,
                    )
                    remote_app = RemoteApplication(
                        hub.worker.normal,
                        artifact_store=ArtifactStore(hub_artifacts_dir),
                        client=hub.client,
                    )
                    api_client, actor_box, _ = _build_api_client(
                        hub,
                        delivery_app=delivery_app,
                        registry_reg=local_registry.registration,
                    )

                    with (
                        closing(ArtifactStore(hub_artifacts_dir)) as store,
                        closing(api_client),
                        patch.object(REGISTRY_MOD, "EngineeringRegistry", return_value=local_registry),
                        patch.object(deployment_readiness, "channel_available", return_value=True),
                    ):
                        ctx: dict[str, dict] = {}
                        steps = [
                            ("scenario_1_repositories", lambda: scenario_1_repositories_revisions_and_compose(
                                hub, api_client, actor_box, outsider_actor, scratch,
                            )),
                            ("scenario_2_builds", lambda: scenario_2_independent_and_reusable_builds(
                                hub, api_client, store, ctx["scenario_1_repositories"], scratch,
                            )),
                            ("scenario_3_artifacts", lambda: scenario_3_artifact_locations_failover_and_registry(
                                fixture, hub, store, delivery_app, remote_app,
                                ctx["scenario_1_repositories"], ctx["scenario_2_builds"], scratch,
                            )),
                            ("scenario_4_validation", lambda: scenario_4_release_validation_and_no_leak(
                                fixture, hub, api_client, delivery_app, remote_app,
                                ctx["scenario_1_repositories"], ctx["scenario_2_builds"], ctx["scenario_3_artifacts"],
                                process_runner, backing_runner,
                            )),
                            ("scenario_5_releases", lambda: scenario_5_independent_release_dedup_revoke_and_triage(
                                fixture, hub, api_client, delivery_app, remote_app,
                                ctx["scenario_1_repositories"], ctx["scenario_2_builds"], ctx["scenario_4_validation"],
                                process_runner, backing_runner,
                            )),
                            ("scenario_6_ordered_delivery", lambda: scenario_6_ordered_envs_config_todo_and_resume(
                                fixture, hub, api_client, store, delivery_app, remote_app,
                                scratch, process_runner, backing_runner,
                            )),
                        ]
                        for name, fn in steps:
                            started = time.monotonic()
                            try:
                                out = fn()
                                ctx[name] = out
                                report["scenarios"][name] = {
                                    "status": "passed",
                                    "duration_sec": round(time.monotonic() - started, 3),
                                    "details": out.get("summary", {}),
                                }
                            except Exception as exc:
                                failures.append(name)
                                report["status"] = "failed"
                                report["scenarios"][name] = {
                                    "status": "failed",
                                    "duration_sec": round(time.monotonic() - started, 3),
                                    "error_type": type(exc).__name__,
                                    "error": str(exc),
                                    "traceback": traceback.format_exc(),
                                }
                                if name in {"scenario_1_repositories", "scenario_2_builds", "scenario_3_artifacts", "scenario_4_validation"}:
                                    break
                finally:
                    _make_tree_writable(hub.directory)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
