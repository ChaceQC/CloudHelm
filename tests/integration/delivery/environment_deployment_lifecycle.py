"""环境部署、回滚、独立维护、远端通道与预授权顺序交付端到端集成测试套件。

在真实隔离临时 PostgreSQL + 真实 FastAPI Hub API / Remote HTTP 路由 + 真实 SQLite Ledger / Agent +
真实 DBOS 队列上，端到端验证 6 组核心场景：
1. 组 1（线上版本与密钥三态）：统一线上版本、升级中断与解锁保留、部分更新混合版本、密钥与配置文件三态、观测过期与执行器接管阻断。
2. 组 2（回滚与迁移风险校验）：按历史部署与按指定 Release 回滚、缺配置不恢复已撤销旧密钥、数据库版本缺失/迁移链不兼容阻止、
   勾选迁移风险确认仍经完整校验（撤销 Release 证据与撤销镜像仓库凭据均拒）、多服务逐服务停机范围。
3. 组 3（占坑清理与最小化下发）：首次许可前断线占坑自动清理与已签发许可保留、registry 模式无库自定义服务名首装/二次首装 closeout、
   按步骤按服务最小化下发 bundle-inputs、已结束操作迟到上报仅归档不污染 remote_results、数据库密码轮换排入
   database_prepare(mode="rotate")、containers._atomic_write_readonly 对 0400 机密文件拒绝降级 0444。
4. 组 4（独立维护与备份恢复）：无活跃故障独立重启（排除初始化服务）与关联故障不自动关单、维护权限矩阵（developer/agent 403，
   maintenance.request/approve 生效）、预授权自动重启与自动备份但恢复强制人工审批、备份/恢复在线许可拒签与部分覆盖保护。
5. 组 5（远端显式通道与应急门控）：显式 kind 通道分发、65 条到期探针分批 64 + 1、慢探针阻塞期间主循环及时领停止指令、
   异步探针与日志证据独立上报、应急交还未确认前暂停普通部署与维护派发（以及真实 HTTP Channel 空闲轮询核对）。
6. 组 6（预授权自动部署与监测唤醒）：双环境预授权自动部署与撤权同事务即时停止、上线确认后自动启用监测并停在 pending_first_sample、
   首轮探针失败不推进下一环境、首轮全部通过后同事务唤醒并推进下一环境。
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
import sys
from tempfile import TemporaryDirectory
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.application import AgentRuntimeApplication
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.delivery.autopilot import enqueue_autopilot
from modules.delivery.cancel_application import cancel_deployment, cancellation_status
from modules.delivery.deployment_application import DeliveryApplication
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets,
    environment_bindings,
    target_observations,
)
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.orchestration.remote_http import create_app as create_remote_http_app
from modules.delivery.remote_tables import remote_results
from modules.delivery.target_facts import (
    ExecutorReconcileSelection,
    ExecutorStartup,
    begin_target_executor_reconciliation,
    collect_target_registration,
    complete_target_executor_reconciliation,
    register_target,
)
from modules.identity.actors import RecordedCommandActor, _COMMAND_PROOF, _authenticated_actor
from modules.identity.bootstrap import IdentityMaintenance
from modules.common.errors import IdentityError
from modules.identity.tables import project_policies
from modules.maintenance.application import poll_maintenance_work
from modules.maintenance.backups import (
    approve_backup,
    approve_restore,
    create_backup,
    create_restore,
)
from modules.maintenance.restarts import approve_restart, create_restart
from modules.operations.application import remove_probe_policy, save_policy
from modules.operations.drift import latest_drift
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from modules.operations.incidents import evaluate as evaluate_incidents
from modules.operations.repair_live import resolve_live_source
from modules.operations.tables import incidents, probe_policies, probe_samples, probe_schedules
from modules.projects.commands import ProjectApplication
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations
from modules.releases.validation import revoke_release_validation
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.cancellation import CancelDeploymentRequest, RemoteStopReceipt
from packages.contracts.deployments.closeout import RemoteCloseoutReceipt, archive_closeout_scope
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
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import (
    EnvironmentState,
    ObservedService,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CloseDeploymentRequest,
    CreateDeploymentPlanRequest,
    CreateEnvironmentConfigRequest,
    CreateEnvironmentRequest,
)
from packages.contracts.deployments.rollback import CreateRollbackPlanRequest, RollbackPlanResult
from packages.contracts.deployments.secrets import (
    CreateEnvironmentConfigFileRequest,
    CreateEnvironmentSecretRequest,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.auth import Principal, ResourceScope
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
)
from packages.contracts.maintenance.backups import (
    ApproveBackupRequest,
    ApproveRestoreRequest,
    BackupArtifactEntry,
    BackupPermitRequest,
    CreateBackupRequest,
    CreateRestoreRequest,
    RemoteBackupResult,
    RemoteRestoreResult,
    RestorePermitRequest,
)
from packages.contracts.maintenance.emergency import (
    EmergencyReport,
    MaintenanceGate,
    RecoveryPlan,
)
from packages.contracts.maintenance.restart import (
    RestartApproval,
    RestartPermitRequest,
    RestartRequest,
    RestartResult,
)
from packages.contracts.nodes.remote_channel import (
    RemoteBindings,
    RemoteBundleInputsRequest,
    RemoteEvidenceReportRequest,
    RemoteHello,
    RemoteObservationRequest,
    RemoteOperationStatus,
    RemoteOperationStatusRequest,
    RemotePermit,
    RemotePermitRequest,
    RemotePoll,
    RemotePollResult,
    RemoteProbeReportRequest,
    RemoteStepResult,
    RemoteTimeSample,
)
from packages.contracts.operations.evidence import EvidenceBatch, EvidenceLine, ServiceSample, log_end
from packages.contracts.operations.probes import ProbeReport, ProbeResult, ProbeSettings
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.releases.compose import ComposeEnvironmentConfig, EnvironmentConfigFileRef
from packages.contracts.releases.registry import CreateRegistryCredentialRequest, RegistryImageSource
from tests.fixtures.hub import isolated_hub, seed_release_in_uow, services
from tests.fixtures.workspace import engineering

API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
DEFINITION_MOD = import_module("modules.builds.definition")
REMOTE_CHANNEL_MOD = import_module("services.remote-agent.channel")
REMOTE_CONTAINERS_MOD = import_module("services.remote-agent.containers")
REMOTE_LEDGER_MOD = import_module("services.remote-agent.ledger")
REMOTE_PROBES_MOD = import_module("services.remote-agent.probes")
REMOTE_RUNTIME_MOD = import_module("services.remote-agent.runtime")

DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=64)
HOST_CAPACITY = ResourceVector(memory_mib=2048, cpu_millicores=4000, disk_bytes=8 * 1024**3, pids=512)
SAMPLE_DOCKERFILE = "FROM scratch\nCOPY app.py /app/app.py\n"

# ==============================================================================
# 样本 Compose 与项目描述符
# ==============================================================================

COMPOSE_G1 = """\
name: env01-suite
services:
  backend:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18101:8080"
    environment:
      API_TOKEN: "${API_TOKEN}"
      LOG_LEVEL: "${LOG_LEVEL:-info}"
    configs:
      - source: app_cfg
        target: /etc/app/settings.yaml
        mode: "0444"
    user: "10001:10001"
  frontend:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18102:80"
    environment:
      UI_TITLE: "${UI_TITLE:-CloudHelm}"
    user: "10001:10001"
configs:
  app_cfg:
    file: ./config/settings.yaml
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    API_TOKEN:
      services: ["backend"]
      kind: env
      target: environment.API_TOKEN
      purpose: "后端接口访问密钥"
"""

DESCRIPTOR_G1 = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "frontend",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

COMPOSE_G2_V1 = """\
name: env02-suite
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${DB_PASS}"
    volumes:
      - pgdata:/var/lib/postgresql/data
  api:
    build:
      context: .
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
    ports:
      - "127.0.0.1:18201:8080"
    environment:
      DATABASE_URL: "${APP_DB_URL}"
      API_MODE: "${API_MODE:-standard}"
      LEGACY_FLAG: "${LEGACY_FLAG}"
      API_KEY: "${API_KEY}"
      OLD_SECRET: "${OLD_SECRET}"
    configs:
      - source: api_cfg
        target: /etc/api/config.yaml
        mode: "0444"
    user: "10001:10001"
  jobs:
    build:
      context: .
      dockerfile: Dockerfile
    environment:
      JOBS_CONCURRENCY: "${JOBS_CONCURRENCY:-4}"
      JOBS_KEY: "${JOBS_KEY}"
    user: "10001:10001"
volumes:
  pgdata: {}
configs:
  api_cfg:
    file: ./config/api.yaml
x-cloudhelm:
  contract: cloudhelm.compose-r3
  parameters:
    LEGACY_FLAG:
      services: ["api"]
      kind: string
      purpose: "V1 遗留运行开关"
  secret_refs:
    DB_PASS:
      services: ["postgres"]
      kind: env
      target: environment.POSTGRES_PASSWORD
      purpose: "数据库管理员密码"
    APP_DB_URL:
      services: ["api"]
      kind: env
      target: environment.DATABASE_URL
      purpose: "API 数据库连接串"
    API_KEY:
      services: ["api"]
      kind: env
      target: environment.API_KEY
      purpose: "API 外部凭据"
    OLD_SECRET:
      services: ["api"]
      kind: env
      target: environment.OLD_SECRET
      purpose: "V1 专用旧密钥"
    JOBS_KEY:
      services: ["jobs"]
      kind: env
      target: environment.JOBS_KEY
      purpose: "Jobs 队列凭据"
"""

COMPOSE_G2_V2 = """\
name: env02-suite
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${DB_PASS}"
    volumes:
      - pgdata:/var/lib/postgresql/data
  api:
    build:
      context: .
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
    ports:
      - "127.0.0.1:18201:8080"
    environment:
      DATABASE_URL: "${APP_DB_URL}"
      API_MODE: "${API_MODE:-standard}"
      API_KEY: "${API_KEY}"
    configs:
      - source: api_cfg
        target: /etc/api/config.yaml
        mode: "0444"
    user: "10001:10001"
  jobs:
    build:
      context: .
      dockerfile: Dockerfile
    environment:
      JOBS_CONCURRENCY: "${JOBS_CONCURRENCY:-4}"
      JOBS_KEY: "${JOBS_KEY}"
    user: "10001:10001"
volumes:
  pgdata: {}
configs:
  api_cfg:
    file: ./config/api.yaml
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    DB_PASS:
      services: ["postgres"]
      kind: env
      target: environment.POSTGRES_PASSWORD
      purpose: "数据库管理员密码"
    APP_DB_URL:
      services: ["api"]
      kind: env
      target: environment.DATABASE_URL
      purpose: "API 数据库连接串"
    API_KEY:
      services: ["api"]
      kind: env
      target: environment.API_KEY
      purpose: "API 外部凭据"
    JOBS_KEY:
      services: ["jobs"]
      kind: env
      target: environment.JOBS_KEY
      purpose: "Jobs 队列凭据"
"""

DESCRIPTOR_G2_MIGRATED = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
    "migrations": {
        "service": "api",
        "database_service": "postgres",
        "command": ["alembic", "upgrade", "head"],
        "version_command": ["alembic", "current"],
    },
}

COMPOSE_G3_STATIC = """\
name: static-custom-site
services:
  static_web:
    image: registry.example.invalid/acme/static-web:latest
    ports:
      - "127.0.0.1:18301:8080"
    environment:
      SITE_BANNER: "${SITE_BANNER:-Welcome}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_G3_STATIC = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "static_web",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

COMPOSE_G3_BUNDLE = """\
name: bundle-scope-suite
services:
  api:
    image: registry.example.invalid/acme/api:latest
    ports:
      - "127.0.0.1:18311:8080"
    environment:
      API_MODE: "${API_MODE:-normal}"
      API_TOKEN: "${API_TOKEN}"
    configs:
      - source: api_cfg
        target: /etc/api/app.yaml
        mode: "0444"
    user: "10001:10001"
  jobs:
    image: registry.example.invalid/acme/jobs:latest
    environment:
      JOBS_TOKEN: "${JOBS_TOKEN}"
    configs:
      - source: jobs_cfg
        target: /etc/jobs/worker.yaml
        mode: "0444"
    user: "10001:10001"
configs:
  api_cfg:
    file: ./config/api.yaml
  jobs_cfg:
    file: ./config/jobs.yaml
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    API_TOKEN:
      services: ["api"]
      kind: env
      target: environment.API_TOKEN
      purpose: "API 专属密钥"
    JOBS_TOKEN:
      services: ["jobs"]
      kind: env
      target: environment.JOBS_TOKEN
      purpose: "Jobs 专属密钥"
"""

DESCRIPTOR_G3_BUNDLE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

COMPOSE_G3_DB_ROTATE = """\
name: db-rotate-suite
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${DB_PASS}"
    volumes:
      - pgdata:/var/lib/postgresql/data
  backend:
    build:
      context: .
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
    ports:
      - "127.0.0.1:18321:8080"
    environment:
      DATABASE_URL: "${APP_DB_URL}"
    user: "10001:10001"
  frontend:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18322:80"
    environment:
      UI_THEME: "${UI_THEME:-light}"
    user: "10001:10001"
volumes:
  pgdata: {}
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    DB_PASS:
      services: ["postgres"]
      kind: env
      target: environment.POSTGRES_PASSWORD
      purpose: "数据库主密码"
    APP_DB_URL:
      services: ["backend"]
      kind: env
      target: environment.DATABASE_URL
      purpose: "后端数据库连接串"
"""

DESCRIPTOR_G3_DB_ROTATE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "frontend",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
    "migrations": {
        "service": "backend",
        "database_service": "postgres",
        "command": ["alembic", "upgrade", "head"],
        "version_command": ["alembic", "current"],
    },
}

COMPOSE_G4_MAINT = """\
name: env04-maint
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: "appuser"
      POSTGRES_DB: "appdb"
      POSTGRES_PASSWORD: "${DB_PASS}"
    volumes:
      - pgdata:/var/lib/postgresql/data
  migrate_init:
    build:
      context: .
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
    restart: "no"
    user: "10001:10001"
  api:
    build:
      context: .
      dockerfile: Dockerfile
    depends_on:
      postgres:
        condition: service_started
      migrate_init:
        condition: service_completed_successfully
    ports:
      - "127.0.0.1:18401:8080"
    volumes:
      - uploads:/data/uploads
    environment:
      API_NAME: "${API_NAME:-maint}"
    user: "10001:10001"
volumes:
  pgdata: {}
  uploads: {}
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    DB_PASS:
      services: ["postgres"]
      kind: env
      target: environment.POSTGRES_PASSWORD
      purpose: "维护场景数据库密码"
"""

DESCRIPTOR_G4_MAINT = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
    "backup": {
        "service": "postgres",
        "dump_command": ["pg_dump", "-U", "appuser", "-d", "appdb"],
        "restore_command": ["psql", "-v", "ON_ERROR_STOP=1", "-U", "appuser", "-d", "appdb"],
        "volumes": ["uploads"],
    },
}

COMPOSE_G5_G6_AUTO = """\
name: preauth-delivery-app
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18601:8080"
    environment:
      APP_GREETING: "${APP_GREETING:-hello-cloudhelm}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_G5_G6_AUTO = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "services": {
        "api": {
            "build": {"context": ".", "dockerfile": "Dockerfile"},
            "ports": [8080],
            "healthcheck": {"kind": "http", "path": "/health", "port": 8080},
        }
    },
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

MIGRATION_0001 = 'revision = "0001"\ndown_revision = None\n'
MIGRATION_0002 = 'revision = "0002"\ndown_revision = "0001"\n'
MIGRATION_0003_FORK = 'revision = "0003_fork"\ndown_revision = "0001"\n'


# ==============================================================================
# 通用隔离夹具与辅助函数
# ==============================================================================


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _create_delivery_secret_key_file(directory: Path) -> Path:
    path = directory / "delivery-secret.key"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(secrets.token_hex(32).encode("ascii"))
    return path


def _make_definition(
    compose_source: str,
    descriptor: dict,
    *,
    migrations: dict[str, str] | None = None,
    platform: str = "linux/amd64",
):
    files: dict[str, bytes] = {
        "compose.yaml": compose_source.encode("utf-8"),
        "cloudhelm.project.json": json.dumps(descriptor).encode("utf-8"),
        "Dockerfile": SAMPLE_DOCKERFILE.encode("utf-8"),
        "app.py": b"print('ok')\n",
    }
    if migrations:
        for rel_path, body in migrations.items():
            files[rel_path] = body.encode("utf-8")
    return DEFINITION_MOD.definition_for_source_revision(files, platform=platform)


def _seed_release(
    hub,
    project_id: str,
    definition,
    *,
    tag: str,
    seed_salt: str | None = None,
    role_salts: dict[str, str] | None = None,
    repository_id: str | None = None,
    source_revision_id: str | None = None,
    source_commit: str | None = None,
    delivery_id: str | None = None,
    registry_host: str | None = None,
    registry_repos: dict[str, str] | None = None,
):
    salt = seed_salt or tag
    artifacts_spec = []
    registry_refs: dict[str, tuple[str, ...]] = {}
    for role in sorted(definition.output_roles):
        rs = (role_salts or {}).get(role, f"{salt}:{role}")
        arch = _sha256_text(f"arch:{project_id}:{rs}")
        man = _sha256_text(f"man:{project_id}:{rs}")
        cfg = _sha256_text(f"cfg:{project_id}:{rs}")
        artifacts_spec.append((role, arch, man, cfg))
        if registry_host:
            repo = (registry_repos or {}).get(role, f"acme/{role}")
            registry_refs[role] = (f"{registry_host}/{repo}@{man}",)
    commit = source_commit or hashlib.sha1(f"commit:{project_id}:{salt}".encode("utf-8")).hexdigest()
    with UnitOfWork(hub.api.normal) as uow:
        return seed_release_in_uow(
            uow,
            project_id=project_id,
            actor=hub.actor,
            definition=definition,
            artifacts_spec=tuple(artifacts_spec),
            release_tag=tag,
            repository_id=repository_id,
            source_revision_id=source_revision_id,
            source_commit=commit,
            delivery_id=delivery_id,
            registry_references=registry_refs or None,
        )


def _create_project(hub, project_id: str, name: str, *, automation: ProjectAutomationSettings | None = None):
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name, automation=automation),
        idempotency_key=f"create-proj-{project_id}",
    )
    assert res.status_code == 201, res.body
    return res.body.project


def _build_api_client(hub, *, delivery_app: DeliveryApplication):
    app = import_module("services.hub-api.app").create_app()
    auth = import_module("services.hub-api.auth")
    app.state.runtime = SimpleNamespace(
        pools=hub.api,
        client=hub.client,
        projects=ProjectApplication(hub.api.normal),
        tasks=hub.tasks,
        delivery=delivery_app,
        agents=SimpleNamespace(
            engine=hub.api.normal,
            control_engine=hub.api.control,
            client=hub.client,
            engineering_registration=None,
        ),
        preview_environments=SimpleNamespace(
            installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
        ),
        sync_epoch="delivery-lifecycle-sync-epoch",
    )
    actor_box = {"actor": hub.actor}
    app.dependency_overrides[auth.control_actor] = lambda: actor_box["actor"]
    app.dependency_overrides[auth.normal_actor] = lambda: actor_box["actor"]
    client = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
    return client, actor_box


def _create_target_and_env(
    hub,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    project_id: str,
    env_name: str,
    *,
    emergency_enabled: bool = False,
    host_id: str | None = None,
    target_id: str | None = None,
    installation_id: str | None = None,
    executor_instance: str | None = None,
) -> tuple[str, TargetRegistration, str]:
    suffix = f"{project_id}-{env_name}"
    target = TargetRegistration(
        physical_host_id=host_id or f"host-{suffix}",
        target_id=target_id or f"target-{suffix}",
        installation_id=installation_id or f"inst-{suffix}-{secrets.token_hex(6)}",
        executor_instance=executor_instance or f"exec-{suffix}",
        generation=1,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=HOST_CAPACITY,
        emergency_enabled=emergency_enabled,
    )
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
    created = delivery_app.command(
        hub.actor,
        project_id,
        CreateEnvironmentRequest(
            environment_id=env_name,
            target_id=target.target_id,
            installation_id=target.installation_id,
        ),
        idempotency_key=f"env-{suffix}",
    )
    assert created.status_code == 201, created.body
    binding_id = created.body.object_id
    _send_observation(remote, token, target, binding_id, EnvironmentState(environment_revision=0))
    return binding_id, target, token


def _send_observation(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
    state: EnvironmentState,
    *,
    reconciled: bool = True,
    observed_at: datetime | None = None,
) -> TargetObservation:
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:20],
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=reconciled,
        state=state,
        observed_at=observed_at or datetime.now(UTC),
    )
    remote.observe(SecretStr(token), RemoteObservationRequest(observation=obs))
    return obs


def _make_time_mapping(remote: RemoteApplication, token: str, target: TargetRegistration) -> TimeMapping:
    hello = RemoteHello(
        executor_instance=target.executor_instance,
        generation=target.generation,
        mapping_epoch="map-1",
        clock_continuity_id="clk-1",
        sample_nonce=secrets.token_hex(16),
    )
    sample = remote.sample(SecretStr(token), hello)
    return TimeMapping(
        mapping_id="mapping-" + secrets.token_hex(6),
        executor_instance=target.executor_instance,
        hub_incarnation=sample.hub_incarnation,
        time_epoch=sample.time_epoch,
        mapping_epoch=hello.mapping_epoch,
        clock_continuity_id=hello.clock_continuity_id,
        channel_binding_id=sample.channel_binding_id,
        sample_nonce=hello.sample_nonce,
        sent_mono_us=1000,
        received_mono_us=1100,
        hub_sample_us=sample.hub_sample_us,
        hub_sample_error_us=ONLINE_SAMPLE_ERROR_US,
        local_read_error_us=ONLINE_READ_ERROR_US,
        relative_rate_ppm=ONLINE_RATE_MARGIN_PPM,
    )


def _issue_step_permit(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
    step_id: str,
    state: EnvironmentState,
    predecessors: list[RemoteStepResult],
) -> RemotePermit:
    _send_observation(remote, token, target, deployment.plan.binding.binding_id, state)
    mapping = _make_time_mapping(remote, token, target)
    pred_payloads = [item.model_dump(mode="json") for item in predecessors]
    req = RemotePermitRequest(
        operation_id=deployment.operation_id,
        plan_digest=deployment.plan_digest,
        step_id=step_id,
        mapping=mapping,
        actual_state_digest=delivery_digest(state),
        predecessor_results_digest=delivery_digest(pred_payloads),
    )
    return remote.permit(SecretStr(token), req)


def _build_post_deploy_state(
    deployment,
    *,
    environment_revision: int,
    database_revision: str | None = None,
) -> EnvironmentState:
    plan = deployment.plan
    upd = plan.step_inputs["service_update"]
    downtime = set(upd.get("downtime_services") or ())
    init_roles = set(upd.get("init_services") or ())
    svc_digests = upd.get("service_config_digests") or {}
    expected_images = upd["expected_loaded_image_ids"]
    expected_cfgs = upd["expected_config_digests"]
    services_map: dict[str, ObservedService] = {}
    for role, spec in plan.normalized_spec.services.items():
        if role not in downtime and role in plan.expected_state.services:
            services_map[role] = plan.expected_state.services[role]
            continue
        manifest_digest = spec.image.partition("@")[2]
        services_map[role] = ObservedService(
            manifest_digest=manifest_digest,
            config_digest=expected_cfgs[role],
            loaded_image_id=expected_images[role],
            docker_identity_kind=plan.docker_identity_kind,
            state="completed" if role in init_roles else "running",
            operation_id=deployment.operation_id,
            release_id=plan.release_id,
            config_revision_id=plan.configuration.configuration.config_revision_id,
            service_config_digest=svc_digests.get(role),
        )
    effective_db_rev = database_revision
    if effective_db_rev is None:
        effective_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    return EnvironmentState(
        environment_revision=environment_revision,
        release_id=plan.release_id,
        config_revision_id=plan.configuration.configuration.config_revision_id,
        services=services_map,
        database_revision=effective_db_rev,
    )


def _complete_deployment(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
) -> tuple[EnvironmentState, list[RemoteStepResult]]:
    """走真实步级 permit + report 完成全部部署步骤，并在完成后上报最新观测。"""
    plan = deployment.plan
    current_state = plan.expected_state
    predecessors: list[RemoteStepResult] = []
    next_rev = plan.expected_state.environment_revision + 1
    health_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")

    for step in plan.steps:
        permit = _issue_step_permit(remote, token, target, deployment, step.step_id, current_state, predecessors)
        next_state = current_state
        extra: dict = {}

        if step.kind == "database_prepare":
            prep = plan.step_inputs["database_prepare"]
            db_role = prep["database_service"]
            if prep["mode"] == "init":
                upd = plan.step_inputs["service_update"]
                manifest_digest = plan.normalized_spec.services[db_role].image.partition("@")[2]
                new_services = dict(current_state.services)
                new_services[db_role] = ObservedService(
                    manifest_digest=manifest_digest,
                    config_digest=upd["expected_config_digests"][db_role],
                    loaded_image_id=prep["expected_loaded_image_id"],
                    docker_identity_kind=plan.docker_identity_kind,
                    state="running",
                    operation_id=deployment.operation_id,
                    release_id=plan.release_id,
                    config_revision_id=plan.configuration.configuration.config_revision_id,
                    service_config_digest=prep.get("service_config_digest"),
                )
                next_state = current_state.model_copy(update={"services": new_services})
        elif step.kind == "database_migrate":
            target_db = plan.step_inputs["database_migrate"]["target_database_revision"]
            next_state = current_state.model_copy(update={"database_revision": target_db})
            extra = {
                "database_operation_id": deployment.operation_id,
                "database_input_digest": step.input_digest,
                "database_postchecks": ("alembic_current_matches",),
            }
        elif step.kind == "service_update":
            next_state = _build_post_deploy_state(
                deployment,
                environment_revision=next_rev,
                database_revision=health_db_rev,
            )
        elif step.kind == "health_verify":
            next_state = _build_post_deploy_state(
                deployment,
                environment_revision=next_rev,
                database_revision=health_db_rev,
            )
            finished = datetime.now(UTC)
            started = finished - timedelta(seconds=35)
            extra = {
                "health_started_at": started,
                "health_finished_at": finished,
                "health_samples": 3,
            }

        res = RemoteStepResult(
            operation_id=deployment.operation_id,
            plan_digest=deployment.plan_digest,
            step_id=step.step_id,
            input_digest=step.input_digest,
            grant_id=permit.grant.grant_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            status="succeeded",
            state=next_state,
            evidence_digest=delivery_digest({"op": deployment.operation_id, "step": step.step_id}),
            observed_at=datetime.now(UTC),
            **extra,
        )
        remote.report(SecretStr(token), res)
        predecessors.append(res)
        current_state = next_state

    _send_observation(remote, token, target, plan.binding.binding_id, current_state)
    return current_state, predecessors


def _plan_and_approve(
    hub,
    delivery_app: DeliveryApplication,
    project_id: str,
    binding_id: str,
    release_id: str,
    config_revision_id: str,
    state: EnvironmentState,
    *,
    key_prefix: str,
    registry_sources: tuple[RegistryImageSource, ...] = (),
    allow_database_restart: bool = False,
    rollback_skip_migrations: bool = False,
):
    plan_res = delivery_app.command(
        hub.actor,
        project_id,
        CreateDeploymentPlanRequest(
            release_id=release_id,
            config_revision_id=config_revision_id,
            expected_environment_revision=state.environment_revision,
            expected_state_digest=delivery_digest(state),
            start_before=datetime.now(UTC) + timedelta(hours=2),
            registry_sources=registry_sources,
            allow_database_restart=allow_database_restart,
            rollback_skip_migrations=rollback_skip_migrations,
        ),
        idempotency_key=f"{key_prefix}-plan",
        target_id=binding_id,
    )
    assert plan_res.status_code == 201, plan_res.body
    plan_id, plan_digest = plan_res.body.object_id, plan_res.body.digest
    checks = (DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="ok"),)
    with patch("modules.delivery.deployment_application.inspect_delivery", return_value=checks):
        app_res = delivery_app.command(
            hub.actor,
            project_id,
            ApproveDeploymentPlanRequest(plan_digest=plan_digest),
            idempotency_key=f"{key_prefix}-approve",
            target_id=plan_id,
        )
    assert app_res.status_code == 200, app_res.body
    return plan_id, plan_digest, app_res.body.operation_id


@contextmanager
def _maint_uow(fixture):
    """测试专用维护连接，仅用于模拟时间流逝（回拨历史观测或探针样本时间戳）。"""
    engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        with UnitOfWork(engine) as uow:
            yield uow
    finally:
        engine.dispose()


def _noop_enqueuer(uow, **kwargs):
    return None


class _RemoteHttpChannelAdapter:
    """将 Remote Agent 所需的 Channel 方法转接到真实 remote_http FastAPI TestClient。"""

    def __init__(self, http_client: TestClient, token: str):
        self._client = http_client
        self._token = token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    def _post(self, path: str, payload: dict):
        resp = self._client.post(f"/remote/v1/{path}", json=payload, headers=self._headers())
        if resp.status_code != 200:
            code = resp.json().get("code", "remote_response_invalid")
            raise REMOTE_CHANNEL_MOD.RemoteChannelError(code)
        return resp.json()

    def clone(self) -> "_RemoteHttpChannelAdapter":
        return _RemoteHttpChannelAdapter(self._client, self._token)

    def poll(self, executor_instance: str, generation: int) -> RemotePollResult:
        data = self._post("poll", RemotePoll(executor_instance=executor_instance, generation=generation).model_dump(mode="json"))
        return RemotePollResult.model_validate(data)

    def bindings(self, executor_instance: str, generation: int) -> RemoteBindings:
        data = self._post("bindings", RemotePoll(executor_instance=executor_instance, generation=generation).model_dump(mode="json"))
        return RemoteBindings.model_validate(data)

    def sample(self, hello: RemoteHello) -> RemoteTimeSample:
        data = self._post("sample", hello.model_dump(mode="json"))
        return RemoteTimeSample.model_validate(data)

    def observe(self, observation: TargetObservation, *, probes=(), evidence=()):
        req = RemoteObservationRequest(observation=observation, probes=tuple(probes), evidence=tuple(evidence))
        return self._post("observations", req.model_dump(mode="json"))

    def operation_status(self, operation_id: str, request: RemoteOperationStatusRequest) -> RemoteOperationStatus:
        data = self._post(f"operations/{operation_id}/status", request.model_dump(mode="json"))
        return RemoteOperationStatus.model_validate(data)

    def stop(self, receipt: RemoteStopReceipt):
        return self._post("stops", receipt.model_dump(mode="json"))

    def report_probes(self, request: RemoteProbeReportRequest):
        return self._post("probes/reports", request.model_dump(mode="json"))

    def report_evidence(self, request: RemoteEvidenceReportRequest):
        return self._post("evidence", request.model_dump(mode="json"))


class _DummyBackend:
    """配合真实 Agent / AsyncProbeWorker / Ledger 使用的最小可控后端。"""

    def __init__(self, state_provider):
        self._state_provider = state_provider
        self.docker = SimpleNamespace()
        self.loopback = None
        self.observed_deployment = None
        self.current = None
        self.last_state = None
        self.evidence = SimpleNamespace(containers={}, secrets={})
        self._hub_time = None

    def sync_hub_time(self, hub_time):
        self._hub_time = hub_time

    def utc_now(self):
        return datetime.now(UTC)

    def observe_binding(self, binding):
        return self._state_provider(binding)

    def observe(self, deployment):
        return self._state_provider(deployment.plan.binding)


# ==============================================================================
# 组 1（线上版本与密钥三态）：统一线上版本、升级中断、密钥三态与执行器接管
# ==============================================================================


def run_group1_runtime_versions_and_secrets(hub, fixture) -> dict:
    project_id = "p5-env01"
    checks: list[str] = []
    _create_project(hub, project_id, "阶段5组1环境统一状态")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    api, _ = _build_api_client(hub, delivery_app=delivery_app)

    with closing(api):
        binding_id, target, token = _create_target_and_env(hub, delivery_app, remote, project_id, "prod")
        defn_a = _make_definition(COMPOSE_G1, DESCRIPTOR_G1)
        rel_a = _seed_release(hub, project_id, defn_a, tag="g1-rel-a")
        rel_b = _seed_release(hub, project_id, defn_a, tag="g1-rel-b")

        # 1. 创建初始密钥 v1 与配置文件 v1，采用并完成 A 版上线确认
        sec_v1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/secrets",
            json=CreateEnvironmentSecretRequest(
                name="API_TOKEN", kind="env", value=SecretStr("token-a-secret-1"),
            ).model_dump(mode="json"),
        )
        assert sec_v1.status_code == 201, sec_v1.text
        sec_v1_ref = sec_v1.json()["secret_ref"]

        cfg_file_v1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/config-files",
            json=CreateEnvironmentConfigFileRequest(
                slot_name="app_cfg", content_utf8="mode: prod-v1\n",
            ).model_dump(mode="json"),
        )
        assert cfg_file_v1.status_code == 201, cfg_file_v1.text
        cfg_file_v1_id = cfg_file_v1.json()["file_version_id"]
        cfg_file_v1_sha = cfg_file_v1.json()["content_sha256"]

        cfg_a_res = delivery_app.command(
            hub.actor,
            project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_a.release_id,
                expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g1-a",
                    parameters={"LOG_LEVEL": "info", "UI_TITLE": "CloudHelm-A"},
                    secret_refs={"API_TOKEN": sec_v1_ref},
                    config_files={
                        "app_cfg": EnvironmentConfigFileRef(
                            file_version_id=cfg_file_v1_id,
                            content_sha256=cfg_file_v1_sha,
                        )
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g1-cfg-a",
            target_id=binding_id,
        )
        assert cfg_a_res.status_code == 201, cfg_a_res.body

        state_0 = EnvironmentState(environment_revision=0)
        _plan_a_id, _, op_a = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_a.release_id, "cfg-g1-a", state_0, key_prefix="g1-a",
        )
        polled_a = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert polled_a.kind == "deployment" and polled_a.deployment.operation_id == op_a
        state_a, _ = _complete_deployment(remote, token, target, polled_a.deployment)

        env_after_a = api.get(f"/api/projects/{project_id}/environments/{binding_id}").json()
        assert env_after_a["runtime"]["confirmed_release_id"] == rel_a.release_id
        assert env_after_a["runtime"]["effective_release_id"] == rel_a.release_id
        assert env_after_a["runtime"]["version_status"] == "confirmed"
        checks.append("confirmed_release_a")

        # 2. 仅上传新密钥 v2 与新配置文件 v2（不采用、不部署），核对三态 live_services
        sec_v2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/secrets",
            json=CreateEnvironmentSecretRequest(
                name="API_TOKEN", kind="env", value=SecretStr("token-new-unadopted"),
            ).model_dump(mode="json"),
        )
        assert sec_v2.status_code == 201, sec_v2.text
        sec_v2_ref = sec_v2.json()["secret_ref"]

        cfg_file_v2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/config-files",
            json=CreateEnvironmentConfigFileRequest(
                slot_name="app_cfg", content_utf8="mode: prod-v2-unadopted\n",
            ).model_dump(mode="json"),
        )
        assert cfg_file_v2.status_code == 201, cfg_file_v2.text
        cfg_file_v2_id = cfg_file_v2.json()["file_version_id"]

        secrets_list = {
            item["secret_ref"]: item
            for item in api.get(f"/api/projects/{project_id}/environments/{binding_id}/secrets").json()["items"]
        }
        assert tuple(secrets_list[sec_v1_ref]["live_services"]) == ("backend",)
        assert tuple(secrets_list[sec_v1_ref]["adopted_services"]) == ("backend",)
        assert tuple(secrets_list[sec_v2_ref]["live_services"]) == ()
        assert tuple(secrets_list[sec_v2_ref]["adopted_services"]) == ()

        files_list = {
            item["file_version_id"]: item
            for item in api.get(f"/api/projects/{project_id}/environments/{binding_id}/config-files").json()["items"]
        }
        assert tuple(files_list[cfg_file_v1_id]["live_services"]) == ("backend",)
        assert tuple(files_list[cfg_file_v1_id]["adopted_services"]) == ("backend",)
        assert tuple(files_list[cfg_file_v2_id]["live_services"]) == ()
        assert tuple(files_list[cfg_file_v2_id]["adopted_services"]) == ()
        checks.append("secret_and_config_file_three_states")

        # 3. 发起 A -> B 升级，首个许可签发后（容器未动）核对 confirmed=A / target=B，停止并 closeout 解锁
        plan_b_id, plan_b_digest, op_b = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_b.release_id, "cfg-g1-a", state_a, key_prefix="g1-b1",
        )
        polled_b = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert polled_b.kind == "deployment" and polled_b.deployment.operation_id == op_b
        dep_b = polled_b.deployment

        permit_b1 = _issue_step_permit(remote, token, target, dep_b, "artifact_prepare", state_a, [])
        env_mid_b = api.get(f"/api/projects/{project_id}/environments/{binding_id}").json()
        assert env_mid_b["runtime"]["confirmed_release_id"] == rel_a.release_id
        assert env_mid_b["runtime"]["target_release_id"] == rel_b.release_id
        assert env_mid_b["runtime"]["active_operation_id"] == op_b

        # 取消 -> 节点确认停止（未启动任何步骤，关闭未用许可） -> closeout 解锁
        cancel_resp = api.post(
            f"/api/projects/{project_id}/deployment-operations/{op_b}/cancel",
            json=CancelDeploymentRequest(
                plan_digest=plan_b_digest,
                expected_control_revision=state_a.environment_revision + 1,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-cancel-b1"},
        )
        assert cancel_resp.status_code == 202, cancel_resp.text

        stop_poll = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert stop_poll.kind == "deployment" and stop_poll.code == "stop_requested"

        stop_receipt = RemoteStopReceipt(
            operation_id=op_b,
            plan_digest=plan_b_digest,
            control_revision=state_a.environment_revision + 2,
            executor_instance=target.executor_instance,
            generation=target.generation,
            closed_grant_ids=(permit_b1.grant.grant_id,),
            result_digests={},
            state=state_a,
            observed_at=datetime.now(UTC),
        )
        remote.stop(SecretStr(token), stop_receipt)

        fence = {
            "operation_id": op_b,
            "plan_digest": plan_b_digest,
            "binding_id": binding_id,
            "target_id": target.target_id,
            "installation_id": target.installation_id,
            "executor_instance": target.executor_instance,
            "generation": target.generation,
        }
        closeout_receipt = RemoteCloseoutReceipt(
            scope="upgrade_before_runtime",
            environment_revision=state_a.environment_revision + 1,
            fence_digest=delivery_digest(fence),
            ledger_facts_digest=delivery_digest({"op": op_b, "facts": "stopped"}),
            physical_evidence_digest=delivery_digest({"op": op_b, "phys": "retained_a"}),
            retained_state_digest=delivery_digest(state_a),
            stopped_before_migration=True,
            closed_grant_ids=(permit_b1.grant.grant_id,),
            started_step_ids=(),
            retained_resources=ResourceVector(disk_bytes=DEFAULT_QUOTA.disk_bytes),
            processes_stopped=False,
            runtime_objects_absent=False,
            observed_at=datetime.now(UTC),
            **fence,
        )
        remote.closeout(SecretStr(token), closeout_receipt)
        close_resp = api.post(
            f"/api/projects/{project_id}/deployment-plans/{plan_b_id}/closeout",
            json=CloseDeploymentRequest(
                plan_digest=plan_b_digest,
                receipt_digest=delivery_digest(closeout_receipt),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-closeout-b1"},
        )
        assert close_resp.status_code == 200, close_resp.text

        # 解锁后环境修订号推进到 2，节点上报保留 A 的状态
        state_a_rev2 = state_a.model_copy(update={"environment_revision": state_a.environment_revision + 1})
        _send_observation(remote, token, target, binding_id, state_a_rev2)

        env_unlocked = api.get(f"/api/projects/{project_id}/environments/{binding_id}").json()
        assert env_unlocked["runtime"]["confirmed_release_id"] == rel_a.release_id
        assert env_unlocked["runtime"]["effective_release_id"] == rel_a.release_id
        assert env_unlocked["runtime"]["version_status"] == "confirmed"
        assert env_unlocked["runtime"]["target_release_id"] is None
        assert env_unlocked["runtime"]["active_operation_id"] is None

        with hub.api.control.connect() as db:
            drift = latest_drift(db, binding_id)
            assert drift is not None and drift.kind == "matched", drift

        # 验证维护入口（重启/备份）统一显示 A（先建重启计划核对后不冲突，或先建后使不冲突）
        restart_preview = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_a_rev2.environment_revision,
                services=("backend",),
                reason="验证解锁后维护入口统一指向A",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-restart-check-a"},
        )
        assert restart_preview.status_code == 201, restart_preview.text
        restart_data = restart_preview.json()
        assert restart_data["plan"]["release_id"] == rel_a.release_id
        assert restart_data["plan"]["service_sources"]["backend"]["release_id"] == rel_a.release_id
        # 结束该待审批重启（把 expires_at 设为已过期或执行完，避免阻塞后续 A->B2 测试）
        with UnitOfWork(hub.api.normal) as uow:
            from modules.maintenance.tables import environment_restarts
            uow.connection.execute(
                update(environment_restarts)
                .where(environment_restarts.c.operation_id == restart_data["operation_id"])
                .values(status="not_started")
            )
        checks.append("upgrade_interrupt_closeout_retains_a")

        # 4. 构造部分更新中断现场（backend 来源 B，frontend 来源 A），核对 version_status == "mixed"
        _plan_b2_id, plan_b2_digest, op_b2 = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_b.release_id, "cfg-g1-a", state_a_rev2, key_prefix="g1-b2",
        )
        polled_b2 = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        dep_b2 = polled_b2.deployment
        preds_b2: list[RemoteStepResult] = []
        for pre_step in ("artifact_prepare", "runtime_input_check"):
            pm = _issue_step_permit(remote, token, target, dep_b2, pre_step, state_a_rev2, preds_b2)
            st_obj = next(s for s in dep_b2.plan.steps if s.step_id == pre_step)
            res = RemoteStepResult(
                operation_id=op_b2,
                plan_digest=plan_b2_digest,
                step_id=pre_step,
                input_digest=st_obj.input_digest,
                grant_id=pm.grant.grant_id,
                executor_instance=target.executor_instance,
                generation=target.generation,
                status="succeeded",
                state=state_a_rev2,
                evidence_digest=delivery_digest({"op": op_b2, "step": pre_step}),
                observed_at=datetime.now(UTC),
            )
            remote.report(SecretStr(token), res)
            preds_b2.append(res)

        pm_upd = _issue_step_permit(remote, token, target, dep_b2, "service_update", state_a_rev2, preds_b2)
        upd_step = next(s for s in dep_b2.plan.steps if s.step_id == "service_update")
        b_full_state = _build_post_deploy_state(dep_b2, environment_revision=state_a_rev2.environment_revision + 1)
        mixed_state = EnvironmentState(
            environment_revision=state_a_rev2.environment_revision + 1,
            release_id=None,
            config_revision_id=None,
            services={
                "backend": b_full_state.services["backend"],
                "frontend": state_a_rev2.services["frontend"],
            },
        )
        upd_failed = RemoteStepResult(
            operation_id=op_b2,
            plan_digest=plan_b2_digest,
            step_id="service_update",
            input_digest=upd_step.input_digest,
            grant_id=pm_upd.grant.grant_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            status="failed_known",
            reason_code="remote_service_update_failed",
            state=mixed_state,
            evidence_digest=delivery_digest({"op": op_b2, "step": "service_update", "partial": True}),
            observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token), upd_failed)
        _send_observation(remote, token, target, binding_id, mixed_state)

        env_mixed = api.get(f"/api/projects/{project_id}/environments/{binding_id}").json()
        rt_mixed = env_mixed["runtime"]
        assert rt_mixed["version_status"] == "mixed", rt_mixed
        assert rt_mixed["effective_release_id"] is None
        assert rt_mixed["services"]["backend"]["origin_release_id"] == rel_b.release_id
        assert rt_mixed["services"]["frontend"]["origin_release_id"] == rel_a.release_id
        checks.append("partial_update_mixed_origins")

        # 5. 在同项目独立环境验证：观测过期 + 切换新执行器 generation=2 未完成采集
        binding_id2, target2, token2 = _create_target_and_env(hub, delivery_app, remote, project_id, "staging")
        sec_s = api.post(
            f"/api/projects/{project_id}/environments/{binding_id2}/secrets",
            json=CreateEnvironmentSecretRequest(
                name="API_TOKEN", kind="env", value=SecretStr("staging-secret-1"),
            ).model_dump(mode="json"),
        ).json()
        cfg_f_s = api.post(
            f"/api/projects/{project_id}/environments/{binding_id2}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="app_cfg", content_utf8="mode: staging\n").model_dump(mode="json"),
        ).json()
        delivery_app.command(
            hub.actor,
            project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_a.release_id,
                expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g1-staging",
                    parameters={"LOG_LEVEL": "info", "UI_TITLE": "Staging"},
                    secret_refs={"API_TOKEN": sec_s["secret_ref"]},
                    config_files={
                        "app_cfg": EnvironmentConfigFileRef(
                            file_version_id=cfg_f_s["file_version_id"],
                            content_sha256=cfg_f_s["content_sha256"],
                        )
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g1-cfg-staging",
            target_id=binding_id2,
        )
        _plan_s_id, _, op_s = _plan_and_approve(
            hub, delivery_app, project_id, binding_id2, rel_a.release_id, "cfg-g1-staging",
            EnvironmentState(environment_revision=0), key_prefix="g1-staging",
        )
        dep_s = remote.poll(SecretStr(token2), RemotePoll(executor_instance=target2.executor_instance, generation=1)).deployment
        state_s, _ = _complete_deployment(remote, token2, target2, dep_s)

        # 5a. 模拟观测过期（保留原有先后顺序，将所有历史观测整体往前拨 120s）
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(target_observations)
                .where(target_observations.c.binding_id == binding_id2)
                .values(observed_at=target_observations.c.observed_at - timedelta(seconds=120))
            )
        env_stale = api.get(f"/api/projects/{project_id}/environments/{binding_id2}").json()
        assert env_stale["runtime"]["observation_status"] == "stale"
        assert env_stale["runtime"]["can_mutate_from_live_source"] is False
        stale_restart = api.post(
            f"/api/projects/{project_id}/environments/{binding_id2}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_s.environment_revision,
                services=("backend",),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-stale-restart"},
        )
        assert stale_restart.status_code == 409, stale_restart.text
        checks.append("stale_observation_blocks_mutations")

        # 5b. 切换新执行器 generation=2 但尚未完成新观测采集
        with UnitOfWork(hub.api.normal) as uow:
            sel = ExecutorReconcileSelection(
                installation_id=target2.installation_id,
                generation=1,
                host_key_sha256="sha256:" + "1" * 64,
                restart_service_if_stopped=False,
            )
            intent, _ = begin_target_executor_reconciliation(uow.connection, project_id, target2.target_id, sel)
            complete_target_executor_reconciliation(
                uow.connection,
                project_id,
                target2.target_id,
                intent,
                ExecutorStartup(
                    target_id=target2.target_id,
                    installation_id=target2.installation_id,
                    physical_host_id=target2.physical_host_id,
                    executor_instance="exec-g1-staging-gen2",
                    generation=2,
                ),
            )

        env_takeover = api.get(f"/api/projects/{project_id}/environments/{binding_id2}").json()
        rt_takeover = env_takeover["runtime"]
        assert rt_takeover["observation_status"] == "executor_takeover_pending", rt_takeover
        assert rt_takeover["can_mutate_from_live_source"] is False
        assert rt_takeover["previous_executor_observation"] is not None
        assert rt_takeover["previous_executor_observation"]["executor_instance"] == target2.executor_instance
        assert rt_takeover["previous_executor_observation"]["generation"] == 1
        assert rt_takeover["previous_executor_observation"]["release_id"] == rel_a.release_id

        # 依赖线上来源的维护操作与故障修复均被明确阻止
        tk_restart = api.post(
            f"/api/projects/{project_id}/environments/{binding_id2}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_s.environment_revision,
                services=("backend",),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-takeover-restart"},
        )
        assert tk_restart.status_code == 409, tk_restart.text
        tk_backup = api.post(
            f"/api/projects/{project_id}/environments/{binding_id2}/backups",
            json=CreateBackupRequest(include_database=False, include_volumes=True).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-takeover-backup"},
        )
        assert tk_backup.status_code == 409, tk_backup.text
        with hub.api.control.connect() as db:
            row = db.execute(select(environment_bindings).where(
                environment_bindings.c.binding_id == binding_id2,
            )).mappings().one()
            from packages.contracts.deployments.records import EnvironmentBinding
            binding_obj = EnvironmentBinding.model_validate(row["value_json"])
            try:
                resolve_live_source(db, row, binding_obj)
            except TaskBoundaryError as err:
                assert err.code == "executor_takeover_observation_pending", err.code
            else:
                raise AssertionError("执行器接管未完成采集时 live_source 必须阻止")
        checks.append("executor_takeover_pending_blocks_repair_and_maintenance")

    return {"group": "runtime_versions_and_secrets", "ok": True, "checks": checks}


# ==============================================================================
# 组 2（回滚与迁移风险校验）：统一部署与回滚计划、数据库风险阻止与逐服务停机
# ==============================================================================


def run_group2_rollback_and_migration_guards(hub, fixture) -> dict:
    project_id = "p5-env02"
    checks: list[str] = []
    bugs: list[dict] = []
    _create_project(hub, project_id, "阶段5组2回滚与逐服务停机")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    api, _ = _build_api_client(hub, delivery_app=delivery_app)

    with closing(api):
        binding_id, target, token = _create_target_and_env(hub, delivery_app, remote, project_id, "prod")

        defn_v1 = _make_definition(
            COMPOSE_G2_V1,
            DESCRIPTOR_G2_MIGRATED,
            migrations={"migrations/versions/0001_init.py": MIGRATION_0001},
        )
        defn_v2 = _make_definition(
            COMPOSE_G2_V2,
            DESCRIPTOR_G2_MIGRATED,
            migrations={
                "migrations/versions/0001_init.py": MIGRATION_0001,
                "migrations/versions/0002_next.py": MIGRATION_0002,
            },
        )
        defn_v3_fork = _make_definition(
            COMPOSE_G2_V2,
            DESCRIPTOR_G2_MIGRATED,
            migrations={
                "migrations/versions/0001_init.py": MIGRATION_0001,
                "migrations/versions/0003_fork.py": MIGRATION_0003_FORK,
            },
        )

        # V1/V2/V3 共享相同的 postgres 镜像（同一 tag 与 role_salt 以免 seed_release 拼出不同层摘要），模拟真实应用升级不换数据库镜像
        rel_v1 = _seed_release(
            hub, project_id, defn_v1, tag="g2-suite", seed_salt="g2-v1",
            role_salts={"postgres": "pg-16-alpine", "api": "api-v1", "jobs": "jobs-v1"},
            registry_host="registry.example.invalid",
        )
        rel_v2 = _seed_release(
            hub, project_id, defn_v2, tag="g2-suite", seed_salt="g2-v2",
            role_salts={"postgres": "pg-16-alpine", "api": "api-v2", "jobs": "jobs-v2"},
        )
        rel_v3_fork = _seed_release(
            hub, project_id, defn_v3_fork, tag="g2-suite", seed_salt="g2-v3-fork",
            role_salts={"postgres": "pg-16-alpine", "api": "api-v3", "jobs": "jobs-v3"},
        )

        # 上传密钥与配置文件
        def _new_secret(name: str, val: str) -> dict:
            r = api.post(
                f"/api/projects/{project_id}/environments/{binding_id}/secrets",
                json=CreateEnvironmentSecretRequest(name=name, kind="env", value=SecretStr(val)).model_dump(mode="json"),
            )
            assert r.status_code == 201, r.text
            return r.json()

        db_pass = _new_secret("DB_PASS", "pg-secret-v1")
        app_db_url = _new_secret("APP_DB_URL", "postgresql://appuser:pg-secret-v1@postgres:5432/appdb")
        api_key = _new_secret("API_KEY", "api-key-v1")
        old_sec_v1 = _new_secret("OLD_SECRET", "old-v1-secret-must-not-revive")
        jobs_key = _new_secret("JOBS_KEY", "jobs-key-v1")
        api_cfg_v1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="api_cfg", content_utf8="api: v1\n").model_dump(mode="json"),
        ).json()

        # 上线 V1 (db=0001)
        cfg_v1 = delivery_app.command(
            hub.actor,
            project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_v1.release_id,
                expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g2-v1",
                    parameters={"API_MODE": "standard", "LEGACY_FLAG": "from-v1-history", "JOBS_CONCURRENCY": "4"},
                    secret_refs={
                        "DB_PASS": db_pass["secret_ref"],
                        "APP_DB_URL": app_db_url["secret_ref"],
                        "API_KEY": api_key["secret_ref"],
                        "OLD_SECRET": old_sec_v1["secret_ref"],
                        "JOBS_KEY": jobs_key["secret_ref"],
                    },
                    config_files={
                        "api_cfg": EnvironmentConfigFileRef(
                            file_version_id=api_cfg_v1["file_version_id"],
                            content_sha256=api_cfg_v1["content_sha256"],
                        )
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g2-cfg-v1",
            target_id=binding_id,
        )
        assert cfg_v1.status_code == 201, cfg_v1.body
        _, _, op_v1 = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_v1.release_id, "cfg-g2-v1",
            EnvironmentState(environment_revision=0), key_prefix="g2-deploy-v1",
        )
        dep_v1 = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment
        state_v1, _ = _complete_deployment(remote, token, target, dep_v1)
        assert state_v1.database_revision == "0001"

        # 升级上线 V2 (db=0002)
        cfg_v2 = delivery_app.command(
            hub.actor,
            project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_v2.release_id,
                expected_config_revision=1,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g2-v2",
                    parameters={"API_MODE": "standard", "JOBS_CONCURRENCY": "4"},
                    secret_refs={
                        "DB_PASS": db_pass["secret_ref"],
                        "APP_DB_URL": app_db_url["secret_ref"],
                        "API_KEY": api_key["secret_ref"],
                        "JOBS_KEY": jobs_key["secret_ref"],
                    },
                    config_files={
                        "api_cfg": EnvironmentConfigFileRef(
                            file_version_id=api_cfg_v1["file_version_id"],
                            content_sha256=api_cfg_v1["content_sha256"],
                        )
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g2-cfg-v2",
            target_id=binding_id,
        )
        assert cfg_v2.status_code == 201, cfg_v2.body
        _, _, op_v2 = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_v2.release_id, "cfg-g2-v2",
            state_v1, key_prefix="g2-deploy-v2",
        )
        dep_v2 = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment
        state_v2, _ = _complete_deployment(remote, token, target, dep_v2)
        assert state_v2.database_revision == "0002"

        # 1. 多服务（api + jobs）仅更新 api 普通参数和配置文件，核对 downtime_services == ("api",)
        api_cfg_v2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="api_cfg", content_utf8="api: v2-tuned\n").model_dump(mode="json"),
        ).json()
        cfg_v2_api_only = delivery_app.command(
            hub.actor,
            project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_v2.release_id,
                expected_config_revision=2,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g2-v2-api-only",
                    parameters={"API_MODE": "fast", "JOBS_CONCURRENCY": "4"},
                    secret_refs={
                        "DB_PASS": db_pass["secret_ref"],
                        "APP_DB_URL": app_db_url["secret_ref"],
                        "API_KEY": api_key["secret_ref"],
                        "JOBS_KEY": jobs_key["secret_ref"],
                    },
                    config_files={
                        "api_cfg": EnvironmentConfigFileRef(
                            file_version_id=api_cfg_v2["file_version_id"],
                            content_sha256=api_cfg_v2["content_sha256"],
                        )
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g2-cfg-v2-api-only",
            target_id=binding_id,
        )
        assert cfg_v2_api_only.status_code == 201, cfg_v2_api_only.body
        api_only_plan_res = delivery_app.command(
            hub.actor,
            project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_v2.release_id,
                config_revision_id="cfg-g2-v2-api-only",
                expected_environment_revision=state_v2.environment_revision,
                expected_state_digest=delivery_digest(state_v2),
                start_before=datetime.now(UTC) + timedelta(hours=2),
            ),
            idempotency_key="g2-plan-api-only",
            target_id=binding_id,
        )
        assert api_only_plan_res.status_code == 201, api_only_plan_res.body
        with hub.api.control.connect() as db:
            api_only_plan = read_object(db, project_id, "plan", api_only_plan_res.body.object_id).value
        downtime = tuple(api_only_plan.step_inputs["service_update"]["downtime_services"])
        assert downtime == ("api",), downtime
        checks.append("per_service_downtime_only_api")

        # 2. 撤销旧密钥 OLD_SECRET v1；不传 risk confirm 先得 migration_risk_confirmation_required
        revoked_old = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/secrets/{old_sec_v1['secret_version_id']}/revoke",
            json={},
        )
        assert revoked_old.status_code == 200 and revoked_old.json()["revoked_at"] is not None, revoked_old.text

        rb_need_ack = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_deployment_id=op_v1,
                acknowledge_migration_risk=False,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-need-ack"},
        )
        assert rb_need_ack.status_code == 200, rb_need_ack.text
        ack_body = RollbackPlanResult.model_validate(rb_need_ack.json())
        assert ack_body.outcome == "migration_risk_confirmation_required"
        assert ack_body.current_database_revision == "0002"
        assert ack_body.target_database_revision == "0001"
        assert ack_body.risk_summary and "0002" in ack_body.risk_summary
        checks.append("rollback_migration_risk_confirmation_required")

        # 3. 勾选 acknowledge_migration_risk=True 但缺 OLD_SECRET -> config_needed + suggested_parameters，不恢复已撤销旧密钥
        rb_cfg_needed = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_deployment_id=op_v1,
                acknowledge_migration_risk=True,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-cfg-needed"},
        )
        assert rb_cfg_needed.status_code == 200, rb_cfg_needed.text
        cfg_needed_body = RollbackPlanResult.model_validate(rb_cfg_needed.json())
        assert cfg_needed_body.outcome == "config_needed", cfg_needed_body
        assert cfg_needed_body.suggested_parameters.get("LEGACY_FLAG") == "from-v1-history"
        missing_secret_names = {slot.name for slot in cfg_needed_body.missing_secret_slots}
        assert "OLD_SECRET" in missing_secret_names
        checks.append("rollback_config_needed_no_revived_secret")

        # 4. 补新密钥 OLD_SECRET v2 -> 按历史部署回滚 & 按指定 Release 回滚均成功生成统一计划
        old_sec_v2 = _new_secret("OLD_SECRET", "fresh-secret-for-rollback")
        rb_by_dep = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_deployment_id=op_v1,
                secret_refs={"OLD_SECRET": old_sec_v2["secret_ref"]},
                acknowledge_migration_risk=True,
                reason="按历史部署回滚到V1",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-by-dep"},
        )
        assert rb_by_dep.status_code == 201, rb_by_dep.text
        by_dep_body = RollbackPlanResult.model_validate(rb_by_dep.json())
        assert by_dep_body.outcome == "planned" and by_dep_body.plan_id is not None
        assert by_dep_body.source_deployment_id == op_v1
        assert by_dep_body.target_release_id == rel_v1.release_id
        with hub.api.control.connect() as db:
            rb_plan = read_object(db, project_id, "plan", by_dep_body.plan_id).value
            assert rb_plan.rollback_skip_migrations is True
            assert "database_migrate" not in rb_plan.step_inputs

        rb_by_rel = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_release_id=rel_v1.release_id,
                secret_refs={"OLD_SECRET": old_sec_v2["secret_ref"]},
                acknowledge_migration_risk=True,
                reason="按指定Release回滚到V1",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-by-rel"},
        )
        assert rb_by_rel.status_code == 201, rb_by_rel.text
        by_rel_body = RollbackPlanResult.model_validate(rb_by_rel.json())
        assert by_rel_body.outcome == "planned" and by_rel_body.target_release_id == rel_v1.release_id
        checks.append("rollback_by_deployment_and_by_release")

        # 5. 迁移链不兼容阻止（409）
        rb_incompat = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_release_id=rel_v3_fork.release_id,
                acknowledge_migration_risk=True,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-incompat"},
        )
        assert rb_incompat.status_code == 409, rb_incompat.text
        assert rb_incompat.json()["code"] == "rollback_database_migration_incompatible"
        checks.append("rollback_migration_chain_incompatible_409")

        # 6. database_revision 缺失阻止（409）：
        #    (a) 线上带迁移环境观测丢失 database_revision -> 409
        state_v2_no_db = state_v2.model_copy(update={"database_revision": None})
        _send_observation(remote, token, target, binding_id, state_v2_no_db)
        rb_missing_db1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_deployment_id=op_v1,
                secret_refs={"OLD_SECRET": old_sec_v2["secret_ref"]},
                acknowledge_migration_risk=True,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-missing-db-1"},
        )
        assert rb_missing_db1.status_code == 409, rb_missing_db1.text
        # 恢复正常观测
        _send_observation(remote, token, target, binding_id, state_v2)

        #    (b) 无迁移线上环境（confirmed 且 database_revision=None）指向带迁移目标 -> 409 rollback_database_revision_unverified
        binding_nomig, target_nm, token_nm = _create_target_and_env(hub, delivery_app, remote, project_id, "nomig")
        defn_nomig = _make_definition(COMPOSE_G1, DESCRIPTOR_G1)
        rel_nomig = _seed_release(hub, project_id, defn_nomig, tag="g2-nomig")
        sec_nm = api.post(
            f"/api/projects/{project_id}/environments/{binding_nomig}/secrets",
            json=CreateEnvironmentSecretRequest(name="API_TOKEN", kind="env", value=SecretStr("nm-sec")).model_dump(mode="json"),
        ).json()
        cfg_f_nm = api.post(
            f"/api/projects/{project_id}/environments/{binding_nomig}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="app_cfg", content_utf8="nm: 1\n").model_dump(mode="json"),
        ).json()
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_nomig.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g2-nm",
                    parameters={"LOG_LEVEL": "info", "UI_TITLE": "NM"},
                    secret_refs={"API_TOKEN": sec_nm["secret_ref"]},
                    config_files={"app_cfg": EnvironmentConfigFileRef(file_version_id=cfg_f_nm["file_version_id"], content_sha256=cfg_f_nm["content_sha256"])},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g2-cfg-nm", target_id=binding_nomig,
        )
        _plan_and_approve(
            hub, delivery_app, project_id, binding_nomig, rel_nomig.release_id, "cfg-g2-nm",
            EnvironmentState(environment_revision=0), key_prefix="g2-nm-deploy",
        )
        dep_nm = remote.poll(SecretStr(token_nm), RemotePoll(executor_instance=target_nm.executor_instance, generation=1)).deployment
        _complete_deployment(remote, token_nm, target_nm, dep_nm)

        rb_missing_db2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_nomig}/rollbacks",
            json=CreateRollbackPlanRequest(target_release_id=rel_v1.release_id, acknowledge_migration_risk=True).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-missing-db-2"},
        )
        assert rb_missing_db2.status_code == 409, rb_missing_db2.text
        assert rb_missing_db2.json()["code"] == "rollback_database_revision_unverified"
        checks.append("rollback_database_revision_missing_409")

        # 7. 勾选 acknowledge_migration_risk=True 后仍经完整校验：
        #    (a) 撤销镜像仓库凭据后，勾选 rollback_skip_migrations=True 建回滚计划被拒
        reg_cred = api.post(
            f"/api/projects/{project_id}/registry-credentials",
            json=CreateRegistryCredentialRequest(
                name="g2-reg-cred",
                registry_host="registry.example.invalid",
                auth_kind="bearer",
                secret=SecretStr("reg-token-secret"),
            ).model_dump(mode="json"),
        )
        assert reg_cred.status_code == 201, reg_cred.text
        reg_cred_id = reg_cred.json()["credential_id"]

        reg_sources = tuple(
            RegistryImageSource(
                role=art.role,
                registry_host="registry.example.invalid",
                repository=f"acme/{art.role}",
                manifest_digest=art.manifest_digest,
                config_digest=art.config_digest,
                platform="linux/amd64",
                credential_id=reg_cred_id,
                max_bytes=16 * 1024 * 1024,
            )
            for art in rel_v1.artifacts
        )
        # 凭据有效时允许创建带 registry_sources 的回滚计划
        cfg_for_rb = by_dep_body.config_revision_id
        rb_reg_ok = delivery_app.command(
            hub.actor,
            project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_v1.release_id,
                config_revision_id=cfg_for_rb,
                expected_environment_revision=state_v2.environment_revision,
                expected_state_digest=delivery_digest(state_v2),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                registry_sources=reg_sources,
                rollback_skip_migrations=True,
                rollback_source_deployment_id=op_v1,
            ),
            idempotency_key="g2-rb-reg-ok",
            target_id=binding_id,
        )
        assert rb_reg_ok.status_code == 201, rb_reg_ok.body

        # 撤销仓库凭据后，勾选回滚风险确认仍被明确拒绝
        rev_reg = api.post(
            f"/api/projects/{project_id}/registry-credentials/{reg_cred_id}/revoke",
            json={},
        )
        assert rev_reg.status_code == 200 and rev_reg.json()["status"] == "revoked", rev_reg.text
        rb_reg_denied = delivery_app.command(
            hub.actor,
            project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_v1.release_id,
                config_revision_id=cfg_for_rb,
                expected_environment_revision=state_v2.environment_revision,
                expected_state_digest=delivery_digest(state_v2),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                registry_sources=reg_sources,
                rollback_skip_migrations=True,
                rollback_source_deployment_id=op_v1,
            ),
            idempotency_key="g2-rb-reg-denied",
            target_id=binding_id,
        )
        assert rb_reg_denied.status_code == 409, rb_reg_denied.body
        assert rb_reg_denied.body.code == "deployment_registry_credential_invalid"

        #    (b) 通过真实 revoke_release_validation 撤销 Release 发布验证证据 -> 勾选确认仍被 409 拒绝
        with UnitOfWork(hub.api.normal) as uow:
            revoke_release_validation(
                uow,
                hub.actor,
                project_id,
                rel_v1.validation_operation_id,
                reason="audit_revoked_in_test",
                idempotency_key="g2-revoke-rel-v1-val",
            )
        rb_revoked_val = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/rollbacks",
            json=CreateRollbackPlanRequest(
                target_deployment_id=op_v1,
                secret_refs={"OLD_SECRET": old_sec_v2["secret_ref"]},
                acknowledge_migration_risk=True,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-rb-revoked-val"},
        )
        assert rb_revoked_val.status_code == 409, rb_revoked_val.text
        assert rb_revoked_val.json()["code"] == "release_validation_revoked", rb_revoked_val.json()
        checks.append("acknowledge_risk_still_checks_release_and_registry_credentials")

    return {"group": "rollback_and_migration_guards", "ok": not bugs, "checks": checks, "bugs": bugs}


# ==============================================================================
# 组 3（占坑清理与最小化下发）：占坑修复、无库 registry closeout、最小化 bundle-inputs、迟到归档、
#                 数据库轮换与拒绝 0444
# ==============================================================================


def run_group3_unissued_cancel_and_bundle_inputs(hub, fixture) -> dict:
    project_id = "p5-env03"
    checks: list[str] = []
    bugs: list[dict] = []
    _create_project(hub, project_id, "阶段5组3执行器健壮性与安全")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    api, _ = _build_api_client(hub, delivery_app=delivery_app)
    remote_api = TestClient(create_remote_http_app(remote))

    with ExitStack() as stack:
        stack.callback(api.close)
        stack.callback(remote_api.close)

        # ---- 3.1 首次许可前断线占坑修复 & 已发许可保留 ----
        binding_s, target_s, token_s = _create_target_and_env(hub, delivery_app, remote, project_id, "static-slot")
        defn_static = _make_definition(COMPOSE_G3_STATIC, DESCRIPTOR_G3_STATIC)
        rel_s1 = _seed_release(
            hub, project_id, defn_static, tag="g3-s1",
            registry_host="registry.example.invalid",
            registry_repos={"static_web": "acme/static-web"},
        )
        rel_s2 = _seed_release(
            hub, project_id, defn_static, tag="g3-s2",
            registry_host="registry.example.invalid",
            registry_repos={"static_web": "acme/static-web"},
        )
        reg_cred = api.post(
            f"/api/projects/{project_id}/registry-credentials",
            json=CreateRegistryCredentialRequest(
                name="g3-reg",
                registry_host="registry.example.invalid",
                auth_kind="basic",
                username="deployer",
                secret=SecretStr("registry-pass-123"),
            ).model_dump(mode="json"),
        ).json()

        cfg_s = delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_s1.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g3-s",
                    parameters={"SITE_BANNER": "Static"},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-cfg-s", target_id=binding_s,
        )
        assert cfg_s.status_code == 201, cfg_s.body

        def _static_reg_sources(rel):
            art = rel.artifacts[0]
            return (
                RegistryImageSource(
                    role="static_web",
                    registry_host="registry.example.invalid",
                    repository="acme/static-web",
                    manifest_digest=art.manifest_digest,
                    config_digest=art.config_digest,
                    platform="linux/amd64",
                    credential_id=reg_cred["credential_id"],
                    max_bytes=16 * 1024 * 1024,
                ),
            )

        _, plan_s1_digest, op_s1 = _plan_and_approve(
            hub, delivery_app, project_id, binding_s, rel_s1.release_id, "cfg-g3-s",
            EnvironmentState(environment_revision=0), key_prefix="g3-unissued-1",
            registry_sources=_static_reg_sources(rel_s1),
        )
        polled_s1 = remote.poll(SecretStr(token_s), RemotePoll(executor_instance=target_s.executor_instance, generation=1))
        dep_s1 = polled_s1.deployment

        ledger_dir = Path(stack.enter_context(TemporaryDirectory(prefix="ch-g3-ledger-")))
        ledger_dir.chmod(0o700)
        ledger = stack.enter_context(closing(REMOTE_LEDGER_MOD.Ledger(ledger_dir, target_s.installation_id, initialize=True)))
        # 节点落盘 active（尚未申请任何许可）
        ledger.receive(dep_s1)
        assert len(ledger.active_operations()) == 1

        # Hub 取消 op_s1（因从未签发许可，直接进入 stopped）
        cancel_s1 = cancel_deployment(
            hub.api.control, hub.actor, project_id, op_s1,
            CancelDeploymentRequest(plan_digest=plan_s1_digest, expected_control_revision=1),
            idempotency_key="g3-cancel-s1",
        )
        assert cancel_s1.status == "stopped"

        # 经真实 HTTP POST /remote/v1/operations/{op}/status 查询
        status_resp = remote_api.post(
            f"/remote/v1/operations/{op_s1}/status",
            json=RemoteOperationStatusRequest(
                executor_instance=target_s.executor_instance,
                generation=target_s.generation,
                plan_digest=plan_s1_digest,
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token_s}"},
        )
        assert status_resp.status_code == 200, status_resp.text
        op_status = RemoteOperationStatus.model_validate(status_resp.json())
        assert op_status.can_discard_unissued is True
        assert op_status.ever_issued_permit is False
        assert op_status.issued_grant_ids == ()

        adapter = _RemoteHttpChannelAdapter(remote_api, token_s)
        dummy_backend = _DummyBackend(lambda _b: EnvironmentState(environment_revision=0))
        agent = REMOTE_RUNTIME_MOD.Agent(ledger, adapter, SimpleNamespace(), dummy_backend, target_s)
        stack.callback(agent.close)
        agent._reconcile_local_active_operations()
        assert len(ledger.active_operations()) == 0, "未签发许可占坑应被安全清理"

        # 同一环境立刻重新发起并部署 op_s2（不再冲突）
        plan_s2_id, plan_s2_digest, op_s2 = _plan_and_approve(
            hub, delivery_app, project_id, binding_s, rel_s2.release_id, "cfg-g3-s",
            EnvironmentState(environment_revision=0), key_prefix="g3-issued-2",
            registry_sources=_static_reg_sources(rel_s2),
        )
        dep_s2 = remote.poll(SecretStr(token_s), RemotePoll(executor_instance=target_s.executor_instance, generation=1)).deployment
        ledger.receive(dep_s2)  # 清理后可顺畅写入新操作

        # 模拟 Hub 已签发首步许可但响应丢失（本地无 grants 记录）
        pm_s2 = _issue_step_permit(remote, token_s, target_s, dep_s2, "artifact_prepare", EnvironmentState(environment_revision=0), [])
        status_s2_resp = remote_api.post(
            f"/remote/v1/operations/{op_s2}/status",
            json=RemoteOperationStatusRequest(
                executor_instance=target_s.executor_instance,
                generation=target_s.generation,
                plan_digest=plan_s2_digest,
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token_s}"},
        )
        assert status_s2_resp.status_code == 200, status_s2_resp.text
        st_s2 = RemoteOperationStatus.model_validate(status_s2_resp.json())
        assert st_s2.can_discard_unissued is False
        assert st_s2.ever_issued_permit is True
        assert pm_s2.grant.grant_id in st_s2.issued_grant_ids

        agent._reconcile_local_active_operations()
        assert len(ledger.active_operations()) == 1, "已签发许可绝不能删除本地占坑记录"
        assert pm_s2.grant.grant_id in agent._unaccepted_grants[(op_s2, "artifact_prepare")]
        checks.append("unissued_slot_cleanup_and_issued_permit_retention")

        # ---- 3.2 registry 模式无库自定义服务名首装失败 closeout + 二次首装失败 closeout ----
        assert dep_s2.plan.step_inputs["artifact_prepare"]["delivery_mode"] == "registry"
        assert archive_closeout_scope(dep_s2.plan) == "first_install_before_runtime"
        step_ap = dep_s2.plan.steps[0]
        ap_fail = RemoteStepResult(
            operation_id=op_s2,
            plan_digest=plan_s2_digest,
            step_id="artifact_prepare",
            input_digest=step_ap.input_digest,
            grant_id=pm_s2.grant.grant_id,
            executor_instance=target_s.executor_instance,
            generation=target_s.generation,
            status="failed_known",
            reason_code="remote_registry_access_denied",
            state=EnvironmentState(environment_revision=0),
            evidence_digest=delivery_digest({"op": op_s2, "fail": 1}),
            observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token_s), ap_fail)

        def _do_first_install_closeout(plan_id_c: str, plan_digest_c: str, op_c: str, grant_c: str, target_rev: int, key_c: str):
            fence_c = {
                "operation_id": op_c,
                "plan_digest": plan_digest_c,
                "binding_id": binding_s,
                "target_id": target_s.target_id,
                "installation_id": target_s.installation_id,
                "executor_instance": target_s.executor_instance,
                "generation": target_s.generation,
            }
            rcpt = RemoteCloseoutReceipt(
                scope="first_install_before_runtime",
                environment_revision=target_rev,
                fence_digest=delivery_digest(fence_c),
                ledger_facts_digest=delivery_digest({"op": op_c, "rev": target_rev}),
                physical_evidence_digest=delivery_digest({"op": op_c, "empty": True}),
                retained_state_digest=None,
                stopped_before_migration=False,
                closed_grant_ids=(grant_c,),
                started_step_ids=("artifact_prepare",),
                retained_resources=ResourceVector(disk_bytes=DEFAULT_QUOTA.disk_bytes),
                processes_stopped=True,
                runtime_objects_absent=True,
                observed_at=datetime.now(UTC),
                **fence_c,
            )
            r_post = remote_api.post(
                "/remote/v1/closeouts",
                json=rcpt.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {token_s}"},
            )
            assert r_post.status_code == 200, r_post.text
            c_post = api.post(
                f"/api/projects/{project_id}/deployment-plans/{plan_id_c}/closeout",
                json=CloseDeploymentRequest(plan_digest=plan_digest_c, receipt_digest=delivery_digest(rcpt)).model_dump(mode="json"),
                headers={"Idempotency-Key": key_c},
            )
            assert c_post.status_code == 200, c_post.text
            _send_observation(remote, token_s, target_s, binding_s, EnvironmentState(environment_revision=target_rev))

        _do_first_install_closeout(plan_s2_id, plan_s2_digest, op_s2, pm_s2.grant.grant_id, 1, "g3-closeout-1")
        env_after_c1 = api.get(f"/api/projects/{project_id}/environments/{binding_s}").json()
        assert env_after_c1["active_operation_id"] is None and env_after_c1["environment_revision"] == 1

        # 二次首装失败同样顺利 closeout 解锁
        plan_s3_id, plan_s3_digest, op_s3 = _plan_and_approve(
            hub, delivery_app, project_id, binding_s, rel_s1.release_id, "cfg-g3-s",
            EnvironmentState(environment_revision=1), key_prefix="g3-second-first-install",
            registry_sources=_static_reg_sources(rel_s1),
        )
        dep_s3 = remote.poll(SecretStr(token_s), RemotePoll(executor_instance=target_s.executor_instance, generation=1)).deployment
        pm_s3 = _issue_step_permit(remote, token_s, target_s, dep_s3, "artifact_prepare", EnvironmentState(environment_revision=1), [])
        ap_fail_2 = RemoteStepResult(
            operation_id=op_s3,
            plan_digest=plan_s3_digest,
            step_id="artifact_prepare",
            input_digest=dep_s3.plan.steps[0].input_digest,
            grant_id=pm_s3.grant.grant_id,
            executor_instance=target_s.executor_instance,
            generation=target_s.generation,
            status="failed_known",
            reason_code="remote_registry_access_denied",
            state=EnvironmentState(environment_revision=1),
            evidence_digest=delivery_digest({"op": op_s3, "fail": 2}),
            observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token_s), ap_fail_2)
        _do_first_install_closeout(plan_s3_id, plan_s3_digest, op_s3, pm_s3.grant.grant_id, 2, "g3-closeout-2")
        env_after_c2 = api.get(f"/api/projects/{project_id}/environments/{binding_s}").json()
        assert env_after_c2["active_operation_id"] is None and env_after_c2["environment_revision"] == 2
        checks.append("registry_static_first_and_second_install_closeout")

        # ---- 3.4 迟到上报归档（对已 closeout 的 op_s3 发送迟到步骤结果，只写事件不污染 remote_results） ----
        with hub.worker.normal.connect() as db:
            before_rows = db.execute(select(remote_results).where(remote_results.c.operation_id == op_s3)).all()
            before_count = len(before_rows)

        late_res = RemoteStepResult(
            operation_id=op_s3,
            plan_digest=plan_s3_digest,
            step_id="artifact_prepare",
            input_digest=dep_s3.plan.steps[0].input_digest,
            grant_id=pm_s3.grant.grant_id,
            executor_instance=target_s.executor_instance,
            generation=target_s.generation,
            status="unknown",
            reason_code="remote_step_result_unconfirmed",
            state=EnvironmentState(environment_revision=1),
            evidence_digest=delivery_digest({"op": op_s3, "late": True}),
            observed_at=datetime.now(UTC),
        )
        late_http = remote_api.post(
            "/remote/v1/results",
            json=late_res.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token_s}"},
        )
        assert late_http.status_code == 200, late_http.text

        with hub.worker.normal.connect() as db:
            after_count = len(db.execute(select(remote_results).where(remote_results.c.operation_id == op_s3)).all())
            assert after_count == before_count, (before_count, after_count)
            late_events = db.scalars(select(event_log.c.event_type).where(
                event_log.c.aggregate_id == op_s3,
                event_log.c.event_type == "deployment.late_step_archived",
            )).all()
            assert len(late_events) == 1
        checks.append("late_step_report_archived_without_polluting_results")

        # ---- 3.3 按步骤按服务最小化下发 bundle-inputs ----
        binding_b, target_b, token_b = _create_target_and_env(hub, delivery_app, remote, project_id, "bundle-min")
        defn_bundle = _make_definition(COMPOSE_G3_BUNDLE, DESCRIPTOR_G3_BUNDLE)
        rel_b1 = _seed_release(
            hub, project_id, defn_bundle, tag="g3-b1",
            registry_host="registry.example.invalid",
        )
        sec_api = api.post(
            f"/api/projects/{project_id}/environments/{binding_b}/secrets",
            json=CreateEnvironmentSecretRequest(name="API_TOKEN", kind="env", value=SecretStr("api-only-sec")).model_dump(mode="json"),
        ).json()
        sec_jobs = api.post(
            f"/api/projects/{project_id}/environments/{binding_b}/secrets",
            json=CreateEnvironmentSecretRequest(name="JOBS_TOKEN", kind="env", value=SecretStr("jobs-only-sec")).model_dump(mode="json"),
        ).json()
        cfg_api = api.post(
            f"/api/projects/{project_id}/environments/{binding_b}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="api_cfg", content_utf8="api: 1\n").model_dump(mode="json"),
        ).json()
        cfg_jobs = api.post(
            f"/api/projects/{project_id}/environments/{binding_b}/config-files",
            json=CreateEnvironmentConfigFileRequest(slot_name="jobs_cfg", content_utf8="jobs: 1\n").model_dump(mode="json"),
        ).json()

        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_b1.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g3-b1",
                    parameters={"API_MODE": "normal"},
                    secret_refs={"API_TOKEN": sec_api["secret_ref"], "JOBS_TOKEN": sec_jobs["secret_ref"]},
                    config_files={
                        "api_cfg": EnvironmentConfigFileRef(file_version_id=cfg_api["file_version_id"], content_sha256=cfg_api["content_sha256"]),
                        "jobs_cfg": EnvironmentConfigFileRef(file_version_id=cfg_jobs["file_version_id"], content_sha256=cfg_jobs["content_sha256"]),
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-cfg-b1", target_id=binding_b,
        )

        def _bundle_reg_sources(rel):
            return tuple(
                RegistryImageSource(
                    role=art.role,
                    registry_host="registry.example.invalid",
                    repository=f"acme/{art.role}",
                    manifest_digest=art.manifest_digest,
                    config_digest=art.config_digest,
                    platform="linux/amd64",
                    credential_id=reg_cred["credential_id"],
                    max_bytes=16 * 1024 * 1024,
                )
                for art in rel.artifacts
            )

        # 完成 b1 首装
        _plan_and_approve(
            hub, delivery_app, project_id, binding_b, rel_b1.release_id, "cfg-g3-b1",
            EnvironmentState(environment_revision=0), key_prefix="g3-b1",
            registry_sources=_bundle_reg_sources(rel_b1),
        )
        dep_b1 = remote.poll(SecretStr(token_b), RemotePoll(executor_instance=target_b.executor_instance, generation=1)).deployment
        state_b1, _ = _complete_deployment(remote, token_b, target_b, dep_b1)

        # 仅变更 api 参数 API_MODE -> downtime_services == ["api"]，jobs 不变
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_b1.release_id, expected_config_revision=1,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g3-b2-api-only",
                    parameters={"API_MODE": "updated"},
                    secret_refs={"API_TOKEN": sec_api["secret_ref"], "JOBS_TOKEN": sec_jobs["secret_ref"]},
                    config_files={
                        "api_cfg": EnvironmentConfigFileRef(file_version_id=cfg_api["file_version_id"], content_sha256=cfg_api["content_sha256"]),
                        "jobs_cfg": EnvironmentConfigFileRef(file_version_id=cfg_jobs["file_version_id"], content_sha256=cfg_jobs["content_sha256"]),
                    },
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-cfg-b2", target_id=binding_b,
        )
        _, plan_b2_digest, op_b2 = _plan_and_approve(
            hub, delivery_app, project_id, binding_b, rel_b1.release_id, "cfg-g3-b2-api-only",
            state_b1, key_prefix="g3-b2",
            registry_sources=_bundle_reg_sources(rel_b1),
        )
        dep_b2 = remote.poll(SecretStr(token_b), RemotePoll(executor_instance=target_b.executor_instance, generation=1)).deployment
        assert dep_b2.plan.step_inputs["service_update"]["downtime_services"] == ["api"]

        def _call_bundle(permit_id: str, services_arg=None):
            return remote_api.post(
                f"/remote/v1/operations/{op_b2}/bundle-inputs",
                json=RemoteBundleInputsRequest(
                    permit_id=permit_id,
                    executor_instance=target_b.executor_instance,
                    generation=target_b.generation,
                    services=services_arg,
                ).model_dump(mode="json"),
                headers={"Authorization": f"Bearer {token_b}"},
            )

        preds_b2: list[RemoteStepResult] = []
        # Step 1: artifact_prepare -> 只含仓库凭据，业务密钥与配置文件为空
        pm_ap = _issue_step_permit(remote, token_b, target_b, dep_b2, "artifact_prepare", state_b1, preds_b2)
        bi_ap = _call_bundle(pm_ap.grant.grant_id)
        assert bi_ap.status_code == 200, bi_ap.text
        bi_ap_json = bi_ap.json()
        assert len(bi_ap_json["registry_credentials"]) == 1
        assert bi_ap_json["secrets"] == [] and bi_ap_json["config_files"] == []
        res_ap = RemoteStepResult(
            operation_id=op_b2, plan_digest=plan_b2_digest, step_id="artifact_prepare",
            input_digest=dep_b2.plan.steps[0].input_digest, grant_id=pm_ap.grant.grant_id,
            executor_instance=target_b.executor_instance, generation=1, status="succeeded",
            state=state_b1, evidence_digest=delivery_digest({"s": "ap"}), observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token_b), res_ap)
        preds_b2.append(res_ap)

        # Step 2: runtime_input_check -> 403 拒绝
        pm_ric = _issue_step_permit(remote, token_b, target_b, dep_b2, "runtime_input_check", state_b1, preds_b2)
        bi_ric = _call_bundle(pm_ric.grant.grant_id)
        assert bi_ric.status_code == 403, bi_ric.text
        res_ric = RemoteStepResult(
            operation_id=op_b2, plan_digest=plan_b2_digest, step_id="runtime_input_check",
            input_digest=dep_b2.plan.steps[1].input_digest, grant_id=pm_ric.grant.grant_id,
            executor_instance=target_b.executor_instance, generation=1, status="succeeded",
            state=state_b1, evidence_digest=delivery_digest({"s": "ric"}), observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token_b), res_ric)
        preds_b2.append(res_ric)

        # Step 3: service_update -> 只含 api，不含 jobs 和仓库凭据；越界传 ("jobs",) 返回 403
        pm_su = _issue_step_permit(remote, token_b, target_b, dep_b2, "service_update", state_b1, preds_b2)
        bi_su = _call_bundle(pm_su.grant.grant_id)
        assert bi_su.status_code == 200, bi_su.text
        bi_su_json = bi_su.json()
        assert [item["slot"] for item in bi_su_json["secrets"]] == ["API_TOKEN"]
        assert [item["slot"] for item in bi_su_json["config_files"]] == ["api_cfg"]
        assert bi_su_json["registry_credentials"] == []

        bi_su_oob = _call_bundle(pm_su.grant.grant_id, ("jobs",))
        assert bi_su_oob.status_code == 403, bi_su_oob.text
        assert bi_su_oob.json()["code"] == "remote_bundle_scope_invalid"

        state_b2 = _build_post_deploy_state(dep_b2, environment_revision=state_b1.environment_revision + 1)
        res_su = RemoteStepResult(
            operation_id=op_b2, plan_digest=plan_b2_digest, step_id="service_update",
            input_digest=dep_b2.plan.steps[2].input_digest, grant_id=pm_su.grant.grant_id,
            executor_instance=target_b.executor_instance, generation=1, status="succeeded",
            state=state_b2, evidence_digest=delivery_digest({"s": "su"}), observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token_b), res_su)
        preds_b2.append(res_su)

        # Step 4: health_verify -> 403 拒绝
        pm_hv = _issue_step_permit(remote, token_b, target_b, dep_b2, "health_verify", state_b2, preds_b2)
        bi_hv = _call_bundle(pm_hv.grant.grant_id)
        assert bi_hv.status_code == 403, bi_hv.text
        checks.append("bundle_inputs_step_and_service_minimal_scoping")

        # ---- 3.5 数据库密码轮换排入 database_prepare(mode="rotate")，无关前端参数不触发 ----
        binding_db, target_db, token_db = _create_target_and_env(hub, delivery_app, remote, project_id, "db-rot")
        defn_db = _make_definition(
            COMPOSE_G3_DB_ROTATE,
            DESCRIPTOR_G3_DB_ROTATE,
            migrations={"migrations/versions/0001_init.py": MIGRATION_0001},
        )
        rel_db = _seed_release(hub, project_id, defn_db, tag="g3-db-v1")
        db_pw1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_db}/secrets",
            json=CreateEnvironmentSecretRequest(name="DB_PASS", kind="env", value=SecretStr("db-pw-1")).model_dump(mode="json"),
        ).json()
        db_url1 = api.post(
            f"/api/projects/{project_id}/environments/{binding_db}/secrets",
            json=CreateEnvironmentSecretRequest(name="APP_DB_URL", kind="env", value=SecretStr("postgresql://appuser:db-pw-1@postgres:5432/appdb")).model_dump(mode="json"),
        ).json()
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_db.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-db-v1",
                    parameters={"UI_THEME": "light"},
                    secret_refs={"DB_PASS": db_pw1["secret_ref"], "APP_DB_URL": db_url1["secret_ref"]},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-db-cfg1", target_id=binding_db,
        )
        _plan_and_approve(
            hub, delivery_app, project_id, binding_db, rel_db.release_id, "cfg-db-v1",
            EnvironmentState(environment_revision=0), key_prefix="g3-db-init",
        )
        dep_db1 = remote.poll(SecretStr(token_db), RemotePoll(executor_instance=target_db.executor_instance, generation=1)).deployment
        assert dep_db1.plan.step_inputs["database_prepare"]["mode"] == "init"
        state_db1, _ = _complete_deployment(remote, token_db, target_db, dep_db1)

        # 仅改前端无关参数 UI_THEME -> 不触发 database_prepare
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_db.release_id, expected_config_revision=1,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-db-ui-only",
                    parameters={"UI_THEME": "dark"},
                    secret_refs={"DB_PASS": db_pw1["secret_ref"], "APP_DB_URL": db_url1["secret_ref"]},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-db-cfg-ui", target_id=binding_db,
        )
        ui_plan_res = delivery_app.command(
            hub.actor, project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_db.release_id, config_revision_id="cfg-db-ui-only",
                expected_environment_revision=state_db1.environment_revision,
                expected_state_digest=delivery_digest(state_db1),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                allow_database_restart=False,
            ),
            idempotency_key="g3-db-plan-ui", target_id=binding_db,
        )
        assert ui_plan_res.status_code == 201, ui_plan_res.body
        with hub.api.control.connect() as db:
            ui_plan = read_object(db, project_id, "plan", ui_plan_res.body.object_id).value
        assert "database_prepare" not in ui_plan.step_inputs
        assert ui_plan.step_inputs["service_update"]["downtime_services"] == ["frontend"]

        # 轮换真实数据库密码 DB_PASS -> 未开启 allow_database_restart 被拒，开启后在 database_migrate 前排入 database_prepare(mode="rotate")
        db_pw2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_db}/secrets",
            json=CreateEnvironmentSecretRequest(name="DB_PASS", kind="env", value=SecretStr("db-pw-2-rotated")).model_dump(mode="json"),
        ).json()
        db_url2 = api.post(
            f"/api/projects/{project_id}/environments/{binding_db}/secrets",
            json=CreateEnvironmentSecretRequest(name="APP_DB_URL", kind="env", value=SecretStr("postgresql://appuser:db-pw-2-rotated@postgres:5432/appdb")).model_dump(mode="json"),
        ).json()
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_db.release_id, expected_config_revision=2,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-db-rotate",
                    parameters={"UI_THEME": "dark"},
                    secret_refs={"DB_PASS": db_pw2["secret_ref"], "APP_DB_URL": db_url2["secret_ref"]},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g3-db-cfg-rot", target_id=binding_db,
        )
        rot_denied = delivery_app.command(
            hub.actor, project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_db.release_id, config_revision_id="cfg-db-rotate",
                expected_environment_revision=state_db1.environment_revision,
                expected_state_digest=delivery_digest(state_db1),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                allow_database_restart=False,
            ),
            idempotency_key="g3-db-plan-rot-denied", target_id=binding_db,
        )
        assert rot_denied.status_code == 409 and rot_denied.body.code == "deployment_database_restart_required"

        rot_ok = delivery_app.command(
            hub.actor, project_id,
            CreateDeploymentPlanRequest(
                release_id=rel_db.release_id, config_revision_id="cfg-db-rotate",
                expected_environment_revision=state_db1.environment_revision,
                expected_state_digest=delivery_digest(state_db1),
                start_before=datetime.now(UTC) + timedelta(hours=2),
                allow_database_restart=True,
            ),
            idempotency_key="g3-db-plan-rot-ok", target_id=binding_db,
        )
        assert rot_ok.status_code == 201, rot_ok.body
        with hub.api.control.connect() as db:
            rot_plan = read_object(db, project_id, "plan", rot_ok.body.object_id).value
        step_ids = [s.step_id for s in rot_plan.steps]
        assert "database_prepare" in step_ids and "database_migrate" in step_ids
        assert step_ids.index("database_prepare") < step_ids.index("database_migrate")
        assert rot_plan.step_inputs["database_prepare"]["mode"] == "rotate"
        assert "DB_PASS" in rot_plan.step_inputs["database_prepare"]["rotated_secret_slots"]
        checks.append("database_prepare_rotate_before_migrate_and_frontend_param_no_rotate")

        # ---- 3.6 containers._atomic_write_readonly 对非属主 0400 机密文件 fchown 失败拒绝降级 0444 ----
        sec_tmp_dir = Path(stack.enter_context(TemporaryDirectory(prefix="ch-g3-0400-")))
        secret_file = sec_tmp_dir / "client.key"
        non_self_uid = (os.getuid() + 1000) if hasattr(os, "getuid") else 65532
        with patch("os.fchown", side_effect=PermissionError("Operation not permitted")):
            try:
                REMOTE_CONTAINERS_MOD._atomic_write_readonly(
                    secret_file,
                    b"SUPER-SECRET-PEM",
                    0o400,
                    uid=non_self_uid,
                    gid=non_self_uid,
                    is_secret=True,
                    role="api",
                    target="/run/secrets/client.key",
                )
            except REMOTE_LEDGER_MOD.RemoteError as err:
                assert str(err) == "remote_secret_file_permissions_invalid", str(err)
            else:
                raise AssertionError("非属主 0400 机密文件 fchown 失败不得降级为 0444")
        assert not secret_file.exists()
        assert list(sec_tmp_dir.iterdir()) == []
        # 对照：普通非机密配置文件 fchown 失败允许退为 0444
        plain_cfg_file = sec_tmp_dir / "app.yaml"
        with patch("os.fchown", side_effect=PermissionError("Operation not permitted")):
            REMOTE_CONTAINERS_MOD._atomic_write_readonly(
                plain_cfg_file,
                b"plain: true\n",
                0o444,
                uid=non_self_uid,
                gid=non_self_uid,
                is_secret=False,
                role="api",
                target="/etc/app/app.yaml",
            )
        assert plain_cfg_file.exists() and (plain_cfg_file.stat().st_mode & 0o777) == 0o444
        checks.append("atomic_write_readonly_refuses_0444_downgrade_for_secrets")

    return {"group": "unissued_cancel_and_bundle_inputs", "ok": not bugs, "checks": checks, "bugs": bugs}


# ==============================================================================
# 组 4（独立维护与备份恢复）：无故障独立维护、权限矩阵、备份恢复在线许可与部分覆盖保护
# ==============================================================================


def run_group4_maintenance_restarts_and_backups(hub, fixture) -> dict:
    project_id = "p5-env04"
    checks: list[str] = []
    _create_project(hub, project_id, "阶段5组4独立维护与备份恢复")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    api, actor_box = _build_api_client(hub, delivery_app=delivery_app)
    remote_api = TestClient(create_remote_http_app(remote))

    with ExitStack() as stack:
        stack.callback(api.close)
        stack.callback(remote_api.close)

        # 创建测试用户：developer、maintenance.request 专员、maintenance.approve 专员
        maint_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        stack.callback(maint_engine.dispose)
        im = IdentityMaintenance(maint_engine)
        user_actors = {}
        for uid, name in (
            ("p5-dev", "开发者"),
            ("p5-maint-req", "维护申请人"),
            ("p5-maint-app", "维护审批人"),
        ):
            im.create_user(CreateUserRequest(user_id=uid, display_name=name))
            sess = im.issue_session(IssueSessionRequest(
                user_id=uid,
                credential_file=str(hub.directory / f"sess-{uid}"),
            ))
            user_actors[uid] = _authenticated_actor(uid, sess.session_id, 1)

        proj_app = ProjectApplication(hub.api.normal)

        def _grant(uid: str, role: str, actions: tuple[str, ...], key: str):
            with hub.api.control.connect() as db:
                from modules.projects.tables import projects as proj_tbl
                p_rev = int(db.scalar(select(proj_tbl.c.revision).where(proj_tbl.c.project_id == project_id)))
                perm_rev = int(db.scalar(select(project_policies.c.authorization_revision).where(
                    project_policies.c.project_id == project_id,
                )))
            res = proj_app.grant_role(
                hub.actor,
                project_id,
                GrantProjectRoleRequest(
                    user_id=uid,
                    role=role,
                    actions=actions,
                    expected_project_revision=p_rev,
                    expected_permission_revision=perm_rev,
                ),
                idempotency_key=key,
            )
            assert res.status_code == 200, res.body

        _grant("p5-dev", "developer", ("resource.read", "task.command"), "g4-grant-dev")
        _grant("p5-maint-req", "deployment_approver", ("resource.read", "maintenance.request"), "g4-grant-req")
        _grant("p5-maint-app", "deployment_approver", ("resource.read", "maintenance.approve"), "g4-grant-app")

        # 构造 Agent actor（用于验证 agent 被 403 拒绝）
        proj_scope = ResourceScope(project_id=project_id, resource_kind="project", resource_id=project_id)
        agent_actor = RecordedCommandActor(
            principal=Principal(kind="agent", subject_id="agent-p5", delegator_id="owner"),
            command_id=uuid4().hex,
            audit_session_id=hub.actor.session_id,
            authorization_decision_id=str(uuid4()),
            source_scope=proj_scope,
            source_target=proj_scope,
            delegation_id="deleg-" + uuid4().hex[:16],
            _proof=_COMMAND_PROOF,
        )

        # 建立带 postgres + migrate_init + api + uploads 卷的环境并上线
        binding_id, target, token = _create_target_and_env(hub, delivery_app, remote, project_id, "maint")
        defn = _make_definition(COMPOSE_G4_MAINT, DESCRIPTOR_G4_MAINT)
        rel = _seed_release(hub, project_id, defn, tag="g4-v1")
        db_pw = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/secrets",
            json=CreateEnvironmentSecretRequest(name="DB_PASS", kind="env", value=SecretStr("maint-db-pass")).model_dump(mode="json"),
        ).json()
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g4-v1",
                    parameters={"API_NAME": "maint"},
                    secret_refs={"DB_PASS": db_pw["secret_ref"]},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g4-cfg", target_id=binding_id,
        )
        _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel.release_id, "cfg-g4-v1",
            EnvironmentState(environment_revision=0), key_prefix="g4-deploy",
        )
        dep = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment
        state_live, _ = _complete_deployment(remote, token, target, dep)

        # ---- 4.1 无活跃故障时独立重启（排除 init 服务 migrate_init） ----
        with hub.api.control.connect() as db:
            assert db.scalars(select(incidents.c.incident_id).where(incidents.c.binding_id == binding_id)).all() == []

        init_denied = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_live.environment_revision,
                services=("migrate_init",),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-restart-init"},
        )
        assert init_denied.status_code == 422 and init_denied.json()["code"] == "restart_service_invalid"

        # ---- 4.2 权限矩阵验证：developer / agent 被 403，maintenance.request / maintenance.approve 生效 ----
        # developer 申请/审批均被 403
        actor_box["actor"] = user_actors["p5-dev"]
        assert api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(expected_environment_revision=state_live.environment_revision, services=("api",)).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-dev-restart"},
        ).status_code == 403
        assert api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups",
            json=CreateBackupRequest().model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-dev-backup"},
        ).status_code == 403

        # agent 申请/审批重启、备份均被 403 / IdentityError
        for fn in (
            lambda: create_restart(hub.api.normal, agent_actor, project_id, binding_id, RestartRequest(expected_environment_revision=state_live.environment_revision, services=("api",)), idempotency_key="g4-ag-r"),
            lambda: create_backup(hub.api.normal, agent_actor, project_id, binding_id, CreateBackupRequest(), idempotency_key="g4-ag-b"),
        ):
            try:
                fn()
            except (TaskBoundaryError, IdentityError) as err:
                if isinstance(err, TaskBoundaryError):
                    assert err.status_code == 403, err
            else:
                raise AssertionError("Agent 调用维护接口必须被拒绝")

        # maintenance.request 专员可以申请重启，但无权审批（403）
        actor_box["actor"] = user_actors["p5-maint-req"]
        r_created = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_live.environment_revision,
                services=("api",),
                reason="无故障独立维护重启",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-req-restart"},
        )
        assert r_created.status_code == 201, r_created.text
        r_op = r_created.json()
        assert r_op["status"] == "pending"

        r_self_approve = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts/{r_op['operation_id']}/approve",
            json=RestartApproval(plan_digest=r_op["plan_digest"]).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-req-approve-denied"},
        )
        assert r_self_approve.status_code == 403

        # maintenance.approve 专员不能申请（403），但可以审批（200）
        actor_box["actor"] = user_actors["p5-maint-app"]
        assert api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(expected_environment_revision=state_live.environment_revision, services=("api",)).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-app-create-denied"},
        ).status_code == 403

        # agent 尝试审批重启同样被 403
        try:
            approve_restart(
                hub.api.normal, agent_actor, project_id, binding_id,
                r_op["operation_id"], RestartApproval(plan_digest=r_op["plan_digest"]),
                idempotency_key="g4-ag-app-r",
            )
        except TaskBoundaryError as err:
            assert err.status_code == 403
        else:
            raise AssertionError("Agent 审批重启必须 403")

        r_approved = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts/{r_op['operation_id']}/approve",
            json=RestartApproval(plan_digest=r_op["plan_digest"]).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-app-approve-ok"},
        )
        assert r_approved.status_code == 200 and r_approved.json()["status"] == "approved"

        # 完成该独立重启：poll -> restarts/permits -> restarts/results
        actor_box["actor"] = hub.actor
        r_poll = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert r_poll.kind == "restart" and r_poll.restart.operation_id == r_op["operation_id"]
        c_digest = delivery_digest({"api": "cid-api-1"})
        before_digest = delivery_digest({"api": "2026-01-01T00:00:00Z"})
        after_digest = delivery_digest({"api": "2026-01-01T00:05:00Z"})
        r_pm = remote_api.post(
            "/remote/v1/restarts/permits",
            json=RestartPermitRequest(
                operation_id=r_op["operation_id"],
                plan_digest=r_op["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
                container_digest=c_digest,
                before_digest=before_digest,
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r_pm.status_code == 200 and r_pm.json()["grant"] is not None, r_pm.text
        r_grant_id = r_pm.json()["grant"]["grant_id"]
        r_res_post = remote_api.post(
            "/remote/v1/restarts/results",
            json=RestartResult(
                operation_id=r_op["operation_id"],
                plan_digest=r_op["plan_digest"],
                grant_id=r_grant_id,
                executor_instance=target.executor_instance,
                generation=1,
                status="succeeded",
                observed_at=datetime.now(UTC),
                container_digest=c_digest,
                before_digest=before_digest,
                after_digest=after_digest,
                loaded_image_ids={"api": state_live.services["api"].loaded_image_id},
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r_res_post.status_code == 200, r_res_post.text
        assert api.get(f"/api/projects/{project_id}/environments/{binding_id}/restarts/{r_op['operation_id']}").json()["status"] == "succeeded"
        checks.append("independent_restart_excludes_init_and_permission_matrix")

        # 关联活跃故障时，重启成功绝不自动关闭故障
        # 先创建一条探针策略并报一次失败开单（failure_threshold=1）
        save_policy(
            hub.api.normal, hub.actor, project_id, binding_id,
            ProbeSettings(
                probe_key="g4-health",
                source="internal_http",
                kind="http",
                service="api",
                port=8080,
                path="/health",
                expected_statuses=(200,),
                interval_seconds=30,
                timeout_seconds=5,
                failure_threshold=1,
                recovery_seconds=60,
                enabled=True,
            ),
            "g4-probe-policy",
        )
        b_jobs = remote.bindings(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert len(b_jobs.probes) == 1
        remote.report_probes(
            SecretStr(token),
            RemoteProbeReportRequest(
                binding_id=binding_id,
                executor_instance=target.executor_instance,
                generation=1,
                observed_at=datetime.now(UTC),
                probes=(ProbeReport(
                    job=b_jobs.probes[0],
                    observed_at=datetime.now(UTC),
                    result=ProbeResult(status_code=503, duration_ms=12, passed=False, reason="http_status"),
                ),),
            ),
        )
        with hub.api.control.connect() as db:
            inc_row = db.execute(select(incidents).where(
                incidents.c.binding_id == binding_id,
                incidents.c.status == "investigating",
            )).mappings().one()
            inc_id = inc_row["incident_id"]

        r_inc = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_live.environment_revision,
                services=("api",),
                incident_id=inc_id,
                reason="关联故障重启",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-inc-restart"},
        ).json()
        api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts/{r_inc['operation_id']}/approve",
            json=RestartApproval(plan_digest=r_inc["plan_digest"]).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-inc-restart-approve"},
        )
        r_inc_pm = remote_api.post(
            "/remote/v1/restarts/permits",
            json=RestartPermitRequest(
                operation_id=r_inc["operation_id"],
                plan_digest=r_inc["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
                container_digest=c_digest,
                before_digest=before_digest,
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        remote_api.post(
            "/remote/v1/restarts/results",
            json=RestartResult(
                operation_id=r_inc["operation_id"],
                plan_digest=r_inc["plan_digest"],
                grant_id=r_inc_pm["grant"]["grant_id"],
                executor_instance=target.executor_instance,
                generation=1,
                status="succeeded",
                observed_at=datetime.now(UTC),
                container_digest=c_digest,
                before_digest=before_digest,
                after_digest=after_digest,
                loaded_image_ids={"api": state_live.services["api"].loaded_image_id},
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        with hub.api.control.connect() as db:
            inc_after = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc_id))
            assert inc_after == "investigating", inc_after
        checks.append("incident_linked_restart_does_not_auto_close_incident")

        # ---- 4.3 & 4.4 预授权自动重启与自动备份、未审批/摘要不符/漂移拒签、恢复强制人工审批与部分覆盖保护 ----
        # 先在无预授权下创建一个待审批备份，验证未审批调 backups/permits 被拒
        b_pending = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups",
            json=CreateBackupRequest(note="未审批备份拒签测试").model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-bk-pending"},
        )
        assert b_pending.status_code == 201 and b_pending.json()["status"] == "pending"
        b_pending_data = b_pending.json()

        bk_unapproved_pm = remote_api.post(
            "/remote/v1/backups/permits",
            json=BackupPermitRequest(
                backup_id=b_pending_data["backup_id"],
                operation_id=b_pending_data["operation_id"],
                plan_digest=b_pending_data["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bk_unapproved_pm.status_code == 409 and bk_unapproved_pm.json()["code"] == "remote_execution_gate_closed"

        # 批准该备份后，测试摘要不符拒签 & 漂移拒签（不写入 issued）
        b_app = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups/{b_pending_data['backup_id']}/approve",
            json=ApproveBackupRequest(plan_digest=b_pending_data["plan_digest"]).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-bk-approve-1"},
        )
        assert b_app.status_code == 200 and b_app.json()["status"] == "approved"

        bk_bad_digest = remote_api.post(
            "/remote/v1/backups/permits",
            json=BackupPermitRequest(
                backup_id=b_pending_data["backup_id"],
                operation_id=b_pending_data["operation_id"],
                plan_digest="sha256:" + "f" * 64,
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bk_bad_digest.status_code == 409 and bk_bad_digest.json()["code"] == "remote_plan_digest_mismatch"

        # 上报漂移观测后申请备份许可 -> 拒签且 grant 为 None（状态转 invalidated）
        drifted_state = state_live.model_copy(update={"unregistered_resources": ("unregistered-container-x",)})
        _send_observation(remote, token, target, binding_id, drifted_state, reconciled=True)
        bk_drifted_pm = remote_api.post(
            "/remote/v1/backups/permits",
            json=BackupPermitRequest(
                backup_id=b_pending_data["backup_id"],
                operation_id=b_pending_data["operation_id"],
                plan_digest=b_pending_data["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bk_drifted_pm.status_code == 200 and bk_drifted_pm.json()["grant"] is None
        # 恢复干净观测
        _send_observation(remote, token, target, binding_id, state_live)
        checks.append("backup_permit_rejects_unapproved_bad_digest_and_drift")

        # 开启环境预授权（允许 deploy, restart, backup）
        preauth_resp = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/preauthorization",
            json=SetEnvironmentAuthorization(
                expected_revision=0,
                scope=EnvironmentScope(
                    source_id=rel.repository_id,
                    target_branch="refs/heads/main",
                    actions=("deploy", "restart", "backup"),
                    resources=HOST_CAPACITY,
                    migration="none",
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                ),
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-set-preauth"},
        )
        assert preauth_resp.status_code == 200, preauth_resp.text
        grant_rev = preauth_resp.json()["revision"]

        # 预授权下自动批准重启（非数据库服务 api）
        auto_r = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(
                expected_environment_revision=state_live.environment_revision,
                services=("api",),
                reason="预授权自动重启",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-auto-restart"},
        )
        assert auto_r.status_code == 201, auto_r.text
        auto_r_data = auto_r.json()
        assert auto_r_data["status"] == "approved" and auto_r_data["preauthorization_revision"] == grant_rev
        # 完成该自动重启
        auto_r_pm = remote_api.post(
            "/remote/v1/restarts/permits",
            json=RestartPermitRequest(
                operation_id=auto_r_data["operation_id"],
                plan_digest=auto_r_data["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
                container_digest=c_digest,
                before_digest=before_digest,
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        remote_api.post(
            "/remote/v1/restarts/results",
            json=RestartResult(
                operation_id=auto_r_data["operation_id"],
                plan_digest=auto_r_data["plan_digest"],
                grant_id=auto_r_pm["grant"]["grant_id"],
                executor_instance=target.executor_instance,
                generation=1,
                status="succeeded",
                observed_at=datetime.now(UTC),
                container_digest=c_digest,
                before_digest=before_digest,
                after_digest=after_digest,
                loaded_image_ids={"api": state_live.services["api"].loaded_image_id},
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )

        # 预授权下自动批准备份 -> 走在线许可并完成备份
        auto_bk = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups",
            json=CreateBackupRequest(note="预授权自动备份").model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-auto-backup"},
        )
        assert auto_bk.status_code == 201, auto_bk.text
        bk_data = auto_bk.json()
        assert bk_data["status"] == "approved" and bk_data["preauthorization_revision"] == grant_rev

        bk_poll = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert bk_poll.kind == "backup" and bk_poll.backup.backup_id == bk_data["backup_id"]

        bk_pm = remote_api.post(
            "/remote/v1/backups/permits",
            json=BackupPermitRequest(
                backup_id=bk_data["backup_id"],
                operation_id=bk_data["operation_id"],
                plan_digest=bk_data["plan_digest"],
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bk_pm.status_code == 200 and bk_pm.json()["grant"] is not None, bk_pm.text
        bk_grant_id = bk_pm.json()["grant"]["grant_id"]
        backup_sha = _sha256_text("encrypted-backup-archive-g4")

        bk_res = remote_api.post(
            "/remote/v1/backups/results",
            json=RemoteBackupResult(
                backup_id=bk_data["backup_id"],
                operation_id=bk_data["operation_id"],
                plan_digest=bk_data["plan_digest"],
                grant_id=bk_grant_id,
                executor_instance=target.executor_instance,
                generation=1,
                status="succeeded",
                observed_at=datetime.now(UTC),
                size_bytes=4096,
                sha256_digest=backup_sha,
                encrypted=True,
                entries=(
                    BackupArtifactEntry(kind="volume_archive", name="uploads", size_bytes=2048, sha256=_sha256_text("vol")),
                ),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert bk_res.status_code == 200, bk_res.text
        checks.append("preauth_auto_restart_and_auto_backup_with_online_permit")

        # 在同一预授权开启下发起恢复 -> 必须强制停在 pending 等待人工单独审批
        rst_create = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups/{bk_data['backup_id']}/restore",
            json=CreateRestoreRequest(
                expected_sha256=backup_sha,
                expected_environment_revision=state_live.environment_revision,
                acknowledge_downtime=True,
                note="恢复测试",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-create-restore"},
        )
        assert rst_create.status_code == 201, rst_create.text
        rst_data = rst_create.json()
        assert rst_data["status"] == "pending", rst_data

        # 未审批时申请 restores/permits 被拒
        rst_unapproved_pm = remote_api.post(
            "/remote/v1/restores/permits",
            json=RestorePermitRequest(
                restore_id=rst_data["restore_id"],
                backup_id=bk_data["backup_id"],
                operation_id=rst_data["operation_id"],
                plan_digest=rst_data["plan_digest"],
                verified_backup_sha256=backup_sha,
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rst_unapproved_pm.status_code == 409 and rst_unapproved_pm.json()["code"] == "remote_execution_gate_closed"

        # Agent 审批恢复被 403
        try:
            approve_restore(
                hub.api.normal, agent_actor, project_id, binding_id,
                rst_data["restore_id"],
                ApproveRestoreRequest(expected_sha256=backup_sha, plan_digest=rst_data["plan_digest"]),
                idempotency_key="g4-ag-app-rst",
            )
        except TaskBoundaryError as err:
            assert err.status_code == 403
        else:
            raise AssertionError("Agent 审批恢复必须被 403 拒绝")

        # 人工单独审批恢复 -> approved
        rst_app = api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restores/{rst_data['restore_id']}/approve",
            json=ApproveRestoreRequest(
                expected_sha256=backup_sha,
                plan_digest=rst_data["plan_digest"],
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-approve-restore"},
        )
        assert rst_app.status_code == 200 and rst_app.json()["status"] == "approved"

        # 摘要不符调 restores/permits 被拒
        rst_bad_sha = remote_api.post(
            "/remote/v1/restores/permits",
            json=RestorePermitRequest(
                restore_id=rst_data["restore_id"],
                backup_id=bk_data["backup_id"],
                operation_id=rst_data["operation_id"],
                plan_digest=rst_data["plan_digest"],
                verified_backup_sha256="sha256:" + "0" * 64,
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rst_bad_sha.status_code == 409 and rst_bad_sha.json()["code"] == "restore_digest_mismatch"

        # 正确请求签发恢复在线许可
        rst_pm = remote_api.post(
            "/remote/v1/restores/permits",
            json=RestorePermitRequest(
                restore_id=rst_data["restore_id"],
                backup_id=bk_data["backup_id"],
                operation_id=rst_data["operation_id"],
                plan_digest=rst_data["plan_digest"],
                verified_backup_sha256=backup_sha,
                mapping=_make_time_mapping(remote, token, target),
                actual_state_digest=delivery_digest(state_live),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rst_pm.status_code == 200 and rst_pm.json()["grant"] is not None, rst_pm.text
        rst_grant_id = rst_pm.json()["grant"]["grant_id"]

        # 部分覆盖中断重连上报 status="unknown", partial_overwrite=True, touched_volumes=("uploads",)
        partial_post = remote_api.post(
            "/remote/v1/restores/results",
            json=RemoteRestoreResult(
                restore_id=rst_data["restore_id"],
                backup_id=bk_data["backup_id"],
                operation_id=rst_data["operation_id"],
                plan_digest=rst_data["plan_digest"],
                grant_id=rst_grant_id,
                executor_instance=target.executor_instance,
                generation=1,
                status="unknown",
                observed_at=datetime.now(UTC),
                verified_sha256=backup_sha,
                partial_overwrite=True,
                touched_volumes=("uploads",),
                database_touched=True,
                reason_code="restore_partial_overwrite_detected",
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert partial_post.status_code == 200, partial_post.text

        restores_list = api.get(f"/api/projects/{project_id}/environments/{binding_id}/restores").json()["items"]
        matched_rst = next(item for item in restores_list if item["restore_id"] == rst_data["restore_id"])
        assert matched_rst["status"] == "unknown"
        assert matched_rst["partial_overwrite"] is True
        assert tuple(matched_rst["touched_volumes"]) == ("uploads",)
        assert matched_rst["database_touched"] is True

        # 验证后续互斥操作全部被阻止（重启 / 备份 / 部署规划）
        assert api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/restarts",
            json=RestartRequest(expected_environment_revision=state_live.environment_revision, services=("api",)).model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-blocked-restart"},
        ).status_code == 409
        assert api.post(
            f"/api/projects/{project_id}/environments/{binding_id}/backups",
            json=CreateBackupRequest().model_dump(mode="json"),
            headers={"Idempotency-Key": "g4-blocked-backup"},
        ).status_code == 409
        blocked_plan = delivery_app.command(
            hub.actor, project_id,
            CreateDeploymentPlanRequest(
                release_id=rel.release_id, config_revision_id="cfg-g4-v1",
                expected_environment_revision=state_live.environment_revision,
                expected_state_digest=delivery_digest(state_live),
                start_before=datetime.now(UTC) + timedelta(hours=2),
            ),
            idempotency_key="g4-blocked-deploy", target_id=binding_id,
        )
        assert blocked_plan.status_code == 409 and blocked_plan.body.code == "environment_execution_pending"
        checks.append("restore_manual_approval_online_permit_and_partial_overwrite_lock")

    return {"group": "maintenance_restarts_and_backups", "ok": True, "checks": checks}


# ==============================================================================
# 组 5（远端显式通道与应急门控）：显式 kind 分发、65 探针分批 64、慢探针不阻塞停止指令、异步上报与应急暂停
# ==============================================================================


def run_group5_remote_channel_and_emergency_gate(hub, fixture) -> dict:
    project_id = "p5-env05"
    checks: list[str] = []
    bugs: list[dict] = []
    _create_project(hub, project_id, "阶段5组5通道与异步探针")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client, emergency_drill=True)
    api, _ = _build_api_client(hub, delivery_app=delivery_app)
    remote_api = TestClient(create_remote_http_app(remote))

    with ExitStack() as stack:
        stack.callback(api.close)
        stack.callback(remote_api.close)

        binding_id, target, token = _create_target_and_env(
            hub, delivery_app, remote, project_id, "probes", emergency_enabled=True,
        )
        defn = _make_definition(COMPOSE_G5_G6_AUTO, DESCRIPTOR_G5_G6_AUTO)
        rel_v1 = _seed_release(hub, project_id, defn, tag="g5-v1")
        rel_v2 = _seed_release(hub, project_id, defn, tag="g5-v2")

        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_v1.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g5-v1",
                    parameters={"APP_GREETING": "hello-g5"},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g5-cfg", target_id=binding_id,
        )
        _, plan1_digest, op1 = _plan_and_approve(
            hub, delivery_app, project_id, binding_id, rel_v1.release_id, "cfg-g5-v1",
            EnvironmentState(environment_revision=0), key_prefix="g5-v1",
        )
        dep1 = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment
        state_v1, _ = _complete_deployment(remote, token, target, dep1)

        # 逻辑停用部署后自动生成的默认探针，精确创建 65 条到期机内探针
        with hub.api.control.connect() as db:
            auto_keys = list(db.scalars(
                select(probe_policies.c.probe_key)
                .where(probe_policies.c.binding_id == binding_id)
                .distinct()
            ).all())
        for idx, auto_key in enumerate(auto_keys):
            remove_probe_policy(
                hub.api.normal, hub.actor, project_id, binding_id, auto_key, f"g5-rm-auto-{idx}",
            )

        for i in range(1, 66):
            save_policy(
                hub.api.normal,
                hub.actor,
                project_id,
                binding_id,
                ProbeSettings(
                    probe_key=f"probe-{i:03d}",
                    source="internal_http",
                    kind="http",
                    service="api",
                    port=8080,
                    path=f"/health/{i:03d}",
                    expected_statuses=(200,),
                    interval_seconds=60,
                    timeout_seconds=5,
                    failure_threshold=3,
                    recovery_seconds=60,
                    enabled=True,
                ),
                f"g5-save-probe-{i:03d}",
            )

        # 5.1 bindings() 首批 64 条 + has_more_probes=True，上报后次批 1 条 + has_more_probes=False
        b1_resp = remote_api.post(
            "/remote/v1/bindings",
            json=RemotePoll(executor_instance=target.executor_instance, generation=1).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert b1_resp.status_code == 200, b1_resp.text
        b1 = RemoteBindings.model_validate(b1_resp.json())
        assert len(b1.probes) == 64 and b1.has_more_probes is True
        batch1_keys = {job.probe_key for job in b1.probes}

        now_ts = datetime.now(UTC)
        rep1 = remote_api.post(
            "/remote/v1/probes/reports",
            json=RemoteProbeReportRequest(
                binding_id=binding_id,
                executor_instance=target.executor_instance,
                generation=1,
                observed_at=now_ts,
                probes=tuple(
                    ProbeReport(
                        job=job,
                        observed_at=now_ts,
                        result=ProbeResult(status_code=200, duration_ms=5, passed=True, reason="ok"),
                    )
                    for job in b1.probes
                ),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rep1.status_code == 200 and rep1.json()["accepted"] == 64, rep1.text

        b2_resp = remote_api.post(
            "/remote/v1/bindings",
            json=RemotePoll(executor_instance=target.executor_instance, generation=1).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert b2_resp.status_code == 200, b2_resp.text
        b2 = RemoteBindings.model_validate(b2_resp.json())
        assert len(b2.probes) == 1 and b2.has_more_probes is False
        batch2_keys = {job.probe_key for job in b2.probes}
        assert len(batch1_keys | batch2_keys) == 65 and not (batch1_keys & batch2_keys)

        # 上报第 65 条探针并验证独立异步证据上报 POST /remote/v1/evidence
        rep2 = remote_api.post(
            "/remote/v1/probes/reports",
            json=RemoteProbeReportRequest(
                binding_id=binding_id,
                executor_instance=target.executor_instance,
                generation=1,
                observed_at=datetime.now(UTC),
                probes=(
                    ProbeReport(
                        job=b2.probes[0],
                        observed_at=datetime.now(UTC),
                        result=ProbeResult(status_code=200, duration_ms=6, passed=True, reason="ok"),
                    ),
                ),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert rep2.status_code == 200 and rep2.json()["accepted"] == 1
        with hub.worker.normal.connect() as db:
            cnt = db.scalar(
                select(func.count()).select_from(probe_samples).join(
                    probe_policies, probe_policies.c.policy_id == probe_samples.c.policy_id,
                ).where(probe_policies.c.binding_id == binding_id)
            )
            assert cnt == 65, cnt

        ev_obs = datetime.now(UTC)
        ev_line_at = log_end(ev_obs) - timedelta(seconds=10)
        ev_resp = remote_api.post(
            "/remote/v1/evidence",
            json=RemoteEvidenceReportRequest(
                binding_id=binding_id,
                executor_instance=target.executor_instance,
                generation=1,
                observed_at=ev_obs,
                evidence=EvidenceBatch(samples=(
                    ServiceSample(
                        service="api",
                        cpu_millicores=42,
                        memory_bytes=64 * 1024 * 1024,
                        logs=(EvidenceLine(at=ev_line_at, stream="stdout", level="INFO", message="async evidence ok"),),
                        truncated=False,
                        log_gap=False,
                    ),
                )),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert ev_resp.status_code == 200 and ev_resp.json()["accepted"] == 1, ev_resp.text
        with hub.worker.normal.connect() as db:
            assert db.scalar(select(func.count()).select_from(evidence_logs).where(evidence_logs.c.binding_id == binding_id)) >= 1
            assert db.scalar(select(func.count()).select_from(evidence_metrics).where(
                evidence_metrics.c.binding_id == binding_id,
                evidence_metrics.c.source == "api",
            )) >= 1
        checks.append("probes_65_batched_64_plus_1_and_async_reports")

        # 5.2 RemotePollResult.kind 显式分发无歧义检验
        idle_poll = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1))
        assert idle_poll.kind == "idle" and idle_poll.status == "idle"
        try:
            RemotePollResult(kind="restart", code="restart_service", deployment=dep1)
        except ValidationError:
            pass
        else:
            raise AssertionError("RemotePollResult 负载与 kind 错配必须被拒绝")
        checks.append("explicit_poll_kind_validation")

        # 5.2b 真实 services/remote-agent/channel.py::Channel.poll 与 remote_application.py::poll 空闲协议对接核对
        tok_dir = Path(stack.enter_context(TemporaryDirectory(prefix="ch-g5-tok-")))
        tok_dir.chmod(0o700)
        tok_file = tok_dir / "token"
        fd_tok = os.open(tok_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd_tok, "wb") as handle:
            handle.write(token.encode("ascii"))
        real_ch = REMOTE_CHANNEL_MOD.Channel("http://127.0.0.1:18999", tok_file)
        stack.callback(real_ch.close)
        real_ch.client.close()
        real_ch.client = TestClient(create_remote_http_app(remote))
        ch_idle = real_ch.poll(target.executor_instance, 1)
        assert ch_idle.kind == "idle" and ch_idle.code == "no_pending_plan", ch_idle
        checks.append("real_channel_idle_poll_protocol_match")

        # 5.3 慢探针阻塞期间，主循环 Agent.run_once() 仍及时经 poll() 领到停止指令
        # 添加一个未采样的探针以触发后台线程执行慢探针
        save_policy(
            hub.api.normal,
            hub.actor,
            project_id,
            binding_id,
            ProbeSettings(
                probe_key="slow-probe",
                source="internal_http",
                kind="http",
                service="api",
                port=8080,
                path="/slow",
                expected_statuses=(200,),
                interval_seconds=60,
                timeout_seconds=10,
                failure_threshold=3,
                recovery_seconds=60,
                enabled=True,
            ),
            "g5-save-slow-probe",
        )
        ledger_dir = Path(stack.enter_context(TemporaryDirectory(prefix="ch-g5-ledger-")))
        ledger_dir.chmod(0o700)
        ledger = stack.enter_context(closing(REMOTE_LEDGER_MOD.Ledger(ledger_dir, target.installation_id, initialize=True)))
        adapter = _RemoteHttpChannelAdapter(remote_api, token)
        backend = _DummyBackend(lambda _b: state_v1)
        agent = REMOTE_RUNTIME_MOD.Agent(ledger, adapter, SimpleNamespace(), backend, target, probe_channel=adapter)
        stack.callback(agent.close)

        probe_started = threading.Event()
        probe_release = threading.Event()

        def _slow_probe(_docker, _snapshot, _job):
            probe_started.set()
            probe_release.wait(timeout=5.0)
            return ProbeResult(status_code=200, duration_ms=1200, passed=True, reason="ok")

        with patch.object(REMOTE_PROBES_MOD, "run_probe_job", side_effect=_slow_probe):
            # 第 1 次 run_once() 处于 idle，上报状态并把慢探针投递到后台守护线程
            idle_code = agent.run_once()
            assert idle_code == "no_pending_plan", idle_code
            assert probe_started.wait(timeout=3.0), "后台慢探针线程未能按期启动"

            # 此时慢探针仍在阻塞（probe_release 未置位），Hub 发起部署 + 签发首步许可 + 取消触发 stop_requested
            _, plan2_digest, op2 = _plan_and_approve(
                hub, delivery_app, project_id, binding_id, rel_v2.release_id, "cfg-g5-v1",
                state_v1, key_prefix="g5-stop-while-slow",
            )
            dep2 = remote.poll(SecretStr(token), RemotePoll(executor_instance=target.executor_instance, generation=1)).deployment
            ledger.receive(dep2)
            _issue_step_permit(remote, token, target, dep2, "artifact_prepare", state_v1, [])
            cancel_deployment(
                hub.api.control, hub.actor, project_id, op2,
                CancelDeploymentRequest(plan_digest=plan2_digest, expected_control_revision=state_v1.environment_revision + 1),
                idempotency_key="g5-cancel-op2",
            )

            # 在慢探针仍阻塞期间执行主循环 run_once()，计时验证毫秒级领到并确认停止指令
            t0 = time.monotonic()
            stop_outcome = agent.run_once()
            elapsed = time.monotonic() - t0
            assert stop_outcome == "stopped", stop_outcome
            assert elapsed < 1.0, f"主循环被慢探针阻塞，耗时 {elapsed:.2f}s"
            assert not probe_release.is_set()
            probe_release.set()
        checks.append("slow_probe_does_not_block_stop_command")

        # 5.4 应急交还未确认前，普通部署与维护派发暂停
        binding_em, target_em, token_em = _create_target_and_env(
            hub, delivery_app, remote, project_id, "emerg", emergency_enabled=True,
        )
        delivery_app.command(
            hub.actor, project_id,
            CreateEnvironmentConfigRequest(
                release_id=rel_v1.release_id, expected_config_revision=0,
                configuration=ComposeEnvironmentConfig(
                    config_revision_id="cfg-g5-em",
                    parameters={"APP_GREETING": "hello-em"},
                ),
                resources=DEFAULT_QUOTA,
            ),
            idempotency_key="g5-cfg-em", target_id=binding_em,
        )
        _, plan_em_digest, op_em = _plan_and_approve(
            hub, delivery_app, project_id, binding_em, rel_v1.release_id, "cfg-g5-em",
            EnvironmentState(environment_revision=0), key_prefix="g5-em-v1",
        )
        dep_em = remote.poll(SecretStr(token_em), RemotePoll(executor_instance=target_em.executor_instance, generation=1)).deployment
        state_em, _ = _complete_deployment(remote, token_em, target_em, dep_em)

        # 在提交应急报告前，先批准一条普通重启任务以验证应急期间被暂停派发
        em_restart = api.post(
            f"/api/projects/{project_id}/environments/{binding_em}/restarts",
            json=RestartRequest(expected_environment_revision=state_em.environment_revision, services=("api",)).model_dump(mode="json"),
            headers={"Idempotency-Key": "g5-em-restart-create"},
        ).json()
        api.post(
            f"/api/projects/{project_id}/environments/{binding_em}/restarts/{em_restart['operation_id']}/approve",
            json=RestartApproval(plan_digest=em_restart["plan_digest"]).model_dump(mode="json"),
            headers={"Idempotency-Key": "g5-em-restart-approve"},
        )
        # 确认应急报告前 poll 能领到该维护任务
        pre_em_poll = remote.poll(SecretStr(token_em), RemotePoll(executor_instance=target_em.executor_instance, generation=1))
        assert pre_em_poll.kind == "restart"

        # 提交本机应急报告（尚未完成交还确认）
        maint_id = "maint-" + uuid4().hex[:16]
        rec_op_id = "recovery-" + uuid4().hex[:16]
        rec_plan = RecoveryPlan(
            action="controlled_restart",
            service="api",
            source_operation_id=None,
            maintenance_id=maint_id,
            binding_id=binding_em,
            original_operation_id=op_em,
            original_plan_digest=plan_em_digest,
            recovery_operation_id=rec_op_id,
            source_plan_digest=None,
            before=state_em,
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        em_report = EmergencyReport(
            gate=MaintenanceGate(
                maintenance_id=maint_id,
                installation_id=target_em.installation_id,
                executor_instance=target_em.executor_instance,
                profile_id="prof-1",
                profile_revision=1,
                local_admin_identity="root-admin",
                resource_scope=(binding_em, target_em.installation_id),
                original_operation_id=op_em,
                recovery_operation_id=rec_op_id,
            ),
            target_id=target_em.target_id,
            generation=target_em.generation,
            original_plan_digest=plan_em_digest,
            original_status="succeeded",
            closed_grant_ids=(),
            plan=rec_plan,
            plan_digest=delivery_digest(rec_plan),
            outcome="succeeded",
            state=state_em,
            observed_at=datetime.now(UTC),
        )
        em_resp = remote_api.post(
            "/remote/v1/emergency/reports",
            json=em_report.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token_em}"},
        )
        assert em_resp.status_code == 200, em_resp.text

        # 应急交还未确认前：poll 暂停所有普通部署与维护派发
        paused_poll = remote_api.post(
            "/remote/v1/poll",
            json=RemotePoll(executor_instance=target_em.executor_instance, generation=1).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token_em}"},
        )
        assert paused_poll.status_code == 200, paused_poll.text
        paused_res = RemotePollResult.model_validate(paused_poll.json())
        assert paused_res.kind == "waiting_authorization"
        assert paused_res.code == "target_executor_reconciliation_pending"
        with UnitOfWork(hub.worker.normal) as uow:
            cred_stub = {
                "project_id": project_id,
                "target_id": target_em.target_id,
                "installation_id": target_em.installation_id,
            }
            assert poll_maintenance_work(uow, cred_stub, target_em) is None
        checks.append("emergency_handback_pending_pauses_deployment_and_maintenance")

    return {"group": "remote_channel_and_emergency_gate", "ok": not bugs, "checks": checks, "bugs": bugs}


# ==============================================================================
# 组 6（预授权自动部署与监测唤醒）：预授权自动部署、撤权即时停止、上线自动监测与首轮样本唤醒下一环境
# ==============================================================================


@contextmanager
def _auto_worker(fixture, hub):
    runtime = import_module("services.hub-worker.runtime")
    tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    agents = AgentRuntimeApplication(hub.worker.normal, hub.client, control_engine=hub.worker.control)
    checks = (
        DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="离线通道"),
        DeploymentCheck(kind="archive", role="api", passed=True, code="deployment_archive_verified", detail="离线归档"),
    )
    with ExitStack() as stack:
        executor = stack.enter_context(engineering(hub))
        system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
        stack.callback(system.dispose)
        stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", return_value=checks))
        stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", return_value=checks))
        stack.enter_context(patch.multiple(runtime, WORKER_QUEUES=("autopilot", "control"), MAINTENANCE_SCHEDULES={}))
        stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
        runtime._start_dbos(
            tasks, system, fixture.baseline.installation_id, executor, agents,
            experimental_parallel_models=False,
        )
        yield


def _wait_workflow(hub, workflow_id: str, *, timeout: float = 30.0):
    handle = hub.client.retrieve_workflow(workflow_id)
    deadline = time.monotonic() + timeout
    while (status := handle.get_status().status) in {"ENQUEUED", "PENDING"}:
        assert time.monotonic() < deadline, (workflow_id, status)
        time.sleep(0.1)
    return handle.get_result()


def _wait_autopilot_for_subject(hub, project_id: str, action: str, *, after_count: int = 0, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with hub.api.control.connect() as db:
            rows = db.execute(
                select(autopilot_jobs.c.workflow_id, autopilot_jobs.c.created_at)
                .where(
                    autopilot_jobs.c.project_id == project_id,
                    autopilot_jobs.c.action == action,
                )
                .order_by(autopilot_jobs.c.created_at.asc(), autopilot_jobs.c.dedupe_key.asc())
            ).all()
        if len(rows) > after_count:
            return _wait_workflow(hub, rows[-1].workflow_id, timeout=timeout)
        time.sleep(0.1)
    raise AssertionError(f"等待自动推进任务超时: {action} (after_count={after_count})")


def _record_source_delivery_and_prepare(
    hub,
    project_id: str,
    binding_ids: tuple[str, ...],
    defn,
    *,
    tag: str,
    seed_release,
) -> tuple[str, object, tuple[str, str]]:
    """先用独立命令插入 project_deliveries，再落库关联 Release 并入队 release.prepare_deployments。"""
    delivery_id = "dlv-" + uuid4().hex[:20]
    now = datetime.now(UTC)
    commit_sha = hashlib.sha1(f"commit:{project_id}:{tag}".encode("utf-8")).hexdigest()
    from modules.projects.tables import projects as proj_tbl
    from packages.contracts.projects.sources import make_source_revision_id
    from tests.fixtures.hub import _save_seed_command

    srev_id = make_source_revision_id(seed_release.repository_id, commit_sha, "")

    with UnitOfWork(hub.api.normal) as uow:
        proj_rev = int(uow.connection.scalar(select(proj_tbl.c.revision).where(
            proj_tbl.c.project_id == project_id,
        )))
        dlv_env, _ = _save_seed_command(uow, hub.actor, project_id, "seed-delivery-r1", tag)
        dlv_cmd_id = dlv_env.command_id
        policy_json = DeliveryPolicy(
            target_branch="main",
            auto_deploy=True,
            monitoring="environment",
            default_resources=DEFAULT_QUOTA,
        ).model_dump(mode="json")
        uow.connection.execute(insert(project_deliveries).values(
            delivery_id=delivery_id,
            project_id=project_id,
            command_id=dlv_cmd_id,
            task_id=None,
            origin="source_revision",
            source_id=seed_release.repository_id,
            source_revision_id=srev_id,
            source_commit=commit_sha,
            target_branch="refs/heads/main",
            project_revision=proj_rev,
            binding_ids=list(binding_ids),
            policy_json=policy_json,
            release_id=None,
            created_at=now,
        ))

    rel = _seed_release(
        hub,
        project_id,
        defn,
        tag=tag,
        repository_id=seed_release.repository_id,
        source_revision_id=srev_id,
        source_commit=commit_sha,
        delivery_id=delivery_id,
    )
    with UnitOfWork(hub.api.normal) as uow:
        uow.connection.execute(
            update(project_deliveries)
            .where(project_deliveries.c.delivery_id == delivery_id)
            .values(release_id=rel.release_id)
        )
        wf_id = enqueue_autopilot(
            uow,
            hub.client,
            "release.prepare_deployments",
            rel.release_id,
            dlv_cmd_id,
            f"auto-prepare-deployments-{delivery_id}",
        )
    res = _wait_workflow(hub, wf_id)
    return delivery_id, rel, (res["state"], res["reason_code"])


def run_group6_preauthorized_delivery_and_monitoring_wake(hub, fixture) -> dict:
    project_id = "delivery-preauth-env"
    checks: list[str] = []
    bugs: list[dict] = []
    _create_project(hub, project_id, "阶段5组6自动部署与监测唤醒")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    api, _ = _build_api_client(hub, delivery_app=delivery_app)
    remote_api = TestClient(create_remote_http_app(remote))

    with ExitStack() as stack:
        stack.callback(api.close)
        stack.callback(remote_api.close)
        stack.enter_context(_auto_worker(fixture, hub))

        env1, target1, token1 = _create_target_and_env(hub, delivery_app, remote, project_id, "env1")
        env2, target2, token2 = _create_target_and_env(hub, delivery_app, remote, project_id, "env2")

        # 配置项目默认部署顺序 (env1, env2) + auto_deploy=True + monitoring="environment" + default_resources
        with hub.api.control.connect() as db:
            from modules.projects.tables import projects as proj_tbl
            proj_rev = int(db.scalar(select(proj_tbl.c.revision).where(proj_tbl.c.project_id == project_id)))
        upd_proj = ProjectApplication(hub.api.normal).update_automation(
            hub.actor,
            project_id,
            UpdateProjectAutomationRequest(
                expected_project_revision=proj_rev,
                automation=ProjectAutomationSettings(
                    default_deployment_binding_ids=(env1, env2),
                    delivery_policy=DeliveryPolicy(
                        target_branch="main",
                        auto_deploy=True,
                        monitoring="environment",
                        default_resources=DEFAULT_QUOTA,
                    ),
                ),
            ),
            idempotency_key="g6-proj-auto",
        )
        assert upd_proj.status_code == 200, upd_proj.body

        defn = _make_definition(COMPOSE_G5_G6_AUTO, DESCRIPTOR_G5_G6_AUTO)
        seed_init = _seed_release(hub, project_id, defn, tag="g6-seed-repo")
        repo_id = seed_init.repository_id

        def _set_preauth(binding_id: str, expected_rev: int, scope: EnvironmentScope | None, key: str) -> EnvironmentAuthorization:
            resp = api.post(
                f"/api/projects/{project_id}/environments/{binding_id}/preauthorization",
                json=SetEnvironmentAuthorization(expected_revision=expected_rev, scope=scope).model_dump(mode="json"),
                headers={"Idempotency-Key": key},
            )
            assert resp.status_code == 200, resp.text
            return EnvironmentAuthorization.model_validate(resp.json())

        base_scope = EnvironmentScope(
            source_id=repo_id,
            target_branch="main",
            actions=("deploy",),
            resources=HOST_CAPACITY,
            migration="none",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        grant1 = _set_preauth(env1, 0, base_scope, "g6-preauth-env1-create")
        grant2 = _set_preauth(env2, 0, base_scope, "g6-preauth-env2-create")

        # ---- 6.1 带安全默认参数的交付自动在 env1 建计划并经预授权自动审批 ----
        dlv1, rel_v1, outcome1 = _record_source_delivery_and_prepare(
            hub, project_id, (env1, env2), defn, tag="g6-v1", seed_release=seed_init,
        )
        assert outcome1 == ("waiting_external", "deployment_queued"), outcome1
        deps_v1 = [item for item in delivery_app.list_deployments(hub.actor, project_id).items if item.plan.value.release_id == rel_v1.release_id]
        assert len(deps_v1) == 1
        assert deps_v1[0].plan.value.binding.binding_id == env1
        assert deps_v1[0].approval is not None
        assert deps_v1[0].approval.preauthorization_revision == grant1.revision
        # 等部署登记 workflow 进入待节点领取
        with hub.api.control.connect() as db:
            dep_wf1 = db.scalar(select(workflow_bindings.c.workflow_id).where(
                workflow_bindings.c.business_kind == "deployment",
                workflow_bindings.c.business_id == deps_v1[0].plan.object_id,
            ))
        _wait_workflow(hub, dep_wf1)
        checks.append("safe_defaults_auto_plan_and_preauth_approve_env1_only")

        # ---- 6.2 撤权/缩权预授权时同事务触发停止，后续许可立刻拒发 ----
        poll_e1 = remote.poll(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1))
        assert poll_e1.kind == "deployment" and poll_e1.deployment.operation_id == deps_v1[0].operation_id
        dep_e1 = poll_e1.deployment
        state_e1_0 = EnvironmentState(environment_revision=0)

        pm1 = _issue_step_permit(remote, token1, target1, dep_e1, "artifact_prepare", state_e1_0, [])
        res_ap1 = RemoteStepResult(
            operation_id=dep_e1.operation_id,
            plan_digest=dep_e1.plan_digest,
            step_id="artifact_prepare",
            input_digest=dep_e1.plan.steps[0].input_digest,
            grant_id=pm1.grant.grant_id,
            executor_instance=target1.executor_instance,
            generation=1,
            status="succeeded",
            state=state_e1_0,
            evidence_digest=delivery_digest({"g6": "ap1"}),
            observed_at=datetime.now(UTC),
        )
        remote.report(SecretStr(token1), res_ap1)

        # 撤销 env1 预授权 -> 同事务立即触发 request_stop
        grant1_revoked = _set_preauth(env1, grant1.revision, None, "g6-preauth-env1-revoke")
        with hub.api.control.connect() as db:
            assert cancellation_status(db, dep_e1.operation_id) == "cancel_requested"

        # 后续步骤许可立刻拒发
        try:
            _issue_step_permit(remote, token1, target1, dep_e1, "runtime_input_check", state_e1_0, [res_ap1])
        except TaskBoundaryError as err:
            assert err.code in {"deployment_cancel_requested", "deployment_policy_changed"}, err.code
        else:
            raise AssertionError("撤权后后续步骤许可必须立刻拒发")

        stop_poll_e1 = remote.poll(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1))
        assert stop_poll_e1.kind == "deployment" and stop_poll_e1.code == "stop_requested"

        # 确认停止并 closeout 解锁 env1，再恢复预授权进入下一流程
        remote.stop(
            SecretStr(token1),
            RemoteStopReceipt(
                operation_id=dep_e1.operation_id,
                plan_digest=dep_e1.plan_digest,
                control_revision=2,
                executor_instance=target1.executor_instance,
                generation=1,
                closed_grant_ids=(),
                result_digests={"artifact_prepare": delivery_digest(res_ap1)},
                state=state_e1_0,
                observed_at=datetime.now(UTC),
            ),
        )
        fence_e1 = {
            "operation_id": dep_e1.operation_id,
            "plan_digest": dep_e1.plan_digest,
            "binding_id": env1,
            "target_id": target1.target_id,
            "installation_id": target1.installation_id,
            "executor_instance": target1.executor_instance,
            "generation": 1,
        }
        rcpt_e1 = RemoteCloseoutReceipt(
            scope="first_install_before_runtime",
            environment_revision=1,
            fence_digest=delivery_digest(fence_e1),
            ledger_facts_digest=delivery_digest({"g6": "facts"}),
            physical_evidence_digest=delivery_digest({"g6": "phys"}),
            retained_state_digest=None,
            stopped_before_migration=True,
            closed_grant_ids=(pm1.grant.grant_id,),
            started_step_ids=("artifact_prepare",),
            retained_resources=ResourceVector(disk_bytes=DEFAULT_QUOTA.disk_bytes),
            processes_stopped=True,
            runtime_objects_absent=True,
            observed_at=datetime.now(UTC),
            **fence_e1,
        )
        remote.closeout(SecretStr(token1), rcpt_e1)
        close_e1 = api.post(
            f"/api/projects/{project_id}/deployment-plans/{dep_e1.plan.plan_id}/closeout",
            json=CloseDeploymentRequest(plan_digest=dep_e1.plan_digest, receipt_digest=delivery_digest(rcpt_e1)).model_dump(mode="json"),
            headers={"Idempotency-Key": "g6-closeout-e1"},
        )
        assert close_e1.status_code == 200, close_e1.text
        _send_observation(remote, token1, target1, env1, EnvironmentState(environment_revision=1))
        grant1 = _set_preauth(env1, grant1_revoked.revision, base_scope, "g6-preauth-env1-restore")
        checks.append("revoke_preauth_triggers_stop_in_same_tx_and_denies_next_permit")

        # ---- 6.3 env1 上线确认成功后自动启用监测且 pending_first_sample，此时 env2 尚未开始 ----
        _, rel_v2, outcome2 = _record_source_delivery_and_prepare(
            hub, project_id, (env1, env2), defn, tag="g6-v2", seed_release=seed_init,
        )
        assert outcome2 == ("waiting_external", "deployment_queued"), outcome2
        deps_v2 = [item for item in delivery_app.list_deployments(hub.actor, project_id).items if item.plan.value.release_id == rel_v2.release_id]
        assert len(deps_v2) == 1 and deps_v2[0].plan.value.binding.binding_id == env1
        with hub.api.control.connect() as db:
            dep_wf2 = db.scalar(select(workflow_bindings.c.workflow_id).where(
                workflow_bindings.c.business_kind == "deployment",
                workflow_bindings.c.business_id == deps_v2[0].plan.object_id,
            ))
        _wait_workflow(hub, dep_wf2)

        dep_e1_v2 = remote.poll(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1)).deployment
        assert dep_e1_v2.operation_id == deps_v2[0].operation_id
        _complete_deployment(remote, token1, target1, dep_e1_v2)

        env1_view_v2 = api.get(f"/api/projects/{project_id}/environments/{env1}").json()
        assert env1_view_v2["runtime"]["confirmed_release_id"] == rel_v2.release_id
        mon_v2 = env1_view_v2["monitoring_observation"]
        assert mon_v2 is not None and mon_v2["status"] == "pending_first_sample", mon_v2
        assert len(mon_v2["required_probe_keys"]) >= 1
        assert mon_v2["passed_probe_keys"] == []

        # 确认 env2 此时尚未开始
        env2_plans_v2 = [
            item for item in delivery_app.list_deployments(hub.actor, project_id).items
            if item.plan.value.release_id == rel_v2.release_id and item.plan.value.binding.binding_id == env2
        ]
        assert env2_plans_v2 == []
        checks.append("post_deploy_auto_monitoring_pending_first_sample_holds_env2")

        # ---- 6.4 首轮探针先报失败样本 -> failed 且不推进 env2 ----
        b_e1_v2 = remote.bindings(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1))
        assert len(b_e1_v2.probes) >= 1
        fail_probe_job = b_e1_v2.probes[0]
        fail_at = datetime.now(UTC) + timedelta(seconds=1)
        rep_fail = remote_api.post(
            "/remote/v1/probes/reports",
            json=RemoteProbeReportRequest(
                binding_id=env1,
                executor_instance=target1.executor_instance,
                generation=1,
                observed_at=fail_at,
                probes=(
                    ProbeReport(
                        job=fail_probe_job,
                        observed_at=fail_at,
                        result=ProbeResult(status_code=500, duration_ms=15, passed=False, reason="http_status"),
                    ),
                ),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert rep_fail.status_code == 200 and rep_fail.json()["accepted"] == 1, rep_fail.text

        env1_failed_mon = api.get(f"/api/projects/{project_id}/environments/{env1}").json()["monitoring_observation"]
        assert env1_failed_mon["status"] == "failed", env1_failed_mon
        assert env1_failed_mon["reason_code"] == "monitoring_first_sample_failed"
        assert env1_failed_mon["failed_probe_key"] == fail_probe_job.probe_key

        # 再次推进 rel_v2，验证 env2 仍不会被启动
        with UnitOfWork(hub.api.normal) as uow:
            from modules.releases.tables import releases as rel_tbl
            cmd_v2 = uow.connection.scalar(select(rel_tbl.c.command_id).where(rel_tbl.c.release_id == rel_v2.release_id))
            recheck_wf = enqueue_autopilot(
                uow, hub.client, "release.prepare_deployments", rel_v2.release_id, cmd_v2, "g6-recheck-v2-failed",
            )
        recheck_res = _wait_workflow(hub, recheck_wf)
        assert (recheck_res["state"], recheck_res["reason_code"]) == ("waiting_user", "monitoring_first_sample_failed"), recheck_res
        env2_plans_after_fail = [
            item for item in delivery_app.list_deployments(hub.actor, project_id).items
            if item.plan.value.release_id == rel_v2.release_id and item.plan.value.binding.binding_id == env2
        ]
        assert env2_plans_after_fail == []
        checks.append("first_sample_failed_blocks_env2")

        # ---- 新确认流程（rel_v3）上报全部 passed=True 的首轮有效样本 -> passed 并同事务唤醒推进 env2 ----
        # 刷新 env1 / env2 的新鲜观测并把旧探针的 received_at 拨前一个周期，确保新确认后立即到期可采
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_samples).values(
                    observed_at=func.clock_timestamp() - timedelta(seconds=120),
                    received_at=func.clock_timestamp() - timedelta(seconds=120),
                )
            )
            uow.connection.execute(
                update(probe_schedules).values(
                    next_scheduled_at=func.clock_timestamp() - timedelta(seconds=120),
                    inflight_sequence=None,
                    inflight_scheduled_at=None,
                    inflight_expires_at=None,
                )
            )
        _send_observation(remote, token2, target2, env2, EnvironmentState(environment_revision=0))

        _, rel_v3, outcome3 = _record_source_delivery_and_prepare(
            hub, project_id, (env1, env2), defn, tag="g6-v3", seed_release=seed_init,
        )
        assert outcome3 == ("waiting_external", "deployment_queued"), outcome3
        deps_v3 = [item for item in delivery_app.list_deployments(hub.actor, project_id).items if item.plan.value.release_id == rel_v3.release_id]
        assert len(deps_v3) == 1 and deps_v3[0].plan.value.binding.binding_id == env1
        with hub.api.control.connect() as db:
            dep_wf3 = db.scalar(select(workflow_bindings.c.workflow_id).where(
                workflow_bindings.c.business_kind == "deployment",
                workflow_bindings.c.business_id == deps_v3[0].plan.object_id,
            ))
        _wait_workflow(hub, dep_wf3)

        dep_e1_v3 = remote.poll(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1)).deployment
        assert dep_e1_v3.operation_id == deps_v3[0].operation_id
        _complete_deployment(remote, token1, target1, dep_e1_v3)

        mon_v3_pending = api.get(f"/api/projects/{project_id}/environments/{env1}").json()["monitoring_observation"]
        assert mon_v3_pending["status"] == "pending_first_sample", mon_v3_pending

        # 记录当前 release.prepare_deployments 的 autopilot_jobs 数量，准备核对同事务唤醒
        with hub.api.control.connect() as db:
            before_jobs_count = len(db.scalars(select(autopilot_jobs.c.workflow_id).where(
                autopilot_jobs.c.project_id == project_id,
                autopilot_jobs.c.action == "release.prepare_deployments",
            )).all())

        # 确保 env2 观测新鲜，以便被唤醒后立即为 env2 建计划并预授权自动审批
        _send_observation(remote, token2, target2, env2, EnvironmentState(environment_revision=0))

        b_e1_v3 = remote.bindings(SecretStr(token1), RemotePoll(executor_instance=target1.executor_instance, generation=1))
        required_keys = set(mon_v3_pending["required_probe_keys"])
        due_for_v3 = [job for job in b_e1_v3.probes if job.probe_key in required_keys]
        assert {job.probe_key for job in due_for_v3} == required_keys, (due_for_v3, required_keys)

        pass_at = datetime.now(UTC) + timedelta(seconds=1)
        rep_pass = remote_api.post(
            "/remote/v1/probes/reports",
            json=RemoteProbeReportRequest(
                binding_id=env1,
                executor_instance=target1.executor_instance,
                generation=1,
                observed_at=pass_at,
                probes=tuple(
                    ProbeReport(
                        job=job,
                        observed_at=pass_at,
                        result=ProbeResult(status_code=200, duration_ms=4, passed=True, reason="ok"),
                    )
                    for job in due_for_v3
                ),
            ).model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert rep_pass.status_code == 200 and rep_pass.json()["accepted"] == len(due_for_v3), rep_pass.text

        mon_v3_passed = api.get(f"/api/projects/{project_id}/environments/{env1}").json()["monitoring_observation"]
        assert mon_v3_passed["status"] == "passed", mon_v3_passed
        assert mon_v3_passed["passed_at"] is not None
        assert set(mon_v3_passed["passed_probe_keys"]) == required_keys

        # 等待同事务唤醒的 autopilot_job 执行完成，验证 env2 已自动建计划并经预授权审批
        wake_res = _wait_autopilot_for_subject(
            hub, project_id, "release.prepare_deployments", after_count=before_jobs_count,
        )
        assert (wake_res["state"], wake_res["reason_code"]) == ("waiting_external", "deployment_queued"), wake_res

        env2_deps = [
            item for item in delivery_app.list_deployments(hub.actor, project_id).items
            if item.plan.value.release_id == rel_v3.release_id and item.plan.value.binding.binding_id == env2
        ]
        assert len(env2_deps) == 1, env2_deps
        assert env2_deps[0].approval is not None
        assert env2_deps[0].approval.preauthorization_revision == grant2.revision
        poll_e2 = remote.poll(SecretStr(token2), RemotePoll(executor_instance=target2.executor_instance, generation=1))
        assert poll_e2.kind == "deployment" and poll_e2.deployment.operation_id == env2_deps[0].operation_id
        checks.append("first_sample_passed_wakes_and_advances_env2")

    return {"group": "preauthorized_delivery_and_monitoring_wake", "ok": not bugs, "checks": checks, "bugs": bugs}


# ==============================================================================
# 主入口：依次运行全部 6 组并输出 JSON 汇总
# ==============================================================================


def main() -> int:
    started = time.monotonic()
    groups_spec = (
        ("runtime_versions_and_secrets", run_group1_runtime_versions_and_secrets),
        ("rollback_and_migration_guards", run_group2_rollback_and_migration_guards),
        ("unissued_cancel_and_bundle_inputs", run_group3_unissued_cancel_and_bundle_inputs),
        ("maintenance_restarts_and_backups", run_group4_maintenance_restarts_and_backups),
        ("remote_channel_and_emergency_gate", run_group5_remote_channel_and_emergency_gate),
        ("preauthorized_delivery_and_monitoring_wake", run_group6_preauthorized_delivery_and_monitoring_wake),
    )
    results: list[dict] = []
    all_bugs: list[dict] = []

    with TemporaryDirectory(prefix="ch-delivery-lifecycle-") as root:
        root_path = Path(root)
        key_file = _create_delivery_secret_key_file(root_path)
        env_patch = {
            "CLOUDHELM_STATE_ROOT": str(root_path / "state"),
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(key_file),
        }
        with patch.dict(os.environ, env_patch):
            with isolated_hub() as source, services(*source) as hub:
                fixture = source[0]
                for name, runner in groups_spec:
                    t0 = time.monotonic()
                    try:
                        res = runner(hub, fixture)
                        res["elapsed_s"] = round(time.monotonic() - t0, 3)
                        if res.get("bugs"):
                            all_bugs.extend(res["bugs"])
                        results.append(res)
                    except Exception as exc:
                        results.append({
                            "group": name,
                            "ok": False,
                            "elapsed_s": round(time.monotonic() - t0, 3),
                            "error": f"{type(exc).__name__}: {exc}",
                            "traceback": traceback.format_exc(),
                        })

    summary = {
        "suite": "environment_deployment_lifecycle",
        "ok": all(item["ok"] for item in results),
        "total_groups": len(results),
        "passed_groups": sum(1 for item in results if item["ok"]),
        "failed_groups": sum(1 for item in results if not item["ok"]),
        "elapsed_s": round(time.monotonic() - started, 3),
        "groups": results,
        "bugs_found": all_bugs,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
