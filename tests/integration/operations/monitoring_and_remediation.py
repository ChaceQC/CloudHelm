"""持续监控、故障告警、独立处置账本与自动修复边界端到端集成测试套件。

在真实隔离临时 PostgreSQL + 真实 cloudhelm_api / cloudhelm_worker 分权角色 + 真实 FastAPI Hub API /
RemoteApplication + 真实托管 Git 裸仓库 + 真实 DBOS 队列与可控测试时钟上，端到端验证 5 组核心场景：
1. 组 1（秒级采样与执行隔离）：15s/60s/90s 秒级采样与阈值/恢复窗口、缺口留痕断链、同序号幂等去重、试跑隔离、
   停用停调、执行器更换断链、采样器错误留痕不造假样本、慢探针阻塞隔离、Worker 重启续算与节点失联区分。
2. 组 2（故障分组、复发与恢复窗口）：observing 复发留原单（regressed 不重发 opened）、resolved 未关闭复发新建单与
   previous_id 链、多服务独立 group_key、incident_live_source 与 current_runtime 拆开且升级不篡改历史、
   重启/部署成功不直接关单、观测过期暂停恢复判断、无业务探针环境 has_business_probes=False 与 recovery_note。
3. 组 3（告警通知、回查与确认解耦）：失败重试送达与 attempts_log、ack_timeout 升级、人工确认停止升级但与业务恢复解耦、
   恢复后停发旧告警并送出 resolved、冷却与静默重算且不受旧单确认抑制、超时/响应丢失事务外落态 unknown、
   回查 delivered/not_found/不支持转 manual_required 及 3 种人工核对处置。
4. 组 4（独立处置账本、修复与回合并）：真实 Git 仓库线上版本 A（task_id=None）与主线版本 B、多轮只读调查留痕、重启、
   无原任务版本 A 修复与同幂等键重放/新幂等键补充修复、混合版本按 target_services 定位与越界拒绝、
   统一处置账本实时状态、多修复任务优先排队与应急预算、撤权/现场变更拒绝、回合并单独留痕不污染修复分支。
5. 组 5（自动处置与安全边界）：自动重启恢复与 auto_close_resolved_incidents、安全历史版本自动回滚与迁移风险/
   配置缺项/数据恢复/本机应急边界、自动修复重上与 covers_plan 防越权、监测断连/冲突拦截/返工上限/
   预算耗尽/费用未知停手告警，以及模型不可用时采样、告警和授权维护照常可用。
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
import hmac
from importlib import import_module
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as agent_runtime_mod
from modules.agent_runtime.billing import RuntimeBilling
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.orchestration.development_rework import _resolve_rework_budget
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_task
from modules.tasks.tables import tasks
from modules.delivery.deployment_application import DeliveryApplication
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.emergency_store import RecordedMaintenance
from modules.delivery.preauthorization import covers_plan, current_authorization, environment_authorization
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.orchestration.remote_http import create_app as create_remote_http_app
from modules.delivery.target_facts import (
    collect_target_observation,
    collect_target_registration,
    register_observation,
    register_target,
)
from modules.identity.actors import AuthoritativeResource, _authenticated_actor, actor_for_command
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.authorization import authorize_current
from modules.maintenance.application import poll_maintenance_work
from modules.maintenance.restarts import approve_restart, create_restart
from modules.maintenance.tables import environment_restarts, environment_restores
from modules.operations import notifications as ops_notifications
from modules.operations.application import (
    create_notification_channel,
    remove_probe_policy,
    respond as incident_respond,
    save_policy,
)
from modules.orchestration.operations_handlers import register_operations_autopilot_handlers
from modules.operations.backmerge import BackmergeSource, create_backmerge
from modules.operations.http_probe import ProbeSamplerError
from modules.operations.incidents import evaluate as evaluate_incidents
from modules.operations.remediation import (
    enqueue_auto_remediation,
    on_repair_rework_limit_reached_in_uow,
    record_rework_attempt_in_uow,
)
from modules.operations.response_tables import incident_remediation_states, incident_responses
from modules.operations.sampling import (
    claim_due_external_probe_batches,
    next_remote_probes,
    probe_entries,
    record_external,
    record_remote_probes,
)
from modules.operations.tables import (
    incidents,
    notification_attempts,
    notification_outbox,
    probe_policies,
    probe_samples,
    probe_schedules,
)
from modules.operations.workflows import run_external_probe, run_external_probe_batch
from modules.projects.commands import ProjectApplication
from modules.projects.tables import project_deliveries, projects
from modules.repositories.commands import RepositoryApplication
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from modules.common.git_objects import GitObjectStore, managed_repository_slot
from modules.repositories.git_url_import import ExternalGitSourceImporter
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    TimeMapping,
)
from packages.contracts.deployments.preauthorization import (
    EnvironmentScope,
    SetEnvironmentAuthorization,
)
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import (
    EnvironmentBinding,
    EnvironmentState,
    ObservedService,
    TargetObservation,
    TargetRegistration,
)
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CreateEnvironmentRequest,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.maintenance.emergency import (
    EmergencyReceipt,
    EmergencyReport,
    MaintenanceGate,
    MaintenanceHandback,
    RecoveryPlan,
)
from packages.contracts.maintenance.restart import (
    RestartApproval,
    RestartPermitRequest,
    RestartRequest,
    RestartResult,
)
from packages.contracts.nodes.remote_channel import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermit,
    RemotePermitRequest,
    RemotePoll,
    RemoteProbeReportRequest,
    RemoteStepResult,
)
from packages.contracts.operations.incidents import (
    CreateNotificationChannelRequest,
    IncidentAction,
    NotificationSettings,
)
from packages.contracts.operations.probes import ProbeReport, ProbeResult, ProbeSettings
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.projects.sources import FetchGitSourceRequest, ImportGitSourceRequest
from tests.fixtures.agent_mock import _sse_tool_call
from tests.fixtures.hub import isolated_hub, seed_release_in_uow, services
from tests.fixtures.workspace import engineering

API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
DEFINITION_MOD = import_module("modules.builds.definition")
REMOTE_PROBES_MOD = import_module("services.remote-agent.probes")
ENG_REGISTRY_MOD = import_module("modules.execution.engineering_registry")

DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=64)
HOST_CAPACITY = ResourceVector(memory_mib=4096, cpu_millicores=8000, disk_bytes=16 * 1024**3, pids=1024)
SAMPLE_DOCKERFILE = "FROM scratch\nCOPY app.py /app/app.py\n"

# ==============================================================================
# 样本 Compose 与项目描述符
# ==============================================================================

COMPOSE_APP_WORKER = """\
name: ops-dual-app
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19101:8080"
    environment:
      APP_MODE: "${APP_MODE:-standard}"
    user: "10001:10001"
  worker:
    build:
      context: .
      dockerfile: Dockerfile
    environment:
      WORKER_MODE: "${WORKER_MODE:-normal}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_APP_WORKER = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

COMPOSE_WITH_DB_MIGRATION = """\
name: ops-db-app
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
      - "127.0.0.1:19201:8080"
    environment:
      DATABASE_URL: "${APP_DB_URL}"
      API_FLAG: "${API_FLAG:-v1}"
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
      services: ["api"]
      kind: env
      target: environment.DATABASE_URL
      purpose: "数据库连接串"
"""

COMPOSE_WITH_OLD_REQUIRED_SECRET = """\
name: ops-secret-v1
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19301:8080"
    environment:
      LEGACY_SECRET: "${LEGACY_SECRET}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    LEGACY_SECRET:
      services: ["api"]
      kind: env
      target: environment.LEGACY_SECRET
      purpose: "V1 必填密钥"
"""

COMPOSE_WITHOUT_OLD_SECRET = """\
name: ops-secret-v2
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19301:8080"
    environment:
      API_MODE: "${API_MODE:-v2}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_WITH_DB_MIGRATION = {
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

MIGRATION_0001 = 'revision = "0001"\ndown_revision = None\n'
MIGRATION_0002 = 'revision = "0002"\ndown_revision = "0001"\n'

# ==============================================================================
# 通用辅助与夹具
# ==============================================================================


def _noop_enqueuer(*_args, **_kwargs):
    return None


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _create_secret_key_file(directory: Path, name: str) -> Path:
    path = directory / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(secrets.token_hex(32).encode("ascii"))
    return path


def _db_now(engine) -> datetime:
    with engine.connect() as conn:
        return conn.scalar(select(func.clock_timestamp())).astimezone(UTC)


@contextmanager
def _maint_uow(fixture):
    engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        with UnitOfWork(engine) as uow:
            yield uow
    finally:
        engine.dispose()


def _fake_inspect_delivery(manifest, *_args, **_kwargs):
    return (
        DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="ok"),
        *(
            DeploymentCheck(
                kind="archive",
                role=art.role,
                passed=True,
                code="deployment_archive_verified",
                detail="ok",
            )
            for art in manifest.artifacts
        ),
    )


@contextmanager
def _offline_delivery_patches():
    with ExitStack() as stack:
        stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=_fake_inspect_delivery))
        stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=_fake_inspect_delivery))
        stack.enter_context(patch("modules.delivery.rollback.inspect_delivery", side_effect=_fake_inspect_delivery))
        yield


def _make_definition(
    compose_source: str,
    descriptor: dict,
    *,
    app_py: str = "VERSION = 'v1'\n",
    migrations: dict[str, str] | None = None,
    platform: str = "linux/amd64",
):
    files: dict[str, bytes] = {
        "compose.yaml": compose_source.encode("utf-8"),
        "cloudhelm.project.json": json.dumps(descriptor, ensure_ascii=False, indent=2).encode("utf-8"),
        "Dockerfile": SAMPLE_DOCKERFILE.encode("utf-8"),
        "app.py": app_py.encode("utf-8"),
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
):
    salt = seed_salt or tag
    artifacts_spec = []
    for role in sorted(definition.output_roles):
        rs = (role_salts or {}).get(role, f"{salt}:{role}")
        arch = _sha256_text(f"arch:{project_id}:{rs}")
        man = _sha256_text(f"man:{project_id}:{rs}")
        cfg = _sha256_text(f"cfg:{project_id}:{rs}")
        artifacts_spec.append((role, arch, man, cfg))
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
        )


def _create_project(hub, project_id: str, name: str, *, automation: ProjectAutomationSettings | None = None):
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name, automation=automation),
        idempotency_key=f"create-proj-{project_id}",
    )
    assert res.status_code == 201, res.body
    return res.body.project


def _configure_offline_model(hub, project_id: str, *, config_id: str = "ops-offline", disabled: bool = False):
    config = UpsertModelConfigRequest(
        config_id=config_id,
        display_name="运维测试离线模型",
        auth_mode="none",
        api_protocol="openai_chat_completions",
        base_url="https://offline.invalid/v1",
        default_model_name="offline",
        set_as_default=not disabled,
        enabled=not disabled,
        models=(
            {
                "model_id": "offline",
                "pricing": {
                    "basis": "custom",
                    "currency": "USD",
                    "token_unit": 1000,
                    "short": {"input_rate": "0.01", "output_rate": "0.01"},
                },
            },
        ),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=project_id, idempotency_key=f"model-{project_id}-{config_id}",
    )
    assert code == 201, saved.code
    return saved


def _build_api_client(hub, *, delivery_app: DeliveryApplication, engineering_registration=None):
    app = import_module("services.hub-api.app").create_app()
    auth = import_module("services.hub-api.auth")
    hub.agents.engineering_registration = engineering_registration
    app.state.runtime = SimpleNamespace(
        pools=hub.api,
        client=hub.client,
        projects=ProjectApplication(hub.api.normal),
        tasks=hub.tasks,
        delivery=delivery_app,
        agents=hub.agents,
        preview_environments=SimpleNamespace(
            installation=SimpleNamespace(management_origin="http://testserver", preview_domain="preview.invalid"),
        ),
        sync_epoch="operations-sync-epoch",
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
    generation: int = 1,
) -> tuple[str, TargetRegistration, str]:
    suffix = f"{project_id}-{env_name}"
    target = TargetRegistration(
        physical_host_id=f"host-{suffix}",
        target_id=f"target-{suffix}",
        installation_id=f"inst-{suffix}-{secrets.token_hex(6)}",
        executor_instance=f"exec-{suffix}",
        generation=generation,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=HOST_CAPACITY,
        emergency_enabled=emergency_enabled,
    )
    hub.register_target_hosts(target)
    token = "chra1_" + secrets.token_urlsafe(32)
    with UnitOfWork(hub.api.normal) as uow:
        register_target(
            uow,
            project_id,
            collect_target_registration(SimpleNamespace(read_registration=lambda: target)),
            allow_api_bootstrap=True,
        )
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
        observed_at=observed_at or (_db_now(remote.engine) - timedelta(milliseconds=50)),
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
    service_states: dict[str, str] | None = None,
) -> EnvironmentState:
    plan = deployment.plan
    su = plan.step_inputs["service_update"]
    hv = plan.step_inputs["health_verify"]
    init_services = set(hv.get("init_services") or ())
    downtime = set(su.get("downtime_services") or ())
    prev_services = dict(plan.expected_state.services)
    new_services: dict[str, ObservedService] = {}
    svc_cfg_digests = su.get("service_config_digests") or {}
    for role, svc_spec in plan.normalized_spec.services.items():
        manifest_digest = svc_spec.image.partition("@")[2]
        loaded_id = su["expected_loaded_image_ids"][role]
        cfg_digest = su["expected_config_digests"][role]
        svc_cfg_digest = svc_cfg_digests.get(role)
        state_val = (service_states or {}).get(role, "completed" if role in init_services else "running")
        if role not in downtime and role in prev_services:
            prev = prev_services[role]
            new_services[role] = prev.model_copy(update={"state": state_val})
        else:
            new_services[role] = ObservedService(
                state=state_val,
                docker_identity_kind=plan.docker_identity_kind,
                loaded_image_id=loaded_id,
                manifest_digest=manifest_digest,
                config_digest=cfg_digest,
                operation_id=deployment.operation_id,
                release_id=plan.release_id,
                config_revision_id=plan.configuration.configuration.config_revision_id,
                service_config_digest=svc_cfg_digest,
            )
    resolved_db_rev = database_revision if database_revision is not None else hv.get("database_revision")
    return EnvironmentState(
        environment_revision=environment_revision,
        release_id=plan.release_id,
        config_revision_id=plan.configuration.configuration.config_revision_id,
        database_revision=resolved_db_rev,
        services=new_services,
    )


def _complete_deployment(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    deployment,
    *,
    observed_at: datetime | None = None,
) -> EnvironmentState:
    plan = deployment.plan
    cur_state = plan.expected_state
    predecessors: list[RemoteStepResult] = []
    target_rev = plan.expected_state.environment_revision + 1
    health_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    ts = observed_at or datetime.now(UTC)

    for step in plan.steps:
        permit = _issue_step_permit(remote, token, target, deployment, step.step_id, cur_state, predecessors)
        assert permit.grant is not None, (step.step_id, permit)
        next_state = cur_state
        extra: dict = {}
        if step.kind == "database_prepare":
            prep = plan.step_inputs["database_prepare"]
            db_role = prep["database_service"]
            if prep["mode"] == "init":
                upd = plan.step_inputs["service_update"]
                manifest_digest = plan.normalized_spec.services[db_role].image.partition("@")[2]
                svcs = dict(cur_state.services)
                svcs[db_role] = ObservedService(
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
                next_state = cur_state.model_copy(update={"services": svcs})
        elif step.kind == "database_migrate":
            target_db = plan.step_inputs["database_migrate"]["target_database_revision"]
            next_state = cur_state.model_copy(update={"database_revision": target_db})
            extra = {
                "database_operation_id": deployment.operation_id,
                "database_input_digest": step.input_digest,
                "database_postchecks": ("alembic_current_matches",),
            }
        elif step.kind == "service_update":
            next_state = _build_post_deploy_state(
                deployment, environment_revision=target_rev, database_revision=health_db_rev,
            )
        elif step.kind == "health_verify":
            next_state = _build_post_deploy_state(
                deployment, environment_revision=target_rev, database_revision=health_db_rev,
            )
            extra = {
                "health_started_at": ts - timedelta(seconds=35),
                "health_finished_at": ts,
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
            observed_at=ts,
            **extra,
        )
        remote.report(SecretStr(token), res)
        predecessors.append(res)
        cur_state = next_state
    _send_observation(remote, token, target, plan.binding.binding_id, cur_state, observed_at=ts)
    return cur_state


def _deploy_release(
    api: TestClient,
    remote: RemoteApplication,
    project_id: str,
    binding_id: str,
    target: TargetRegistration,
    token: str,
    release_id: str,
    *,
    key: str,
    parameters: dict | None = None,
    secret_refs: dict | None = None,
    resources: ResourceVector = DEFAULT_QUOTA,
    observed_at: datetime | None = None,
) -> tuple[str, str, EnvironmentState]:
    body: dict[str, object] = {
        "release_id": release_id,
        "resources": resources.model_dump(mode="json"),
    }
    if parameters is not None:
        body["parameters"] = parameters
    if secret_refs is not None:
        body["secret_refs"] = secret_refs
    prep = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/prepare-deployment",
        json=body,
        headers={"Idempotency-Key": f"prep-{key}"},
    )
    assert prep.status_code == 201, (prep.status_code, prep.text)
    plan_id = prep.json()["plan_id"]
    plan_digest = prep.json()["plan_digest"]
    appr = api.post(
        f"/api/projects/{project_id}/deployment-plans/{plan_id}/approvals",
        json=ApproveDeploymentPlanRequest(plan_digest=plan_digest).model_dump(mode="json"),
        headers={"Idempotency-Key": f"appr-{key}"},
    )
    assert appr.status_code == 200, (appr.status_code, appr.text)
    polled = remote.poll(
        SecretStr(token),
        RemotePoll(executor_instance=target.executor_instance, generation=target.generation),
    )
    assert polled.kind == "deployment" and polled.deployment is not None, polled
    state = _complete_deployment(remote, token, target, polled.deployment, observed_at=observed_at)
    return plan_id, polled.deployment.operation_id, state


def _execute_restart_via_remote(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    restart_job,
    live_state: EnvironmentState,
    *,
    status: str = "succeeded",
    observed_at: datetime | None = None,
):
    binding_id = restart_job.plan.binding.binding_id
    _send_observation(remote, token, target, binding_id, live_state, observed_at=observed_at)
    mapping = _make_time_mapping(remote, token, target)
    c_digest = _sha256_text(f"container:{restart_job.operation_id}")
    before_digest = _sha256_text(f"before:{restart_job.operation_id}")
    after_digest = _sha256_text(f"after:{restart_job.operation_id}")
    permit = remote.restart_permit(
        SecretStr(token),
        RestartPermitRequest(
            operation_id=restart_job.operation_id,
            plan_digest=restart_job.plan_digest,
            mapping=mapping,
            actual_state_digest=delivery_digest(live_state),
            container_digest=c_digest,
            before_digest=before_digest,
        ),
    )
    assert permit.grant is not None, permit
    res = RestartResult(
        operation_id=restart_job.operation_id,
        plan_digest=restart_job.plan_digest,
        grant_id=permit.grant.grant_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        status=status,
        observed_at=observed_at or (_db_now(remote.engine) - timedelta(milliseconds=50)),
        container_digest=c_digest,
        before_digest=before_digest,
        after_digest=after_digest if status == "succeeded" else None,
        loaded_image_ids=restart_job.plan.loaded_image_ids,
    )
    return remote.restart_result(SecretStr(token), res)


def _create_webhook_channel(
    api: TestClient,
    project_id: str,
    binding_id: str,
    *,
    name: str = "阶段6测试Webhook",
    url: str = "http://127.0.0.1:19999/hooks",
    secret: str | None = "ops_suite-webhook-secret-token",
    signing_mode: str = "hmac_sha256",
    max_retries: int = 2,
    enabled: bool = True,
) -> str:
    payload: dict[str, object] = {
        "name": name,
        "channel_type": "webhook",
        "target_url": url,
        "allow_private_network": True,
        "signing_mode": signing_mode if secret else "none",
        "timeout_seconds": 5,
        "max_retries": max_retries,
        "enabled": enabled,
    }
    if secret:
        payload["secret"] = secret
    resp = api.post(f"/api/projects/{project_id}/environments/{binding_id}/notification-channels", json=payload)
    assert resp.status_code == 201, (resp.status_code, resp.text)
    return resp.json()["channel_id"]


def _save_notification_policy(
    api: TestClient,
    project_id: str,
    binding_id: str,
    *,
    channel_ids: tuple[str, ...],
    key: str,
    recipient_id: str = "oncall-primary",
    backup_id: str = "oncall-backup",
    delivery_seconds: int = 300,
    ack_seconds: int = 120,
    retry_seconds: int = 60,
    cooldown_seconds: int = 0,
    silence_until: datetime | None = None,
) -> dict:
    body = NotificationSettings(
        recipient_id=recipient_id,
        backup_id=backup_id,
        delivery_seconds=delivery_seconds,
        ack_seconds=ack_seconds,
        retry_seconds=retry_seconds,
        cooldown_seconds=cooldown_seconds,
        silence_until=silence_until,
        channel_ids=channel_ids,
    ).model_dump(mode="json")
    resp = api.post(
        f"/api/projects/{project_id}/environments/{binding_id}/notification-policy",
        json=body,
        headers={"Idempotency-Key": key},
    )
    assert resp.status_code == 201, (resp.status_code, resp.text)
    return resp.json()


def _set_preauth(
    hub,
    project_id: str,
    binding_id: str,
    *,
    expected_revision: int,
    source_id: str,
    actions: tuple[str, ...],
    configuration_plan_id: str | None = None,
    target_branch: str = "refs/heads/main",
    migration: str = "none",
    key: str,
):
    scope = EnvironmentScope(
        source_id=source_id,
        target_branch=target_branch,
        actions=actions,
        configuration_plan_id=configuration_plan_id,
        resources=DEFAULT_QUOTA,
        migration=migration,
        expires_at=datetime.now(UTC) + timedelta(hours=2),
    )
    return environment_authorization(
        hub.api.normal,
        hub.actor,
        project_id,
        binding_id,
        SetEnvironmentAuthorization(expected_revision=expected_revision, scope=scope),
        key,
    )


def _import_local_git_repo(hub, project_id: str, repo_dir: Path, *, git_ref: str = "main", key: str):
    with hub.api.control.connect() as db:
        proj_rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id))
    repo_app_api = RepositoryApplication(hub.api.normal, hub.api.control)
    imp = repo_app_api.import_git_repository(
        hub.actor,
        project_id,
        ImportGitSourceRequest(
            expected_project_revision=proj_rev,
            repository_url=f"https://example.invalid/{project_id}.git",
            git_ref=git_ref,
        ),
        idempotency_key=key,
    )
    assert imp.status_code == 202, imp.body
    repo_app_worker = RepositoryApplication(hub.worker.normal, hub.worker.control)
    with closing(ExternalGitSourceImporter(hub.directory / "git", repo_app_worker.resolve_import_operation)) as importer:
        def _local_git(args, *, cwd):
            if args and args[0] == "fetch":
                args = list(args)
                args[-2] = str(repo_dir)
            return subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", umask=0o077)

        with patch.object(importer, "_run_git", _local_git):
            assert importer.import_repository(imp.body.operation_id).state == "published"
        return repo_app_worker.finish_import(imp.body.operation_id, importer)


def _fetch_local_git_repo(hub, project_id: str, repository_id: str, repo_dir: Path, *, git_ref: str = "main", key: str):
    with hub.api.control.connect() as db:
        proj_rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id))
    repo_app_api = RepositoryApplication(hub.api.normal, hub.api.control)
    fetched = repo_app_api.fetch_git_repository(
        hub.actor,
        project_id,
        repository_id,
        FetchGitSourceRequest(expected_project_revision=proj_rev, git_ref=git_ref),
        idempotency_key=key,
    )
    assert fetched.status_code == 202, fetched.body
    repo_app_worker = RepositoryApplication(hub.worker.normal, hub.worker.control)
    with closing(ExternalGitSourceImporter(hub.directory / "git", repo_app_worker.resolve_import_operation)) as importer:
        def _local_git(args, *, cwd):
            if args and args[0] == "fetch":
                args = list(args)
                args[-2] = str(repo_dir)
            return subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", umask=0o077)

        with patch.object(importer, "_run_git", _local_git):
            assert importer.import_repository(fetched.body.operation_id).state == "published"
        return repo_app_worker.finish_import(fetched.body.operation_id, importer)


def _git_cmd(repo_dir: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-c", "user.name=CloudHelm Test", "-c", "user.email=test@cloudhelm.invalid", *args],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return res.stdout.strip()


def _probe_ok() -> ProbeResult:
    return ProbeResult(status_code=200, duration_ms=12, passed=True, reason="ok")


def _build_emergency_events(
    *,
    maintenance_id: str,
    target: TargetRegistration,
    binding_id: str,
    original_operation_id: str,
    recovery_operation_id: str,
    before_state: EnvironmentState,
    after_state: EnvironmentState,
    now: datetime | None = None,
) -> tuple[RecordedMaintenance, EmergencyReceipt]:
    observed = now or datetime.now(UTC)
    original_plan_digest = delivery_digest(["orig-plan", maintenance_id, original_operation_id])
    gate = MaintenanceGate(
        maintenance_id=maintenance_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        profile_id="em-prof-1",
        profile_revision=1,
        local_admin_identity="local-admin",
        resource_scope=(binding_id, target.installation_id),
        original_operation_id=original_operation_id,
        recovery_operation_id=recovery_operation_id,
    )
    plan = RecoveryPlan(
        action="controlled_restart",
        service="api",
        maintenance_id=maintenance_id,
        binding_id=binding_id,
        original_operation_id=original_operation_id,
        original_plan_digest=original_plan_digest,
        recovery_operation_id=recovery_operation_id,
        before=before_state,
        expires_at=observed + timedelta(minutes=15),
    )
    report = EmergencyReport(
        gate=gate,
        target_id=target.target_id,
        generation=target.generation,
        original_plan_digest=original_plan_digest,
        original_status="stopped",
        plan=plan,
        plan_digest=delivery_digest(plan),
        outcome="succeeded",
        state=after_state,
        observed_at=observed,
    )
    recorded = RecordedMaintenance(report=report, hub_incarnation="inc-ops_suite-test")
    digest = delivery_digest(report)
    handback = MaintenanceHandback(
        maintenance_id=maintenance_id,
        recovery_result_digest=digest,
        resource_scope=gate.resource_scope,
        expected_generation=target.generation + 1,
        current_hub_incarnation="inc-ops_suite-test",
        local_admin_confirmation_ref=EngineeringRef(
            kind="approval",
            object_id="local-" + maintenance_id,
            revision="1",
            authority="local-admin",
            digest=digest,
            digest_algorithm="sha256",
        ),
        hub_confirmation_ref=EngineeringRef(
            kind="approval",
            object_id="hub-" + maintenance_id,
            revision="1",
            authority="owner",
            digest=digest,
            digest_algorithm="sha256",
        ),
        reconciliation_ref=EngineeringRef(
            kind="evidence",
            object_id="ev-" + maintenance_id,
            revision="1",
            digest=digest,
            digest_algorithm="sha256",
        ),
        unknown_conflicts=0,
    )
    receipt = EmergencyReceipt(
        handback=handback,
        environment_revision=after_state.environment_revision,
        unlocked_at=observed,
    )
    return recorded, receipt


def _probe_fail(status_code: int = 500, reason: str = "http_status") -> ProbeResult:
    return ProbeResult(
        status_code=status_code if reason == "http_status" else None,
        duration_ms=25,
        passed=False,
        reason=reason,
    )


def _run_external_step(hub, binding_id: str, probe_key: str, now: datetime, result: ProbeResult, *, client=None):
    with UnitOfWork(hub.worker.normal) as uow:
        batches = claim_due_external_probe_batches(uow.connection, now)
    matched = [job for bid, jobs in batches if bid == binding_id for job in jobs if job.probe_key == probe_key]
    assert len(matched) == 1, f"expected 1 job for {probe_key} at {now}, got {batches}"
    job = matched[0]
    with UnitOfWork(hub.worker.normal) as uow:
        ok = record_external(
            uow.connection,
            ProbeReport(job=job, observed_at=now, result=result),
            client=client,
            now=now,
            evaluate_after=True,
        )
    return job, ok


def _sync_obs_at(remote, token, target, binding_id, state, now: datetime):
    db_now = _db_now(remote.engine)
    if -0.2 <= (db_now - now).total_seconds() < 55.0:
        return _send_observation(remote, token, target, binding_id, state, observed_at=now)
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:20],
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=True,
        state=state,
        observed_at=now,
    )
    with UnitOfWork(remote.engine) as uow:
        project_id = uow.connection.scalar(
            select(environment_bindings.c.project_id).where(environment_bindings.c.binding_id == binding_id)
        )
        register_observation(
            uow,
            project_id,
            collect_target_observation(SimpleNamespace(read_observation=lambda _b: obs), obs),
            received_at=now,
            client=None,
        )
    return obs


# ==============================================================================
# 组 1（秒级采样与执行隔离）：统一采样精度、缺口留痕与队列隔离
# ==============================================================================


def run_group1_probe_sampling_and_isolation(hub, fixture) -> dict:
    checks: list[str] = []
    project_id = "ops01-sampling"
    _create_project(hub, project_id, "采样精度与隔离验证")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)

    with _offline_delivery_patches(), closing(_build_api_client(hub, delivery_app=delivery_app)[0]) as api:
        defn = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER)
        rel_a = _seed_release(hub, project_id, defn, tag="ops01-v1")
        env_a, target_a, tok_a = _create_target_and_env(hub, delivery_app, remote, project_id, "env-a")
        env_b, target_b, tok_b = _create_target_and_env(hub, delivery_app, remote, project_id, "env-b")
        _, _, state_a = _deploy_release(api, remote, project_id, env_a, target_a, tok_a, rel_a.release_id, key="g1-a")
        _, _, state_b = _deploy_release(api, remote, project_id, env_b, target_b, tok_b, rel_a.release_id, key="g1-b")

        # ---- 1.1 可控时钟测 15s / 60s / 90s 周期与 failure_threshold=3，90s 周期 0/90/180 建单 + 恢复窗走满 ----
        for key_name, interval_s, recovery_s in (("p15", 15, 30), ("p60", 60, 60), ("p90", 90, 90)):
            r = api.post(
                f"/api/projects/{project_id}/environments/{env_a}/probes",
                json=ProbeSettings(
                    probe_key=key_name,
                    source="external_http",
                    service="api",
                    port=8080,
                    path=f"/health/{key_name}",
                    external_url="http://127.0.0.1:19101",
                    interval_seconds=interval_s,
                    timeout_seconds=5,
                    failure_threshold=3,
                    recovery_seconds=recovery_s,
                ).model_dump(mode="json"),
                headers={"Idempotency-Key": f"g1-save-{key_name}"},
            )
            assert r.status_code == 201, r.text

        # 将三条策略的 next_scheduled_at 精确对齐到同一可控基准时刻 t0（晚于 created_at）
        t0 = _db_now(hub.worker.normal) + timedelta(seconds=10)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules)
                .where(probe_schedules.c.binding_id == env_a)
                .values(next_scheduled_at=t0)
            )
        _sync_obs_at(remote, tok_a, target_a, env_a, state_a, t0)

        # 验证 15s 周期在 0s / 15s / 30s 连续 3 次同原因失败准确建单
        for idx, offset in enumerate((0, 15, 30), start=1):
            cur = t0 + timedelta(seconds=offset)
            job, recorded = _run_external_step(hub, env_a, "p15", cur, _probe_fail(503))
            assert recorded and job.sequence == idx and job.scheduled_at == cur, (job, recorded)
            with hub.api.control.connect() as db:
                cnt = db.scalar(
                    select(func.count()).select_from(incidents).where(
                        incidents.c.binding_id == env_a,
                        incidents.c.group_key == "external_http:p15:http_status",
                    )
                )
            assert cnt == (1 if idx == 3 else 0), (idx, cnt)

        # 验证 60s 周期在 0s / 60s / 120s 连续 3 次同原因失败准确建单
        for idx, offset in enumerate((0, 60, 120), start=1):
            cur = t0 + timedelta(seconds=offset)
            if idx == 1:
                # t0 时 p60 在前面已被批量领取了？检查前一步 claim_due 会把同在 t0 的 p60/p90 也标记在途！
                # 因此直接把 p60/p90 重置回 t0 测试独立精确周期
                break

        # 精确起见：分别对 p60 和 p90 逐条独立启用并用可控时钟推进，避免共用 t0 时同批领取互相干扰
        for key_name in ("p15", "p60", "p90"):
            remove_probe_policy(hub.api.normal, hub.actor, project_id, env_a, key_name, f"g1-del-{key_name}")

        # 单独测试 60s 周期（0s / 60s / 120s）
        r60 = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes",
            json=ProbeSettings(
                probe_key="clk-60",
                source="external_http",
                service="api",
                port=8080,
                path="/clk60",
                external_url="http://127.0.0.1:19101",
                interval_seconds=60,
                timeout_seconds=5,
                failure_threshold=3,
                recovery_seconds=60,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-save-clk60"},
        )
        assert r60.status_code == 201, r60.text
        t60 = _db_now(hub.worker.normal) + timedelta(seconds=5)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules)
                .where(probe_schedules.c.policy_id == r60.json()["policy_id"])
                .values(next_scheduled_at=t60)
            )
        for idx, offset in enumerate((0, 60, 120), start=1):
            cur = t60 + timedelta(seconds=offset)
            job, recorded = _run_external_step(hub, env_a, "clk-60", cur, _probe_fail(502))
            assert recorded and job.sequence == idx and job.scheduled_at == cur
            with hub.api.control.connect() as db:
                cnt = db.scalar(
                    select(func.count()).select_from(incidents).where(
                        incidents.c.binding_id == env_a,
                        incidents.c.group_key == "external_http:clk-60:http_status",
                    )
                )
            assert cnt == (1 if idx == 3 else 0), (idx, cnt)
        remove_probe_policy(hub.api.normal, hub.actor, project_id, env_a, "clk-60", "g1-del-clk60")

        # 单独测试 90s 周期：0s / 90s / 180s 连续 3 次同原因失败准确建单 + 270s/360s 恢复窗走满
        r90 = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes",
            json=ProbeSettings(
                probe_key="clk-90",
                source="external_http",
                service="api",
                port=8080,
                path="/clk90",
                external_url="http://127.0.0.1:19101",
                interval_seconds=90,
                timeout_seconds=5,
                failure_threshold=3,
                recovery_seconds=90,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-save-clk90"},
        )
        assert r90.status_code == 201, r90.text
        p90_id = r90.json()["policy_id"]
        t90 = _db_now(hub.worker.normal) + timedelta(seconds=5)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules)
                .where(probe_schedules.c.policy_id == p90_id)
                .values(next_scheduled_at=t90)
            )
        for idx, offset in enumerate((0, 90, 180), start=1):
            cur = t90 + timedelta(seconds=offset)
            _sync_obs_at(remote, tok_a, target_a, env_a, state_a, cur)
            job, recorded = _run_external_step(hub, env_a, "clk-90", cur, _probe_fail(500))
            assert recorded and job.sequence == idx and job.scheduled_at == cur
            with hub.api.control.connect() as db:
                row = db.execute(
                    select(incidents.c.incident_id, incidents.c.status, incidents.c.value_json).where(
                        incidents.c.binding_id == env_a,
                        incidents.c.group_key == "external_http:clk-90:http_status",
                    )
                ).mappings().one_or_none()
            if idx < 3:
                assert row is None, f"should not open before threshold at step {idx}"
            else:
                assert row is not None and row["status"] == "investigating"
                assert row["value_json"]["trigger_sample"]["sequence"] == 3
                inc90_id = row["incident_id"]

        # 270s 首次通过 -> observing（未满 90s 跨度）
        t270 = t90 + timedelta(seconds=270)
        _sync_obs_at(remote, tok_a, target_a, env_a, state_a, t270)
        job4, ok4 = _run_external_step(hub, env_a, "clk-90", t270, _probe_ok())
        assert ok4 and job4.sequence == 4
        with hub.api.control.connect() as db:
            st4 = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc90_id))
        assert st4 == "observing", st4

        # 360s 第二次通过（360 - 270 == 90s >= recovery_seconds）-> resolved
        t360 = t90 + timedelta(seconds=360)
        _sync_obs_at(remote, tok_a, target_a, env_a, state_a, t360)
        job5, ok5 = _run_external_step(hub, env_a, "clk-90", t360, _probe_ok())
        assert ok5 and job5.sequence == 5
        with hub.api.control.connect() as db:
            st5 = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc90_id))
        assert st5 == "resolved", st5
        checks.append("clock_15s_60s_90s_threshold_and_recovery_window")

        # ---- 1.2 重复上报同一 (policy_id, sequence) 幂等返回 False、不重复计数 ----
        with UnitOfWork(hub.worker.normal) as uow:
            dup_ok = record_external(
                uow.connection,
                ProbeReport(job=job5, observed_at=t360, result=_probe_fail(500)),
                now=t360 + timedelta(seconds=2),
                evaluate_after=True,
            )
            sample_count_after_dup = uow.connection.scalar(
                select(func.count()).select_from(probe_samples).where(probe_samples.c.policy_id == p90_id)
            )
        assert dup_ok is False and sample_count_after_dup == 5
        checks.append("duplicate_sequence_idempotent_false")

        # ---- 1.3 试跑不影响正式序列 + 停用策略停止调度 ----
        trial_settings = ProbeSettings(
            probe_key="clk-90",
            source="external_http",
            service="api",
            port=8080,
            path="/clk90",
            external_url="http://127.0.0.1:19101",
            interval_seconds=90,
            timeout_seconds=5,
            failure_threshold=3,
            recovery_seconds=90,
        )
        with patch("modules.operations.application.run_probe", return_value=_probe_ok()):
            trial_resp = api.post(
                f"/api/projects/{project_id}/environments/{env_a}/probes/trials",
                json=trial_settings.model_dump(mode="json"),
                headers={"Idempotency-Key": "g1-trial-clk90"},
            )
        assert trial_resp.status_code == 202 and trial_resp.json()["result"]["passed"] is True, trial_resp.text
        with hub.api.control.connect() as db:
            sched_after_trial = db.execute(
                select(probe_schedules.c.last_sequence, probe_schedules.c.next_scheduled_at).where(
                    probe_schedules.c.policy_id == p90_id
                )
            ).one()
        assert sched_after_trial.last_sequence == 5

        del_resp = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes/clk-90/delete",
            headers={"Idempotency-Key": "g1-stop-clk90", "Content-Type": "application/json"},
        )
        assert del_resp.status_code == 200 and del_resp.json()["settings"]["enabled"] is False, (
            del_resp.status_code, del_resp.text,
        )
        with UnitOfWork(hub.worker.normal) as uow:
            sched_disabled = uow.connection.execute(
                select(probe_schedules.c.enabled, probe_schedules.c.last_gap_reason).where(
                    probe_schedules.c.policy_id == p90_id
                )
            ).one()
            due_after_del = claim_due_external_probe_batches(uow.connection, t360 + timedelta(seconds=600))
        assert sched_disabled.enabled is False and sched_disabled.last_gap_reason == "policy_disabled"
        assert all(job.probe_key != "clk-90" for _, jobs in due_after_del for job in jobs)
        checks.append("trial_isolated_and_disable_stops_schedule")

        # ---- 1.4 中间漏采一次（gap_before=True, gap_reason="missed_window"）断开连续计数 ----
        rgap = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes",
            json=ProbeSettings(
                probe_key="gap-60",
                source="external_http",
                service="api",
                port=8080,
                path="/gap60",
                external_url="http://127.0.0.1:19101",
                interval_seconds=60,
                timeout_seconds=5,
                failure_threshold=3,
                recovery_seconds=60,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-save-gap60"},
        )
        assert rgap.status_code == 201, rgap.text
        pgap_id = rgap.json()["policy_id"]
        tgap = _db_now(hub.worker.normal) + timedelta(seconds=5)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules).where(probe_schedules.c.policy_id == pgap_id).values(next_scheduled_at=tgap)
            )

        # 0s 失败 (seq=1), 60s 失败 (seq=2) -> 不建单
        _run_external_step(hub, env_a, "gap-60", tgap, _probe_fail(500))
        _run_external_step(hub, env_a, "gap-60", tgap + timedelta(seconds=60), _probe_fail(500))

        # 跳过 120s 窗口，在 180s 采集失败 (seq=3) -> gap_before=True, gap_reason="missed_window"，断开连续计数不建单
        job_gap3, ok_gap3 = _run_external_step(hub, env_a, "gap-60", tgap + timedelta(seconds=180), _probe_fail(500))
        assert ok_gap3 and job_gap3.sequence == 3
        with hub.api.control.connect() as db:
            s3 = db.execute(
                select(probe_samples.c.gap_before, probe_samples.c.gap_reason).where(
                    probe_samples.c.policy_id == pgap_id,
                    probe_samples.c.sequence == 3,
                )
            ).one()
            inc_cnt_3 = db.scalar(
                select(func.count()).select_from(incidents).where(
                    incidents.c.binding_id == env_a,
                    incidents.c.group_key == "external_http:gap-60:http_status",
                )
            )
        assert s3.gap_before is True and s3.gap_reason == "missed_window", s3
        assert inc_cnt_3 == 0, "missed_window gap must break failure streak"

        # 240s 失败 (seq=4, count=2) 仍不建单；300s 失败 (seq=5, count=3) 准确建单
        _run_external_step(hub, env_a, "gap-60", tgap + timedelta(seconds=240), _probe_fail(500))
        with hub.api.control.connect() as db:
            assert db.scalar(
                select(func.count()).select_from(incidents).where(
                    incidents.c.binding_id == env_a,
                    incidents.c.group_key == "external_http:gap-60:http_status",
                )
            ) == 0
        _run_external_step(hub, env_a, "gap-60", tgap + timedelta(seconds=300), _probe_fail(500))
        with hub.api.control.connect() as db:
            assert db.scalar(
                select(func.count()).select_from(incidents).where(
                    incidents.c.binding_id == env_a,
                    incidents.c.group_key == "external_http:gap-60:http_status",
                )
            ) == 1
        remove_probe_policy(hub.api.normal, hub.actor, project_id, env_a, "gap-60", "g1-del-gap60")
        checks.append("missed_window_gap_breaks_streak")

        # ---- 1.5 采样器自身错误记 sampler_error 且不写假样本 + Worker 重启读取持久化 probe_schedules 不补造样本 ----
        rerr = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes",
            json=ProbeSettings(
                probe_key="sampler-60",
                source="external_http",
                service="api",
                port=8080,
                path="/sampler",
                external_url="http://127.0.0.1:19101",
                interval_seconds=60,
                timeout_seconds=5,
                failure_threshold=3,
                recovery_seconds=60,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-save-sampler"},
        )
        assert rerr.status_code == 201, rerr.text
        perr_id = rerr.json()["policy_id"]
        terr = _db_now(hub.worker.normal) + timedelta(seconds=5)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules).where(probe_schedules.c.policy_id == perr_id).values(next_scheduled_at=terr)
            )

        # seq=1 正常采集成功
        _run_external_step(hub, env_a, "sampler-60", terr, _probe_ok())
        # seq=2 采样器自身抛出 ProbeSamplerError -> 不写假样本，记录 sampler_error
        t_err2 = terr + timedelta(seconds=60)
        with UnitOfWork(hub.worker.normal) as uow:
            b_err = claim_due_external_probe_batches(uow.connection, t_err2)
        err_jobs = [job for bid, jobs in b_err if bid == env_a for job in jobs if job.probe_key == "sampler-60"]
        assert len(err_jobs) == 1

        def _raise_sampler_error(_settings):
            raise ProbeSamplerError("url_host_forbidden", "探测目标触发采样器安全策略拦截")

        rec_err = run_external_probe_batch(
            hub.worker.normal,
            env_a,
            err_jobs,
            now=t_err2,
            probe_runner=_raise_sampler_error,
        )
        assert rec_err == 0
        with hub.api.control.connect() as db:
            cnt_err_samples = db.scalar(
                select(func.count()).select_from(probe_samples).where(probe_samples.c.policy_id == perr_id)
            )
            sched_err = db.execute(
                select(
                    probe_schedules.c.last_sequence,
                    probe_schedules.c.last_gap_reason,
                    probe_schedules.c.last_sampler_error,
                    probe_schedules.c.consecutive_gaps,
                    probe_schedules.c.next_scheduled_at,
                ).where(probe_schedules.c.policy_id == perr_id)
            ).one()
            binding_a = EnvironmentBinding.model_validate(
                db.scalar(select(environment_bindings.c.value_json).where(environment_bindings.c.binding_id == env_a))
            )
            entries_err = probe_entries(db, binding_a, t_err2 + timedelta(seconds=5))
        assert cnt_err_samples == 1, "sampler_error must not insert fake probe_samples"
        assert sched_err.last_sequence == 1
        assert sched_err.last_gap_reason == "sampler_error"
        assert sched_err.last_sampler_error and "url_host_forbidden" in sched_err.last_sampler_error
        assert sched_err.consecutive_gaps >= 1
        err_entry = next(e for e in entries_err if e.probe_key == "sampler-60")
        assert err_entry.gap_reason == "sampler_error" and err_entry.last_sampler_error is not None

        # 模拟 Worker 重启（停服 5 分钟，缺失多个周期）：只读取持久化 probe_schedules，不补造样本，从实际时间续算
        t_restart = t_err2 + timedelta(seconds=360)
        job_after_restart, ok_restart = _run_external_step(hub, env_a, "sampler-60", t_restart, _probe_ok())
        assert ok_restart and job_after_restart.sequence == 2 and job_after_restart.scheduled_at == t_restart
        with hub.api.control.connect() as db:
            rows_after_restart = db.execute(
                select(
                    probe_samples.c.sequence,
                    probe_samples.c.gap_before,
                    probe_samples.c.gap_reason,
                    probe_samples.c.sampler_error,
                )
                .where(probe_samples.c.policy_id == perr_id)
                .order_by(probe_samples.c.sequence.asc())
            ).all()
            sched_after_restart = db.execute(
                select(probe_schedules.c.last_sequence, probe_schedules.c.next_scheduled_at).where(
                    probe_schedules.c.policy_id == perr_id
                )
            ).one()
        assert [r.sequence for r in rows_after_restart] == [1, 2], "worker restart must not backfill missed windows"
        assert rows_after_restart[1].gap_before is True and rows_after_restart[1].gap_reason == "missed_window"
        assert sched_after_restart.last_sequence == 2
        assert sched_after_restart.next_scheduled_at == t_restart + timedelta(seconds=60)
        remove_probe_policy(hub.api.normal, hub.actor, project_id, env_a, "sampler-60", "g1-del-sampler")
        checks.append("sampler_error_no_fake_sample_and_worker_restart_continuity")

        # ---- 1.6 更换执行器断开连续性 + 区分节点失联（node_unreachable）、服务探测失败与采样器错误 ----
        rint = api.post(
            f"/api/projects/{project_id}/environments/{env_a}/probes",
            json=ProbeSettings(
                probe_key="int-exec",
                source="internal_http",
                service="api",
                port=8080,
                path="/health",
                interval_seconds=30,
                timeout_seconds=5,
                failure_threshold=3,
                recovery_seconds=30,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g1-save-int-exec"},
        )
        assert rint.status_code == 201, rint.text
        pint_id = rint.json()["policy_id"]
        tint = t_restart + timedelta(seconds=120)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules).where(probe_schedules.c.policy_id == pint_id).values(next_scheduled_at=tint)
            )

        # 旧执行器 (generation=1) 连续 2 次失败
        for idx, offset in enumerate((0, 30), start=1):
            cur = tint + timedelta(seconds=offset)
            obs = _sync_obs_at(remote, tok_a, target_a, env_a, state_a, cur)
            with UnitOfWork(hub.worker.normal) as uow:
                jobs_int, _ = next_remote_probes(
                    uow.connection,
                    target_a.installation_id,
                    cur,
                    executor_instance=target_a.executor_instance,
                    generation=target_a.generation,
                )
                j = next(item for item in jobs_int if item.probe_key == "int-exec")
                rec = record_remote_probes(
                    uow.connection,
                    env_a,
                    obs,
                    (ProbeReport(job=j, observed_at=cur, result=_probe_fail(500)),),
                    now=cur,
                )
            assert rec == 1 and j.sequence == idx

        # 先检查节点失联区分：超过 60s 无节点观测 -> coverage="stale", gap_reason="node_unreachable"，且不误建单
        with hub.api.control.connect() as db:
            binding_a = EnvironmentBinding.model_validate(
                db.scalar(select(environment_bindings.c.value_json).where(environment_bindings.c.binding_id == env_a))
            )
            unreach_entries = probe_entries(db, binding_a, tint + timedelta(seconds=120))
            inc_cnt_unreach = db.scalar(
                select(func.count()).select_from(incidents).where(
                    incidents.c.binding_id == env_a,
                    incidents.c.group_key == "internal_http:int-exec:http_status",
                )
            )
        int_entry_unreach = next(e for e in unreach_entries if e.probe_key == "int-exec")
        assert int_entry_unreach.coverage == "stale" and int_entry_unreach.gap_reason == "node_unreachable"
        assert inc_cnt_unreach == 0

        # 更换执行器（executor_instance & generation 变化），上报第 3 次失败 -> executor_changed 断开连续性不建单
        target_a_v2 = target_a.model_copy(update={"executor_instance": f"{target_a.executor_instance}-v2", "generation": 2})
        with _maint_uow(fixture) as uow:
            from modules.delivery.deployment_tables import delivery_targets

            uow.connection.execute(
                update(delivery_targets)
                .where(
                    delivery_targets.c.project_id == project_id,
                    delivery_targets.c.target_id == target_a.target_id,
                    delivery_targets.c.installation_id == target_a.installation_id,
                )
                .values(
                    registration_json=target_a_v2.model_dump(mode="json"),
                    digest=delivery_digest(target_a_v2),
                )
            )
        t_exec2 = tint + timedelta(seconds=60)
        obs_v2 = _sync_obs_at(remote, tok_a, target_a_v2, env_a, state_a, t_exec2)
        with UnitOfWork(hub.worker.normal) as uow:
            jobs_v2, _ = next_remote_probes(
                uow.connection,
                target_a_v2.installation_id,
                t_exec2,
                executor_instance=target_a_v2.executor_instance,
                generation=target_a_v2.generation,
            )
            j3 = next(item for item in jobs_v2 if item.probe_key == "int-exec")
            rec3 = record_remote_probes(
                uow.connection,
                env_a,
                obs_v2,
                (ProbeReport(job=j3, observed_at=t_exec2, result=_probe_fail(500)),),
                now=t_exec2,
            )
        assert rec3 == 1 and j3.sequence == 3
        with hub.api.control.connect() as db:
            s3_int = db.execute(
                select(probe_samples.c.gap_before, probe_samples.c.gap_reason).where(
                    probe_samples.c.policy_id == pint_id,
                    probe_samples.c.sequence == 3,
                )
            ).one()
            inc_cnt_after_exec_change = db.scalar(
                select(func.count()).select_from(incidents).where(
                    incidents.c.binding_id == env_a,
                    incidents.c.group_key == "internal_http:int-exec:http_status",
                )
            )
        assert s3_int.gap_before is True and s3_int.gap_reason == "executor_changed", s3_int
        assert inc_cnt_after_exec_change == 0, "executor_changed must break failure streak"
        remove_probe_policy(hub.api.normal, hub.actor, project_id, env_a, "int-exec", "g1-del-int-exec")
        checks.append("executor_change_breaks_streak_and_distinguishes_node_unreachable")

        # ---- 1.7 环境 A 探针持续超时阻塞时，环境 B 采样、告警通知派发与维护操作领取均不受阻塞 ----
        # 分别给 env-a 和 env-b 配置一条外部探针；再给 env-b 挂一条待派发通知与一条待领取重启作业
        for env_id, key_name, path in ((env_a, "slow-a", "/slow"), (env_b, "fast-b", "/fast")):
            rp = api.post(
                f"/api/projects/{project_id}/environments/{env_id}/probes",
                json=ProbeSettings(
                    probe_key=key_name,
                    source="external_http",
                    service="api",
                    port=8080,
                    path=path,
                    external_url="http://127.0.0.1:19101",
                    interval_seconds=30,
                    timeout_seconds=10,
                    failure_threshold=2,
                    recovery_seconds=30,
                ).model_dump(mode="json"),
                headers={"Idempotency-Key": f"g1-iso-{key_name}"},
            )
            assert rp.status_code == 201, rp.text
            if key_name == "fast-b":
                p_fast_b_id = rp.json()["policy_id"]

        # 为 env-b 配置告警渠道与通知策略并制造一条待派发通知，同时创建一条已审批的重启操作
        ch_b = _create_webhook_channel(api, project_id, env_b, name="G1 隔离告警渠道", secret=None, signing_mode="none")
        _save_notification_policy(api, project_id, env_b, channel_ids=(ch_b,), key="g1-pol-b")
        _sync_obs_at(remote, tok_b, target_b, env_b, state_b, _db_now(hub.worker.normal))
        # 制造一个 env-b 活跃容器故障以便入队一条 pending 通知
        stopped_b = state_b.model_copy(
            update={"services": {**state_b.services, "worker": state_b.services["worker"].model_copy(update={"state": "stopped"})}}
        )
        _sync_obs_at(remote, tok_b, target_b, env_b, stopped_b, _db_now(hub.worker.normal))
        with UnitOfWork(hub.worker.normal) as uow:
            evaluate_incidents(uow.connection, env_b)
        # 在 env-b 创建并审批一条维护重启单
        restart_b = create_restart(
            hub.api.normal,
            hub.actor,
            project_id,
            env_b,
            RestartRequest(expected_environment_revision=state_b.environment_revision, services=("worker",)),
            idempotency_key="g1-restart-b",
        )
        approve_restart(
            hub.api.normal,
            hub.actor,
            project_id,
            env_b,
            restart_b.operation_id,
            RestartApproval(plan_digest=restart_b.plan_digest),
            idempotency_key="g1-restart-b-appr",
        )

        slow_entered = threading.Event()
        release_slow = threading.Event()
        fast_done = threading.Event()

        def _isolated_runner(settings: ProbeSettings) -> ProbeResult:
            if settings.probe_key == "slow-a":
                slow_entered.set()
                release_slow.wait(timeout=10.0)
                return _probe_fail(reason="timeout")
            fast_done.set()
            return _probe_ok()

        t_iso = _db_now(hub.worker.normal) + timedelta(seconds=2)
        with _maint_uow(fixture) as uow:
            uow.connection.execute(
                update(probe_schedules)
                .where(probe_schedules.c.probe_key.in_(("slow-a", "fast-b")))
                .values(next_scheduled_at=t_iso)
            )

        bg_thread = threading.Thread(
            target=run_external_probe,
            kwargs={"engine": hub.worker.normal, "now": t_iso, "probe_runner": _isolated_runner, "inline": True},
            daemon=True,
        )
        bg_thread.start()
        try:
            assert slow_entered.wait(timeout=5.0), "slow-a did not start"
            # 1) env-b 探针在 slow-a 阻塞期间立即完成并落盘
            assert fast_done.wait(timeout=3.0), "env-b probe was blocked by slow env-a probe"
            deadline = time.monotonic() + 3.0
            fast_saved = 0
            while time.monotonic() < deadline:
                with hub.api.control.connect() as db:
                    fast_saved = db.scalar(
                        select(func.count()).select_from(probe_samples).where(probe_samples.c.policy_id == p_fast_b_id)
                    )
                if fast_saved >= 1:
                    break
                time.sleep(0.05)
            assert fast_saved >= 1, "env-b sample not persisted while env-a blocked"

            # 2) 告警通知派发不受 env-a 探针阻塞
            delivered_hits: list[str] = []

            def _ok_transport(req: httpx.Request) -> httpx.Response:
                delivered_hits.append(req.headers.get("X-CloudHelm-Delivery-Id", ""))
                return httpx.Response(204)

            t_disp_start = time.monotonic()
            disp = ops_notifications.dispatch_due(
                hub.worker.normal,
                transport=httpx.MockTransport(_ok_transport),
            )
            assert disp >= 1 and len(delivered_hits) >= 1 and (time.monotonic() - t_disp_start) < 3.0

            # 3) 维护重启作业领取不受 env-a 探针阻塞
            t_poll_start = time.monotonic()
            polled_maint = remote.poll(
                SecretStr(tok_b),
                RemotePoll(executor_instance=target_b.executor_instance, generation=target_b.generation),
            )
            assert polled_maint.kind == "restart" and polled_maint.restart is not None
            assert polled_maint.restart.operation_id == restart_b.operation_id
            assert (time.monotonic() - t_poll_start) < 3.0
        finally:
            release_slow.set()
            bg_thread.join(timeout=5.0)

        checks.append("slow_env_a_does_not_block_env_b_probes_notifications_or_maintenance")

    return {"group": "probe_sampling_and_isolation", "ok": True, "checks": checks}


# ==============================================================================
# 组 2（故障分组、复发与恢复窗口）：分组、复发新建、固化来源与恢复窗口
# ==============================================================================


def run_group2_incident_grouping_and_recovery(hub, fixture) -> dict:
    checks: list[str] = []
    project_id = "ops02-incidents"
    _create_project(hub, project_id, "故障分组、复发与恢复窗口验证")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)

    with _offline_delivery_patches(), closing(_build_api_client(hub, delivery_app=delivery_app)[0]) as api:
        defn = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER)
        rel_a = _seed_release(hub, project_id, defn, tag="ops02-vA")
        rel_b = _seed_release(hub, project_id, defn, tag="ops02-vB")

        env_main, target_m, tok_m = _create_target_and_env(hub, delivery_app, remote, project_id, "env-main")
        env_np, target_np, tok_np = _create_target_and_env(hub, delivery_app, remote, project_id, "env-noprobes")

        _, _, state_a = _deploy_release(api, remote, project_id, env_main, target_m, tok_m, rel_a.release_id, key="g2-a")
        _, _, state_np = _deploy_release(api, remote, project_id, env_np, target_np, tok_np, rel_a.release_id, key="g2-np")

        ch_id = _create_webhook_channel(api, project_id, env_main, name="G2 告警通道", secret=None, signing_mode="none")
        _save_notification_policy(api, project_id, env_main, channel_ids=(ch_id,), key="g2-npol", cooldown_seconds=0)

        rp = api.post(
            f"/api/projects/{project_id}/environments/{env_main}/probes",
            json=ProbeSettings(
                probe_key="api-health",
                source="external_http",
                service="api",
                port=8080,
                path="/health",
                external_url="http://127.0.0.1:19101",
                interval_seconds=60,
                timeout_seconds=5,
                failure_threshold=2,
                recovery_seconds=120,
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g2-probe-api"},
        )
        assert rp.status_code == 201, rp.text
        p_api_id = rp.json()["policy_id"]
        t0 = _db_now(hub.worker.normal) - timedelta(seconds=600)
        t_dep = t0 - timedelta(seconds=10)
        with _maint_uow(fixture) as uow:
            from modules.delivery.deployment_tables import target_observations as tobs_tbl
            from modules.operations.tables import drift_records as drift_tbl

            uow.connection.execute(
                update(environment_bindings)
                .where(environment_bindings.c.binding_id == env_main)
                .values(confirmed_at=t_dep)
            )
            uow.connection.execute(
                update(tobs_tbl).where(tobs_tbl.c.binding_id == env_main).values(observed_at=t_dep)
            )
            uow.connection.execute(
                update(drift_tbl).where(drift_tbl.c.binding_id == env_main).values(observed_at=t_dep)
            )
            uow.connection.execute(
                update(probe_policies).where(probe_policies.c.policy_id == p_api_id).values(created_at=t0)
            )
            uow.connection.execute(
                update(probe_schedules).where(probe_schedules.c.policy_id == p_api_id).values(next_scheduled_at=t0)
            )

        # ---- 2.1 A 版 api 故障 -> observing -> 再次失败留在原单（regressed，不重发 opened） ----
        for offset in (0, 60):
            cur = t0 + timedelta(seconds=offset)
            _sync_obs_at(remote, tok_m, target_m, env_main, state_a, cur)
            _run_external_step(hub, env_main, "api-health", cur, _probe_fail(500), client=hub.client)

        with hub.api.control.connect() as db:
            inc1_row = db.execute(
                select(incidents).where(incidents.c.binding_id == env_main)
            ).mappings().one()
            opened_notices_before = db.scalars(
                select(notification_outbox.c.notification_id).where(
                    notification_outbox.c.incident_id == inc1_row["incident_id"],
                    notification_outbox.c.change == "opened",
                )
            ).all()
        inc1_id = inc1_row["incident_id"]
        assert inc1_row["status"] == "investigating" and len(opened_notices_before) == 1

        # 120s 一次通过 -> 进入 observing
        t120 = t0 + timedelta(seconds=120)
        _sync_obs_at(remote, tok_m, target_m, env_main, state_a, t120)
        _run_external_step(hub, env_main, "api-health", t120, _probe_ok(), client=hub.client)
        with hub.api.control.connect() as db:
            assert db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc1_id)) == "observing"

        # 180s 在观察期再次失败 -> 留在原单、status=investigating、事件 regressed、不重发 opened
        t180 = t0 + timedelta(seconds=180)
        _sync_obs_at(remote, tok_m, target_m, env_main, state_a, t180)
        _run_external_step(hub, env_main, "api-health", t180, _probe_fail(500), client=hub.client)
        with hub.api.control.connect() as db:
            all_inc_ids = db.scalars(select(incidents.c.incident_id).where(incidents.c.binding_id == env_main)).all()
            inc1_status = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc1_id))
            regressed_events = db.scalars(
                select(event_log.c.event_type).where(
                    event_log.c.aggregate_id == inc1_id,
                    event_log.c.event_type == "incident.regressed",
                )
            ).all()
            opened_notices_after = db.scalars(
                select(notification_outbox.c.notification_id).where(
                    notification_outbox.c.incident_id == inc1_id,
                    notification_outbox.c.change == "opened",
                )
            ).all()
        assert all_inc_ids == [inc1_id] and inc1_status == "investigating"
        assert len(regressed_events) == 1 and opened_notices_after == opened_notices_before
        checks.append("observing_regression_stays_in_same_incident_without_duplicate_opened")

        # ---- 2.2 走满恢复窗进入 resolved（不人工关闭）-> 再次连续失败 -> 新建 incident + previous_id + 新通知与调查 ----
        # 连续通过 3 次：240s, 300s, 360s（360 - 240 == 120s == recovery_seconds）
        for offset in (240, 300, 360):
            cur = t0 + timedelta(seconds=offset)
            _sync_obs_at(remote, tok_m, target_m, env_main, state_a, cur)
            _run_external_step(hub, env_main, "api-health", cur, _probe_ok(), client=hub.client)
        with hub.api.control.connect() as db:
            inc1_after_rec = db.execute(select(incidents).where(incidents.c.incident_id == inc1_id)).mappings().one()
        assert inc1_after_rec["status"] == "resolved"
        assert inc1_after_rec["value_json"]["closed_at"] is None  # 尚未人工关闭

        # 420s, 480s 再次连续失败 -> 必须新建事故 inc2，previous_id == inc1_id，自动触发新通知和自动调查
        for offset in (420, 480):
            cur = t0 + timedelta(seconds=offset)
            _sync_obs_at(remote, tok_m, target_m, env_main, state_a, cur)
            _run_external_step(hub, env_main, "api-health", cur, _probe_fail(500), client=hub.client)

        with hub.api.control.connect() as db:
            inc_rows = db.execute(
                select(incidents).where(incidents.c.binding_id == env_main).order_by(incidents.c.opened_at.asc())
            ).mappings().all()
        assert len(inc_rows) == 2, [r["incident_id"] for r in inc_rows]
        inc2_row = inc_rows[1]
        inc2_id = inc2_row["incident_id"]
        assert inc2_id != inc1_id
        assert inc2_row["previous_id"] == inc1_id and inc2_row["value_json"]["previous_id"] == inc1_id
        assert inc2_row["status"] == "investigating"
        with hub.api.control.connect() as db:
            inc2_opened = db.scalars(
                select(notification_outbox.c.notification_id).where(
                    notification_outbox.c.incident_id == inc2_id,
                    notification_outbox.c.change == "opened",
                )
            ).all()
            inc2_inv_jobs = db.scalars(
                select(autopilot_jobs.c.workflow_id).where(
                    autopilot_jobs.c.action == "incident.auto_investigate",
                    autopilot_jobs.c.subject_id == inc2_id,
                )
            ).all()
        assert len(inc2_opened) == 1 and len(inc2_inv_jobs) == 1
        checks.append("resolved_unclosed_recurrence_opens_new_incident_with_previous_id_notify_and_investigation")

        # ---- 2.3 升级到版本 B：仅部署成功不直接关单；B 版 worker 容器故障独立 group_key；历史建单来源不被篡改 ----
        t_up = _db_now(hub.worker.normal)
        _sync_obs_at(remote, tok_m, target_m, env_main, state_a, t_up)
        _, _, state_b = _deploy_release(
            api, remote, project_id, env_main, target_m, tok_m, rel_b.release_id, key="g2-b", observed_at=t_up,
        )
        # 仅部署成功但探针尚未重新通过恢复窗 -> inc2 绝不会直接关闭或 resolved
        with hub.api.control.connect() as db:
            inc2_after_deploy = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc2_id))
        assert inc2_after_deploy in {"investigating", "observing"}, inc2_after_deploy

        # B 版 worker 容器故障 -> 独立 group_key，绝不复用 api 故障单与影响描述
        t_worker_down = _db_now(hub.worker.normal) - timedelta(milliseconds=50)
        state_b_worker_down = state_b.model_copy(
            update={"services": {**state_b.services, "worker": state_b.services["worker"].model_copy(update={"state": "stopped"})}}
        )
        _sync_obs_at(remote, tok_m, target_m, env_main, state_b_worker_down, t_worker_down)
        with UnitOfWork(hub.worker.normal) as uow:
            evaluate_incidents(uow.connection, env_main, client=hub.client, now=t_worker_down)

        with hub.api.control.connect() as db:
            worker_inc = db.execute(
                select(incidents).where(
                    incidents.c.binding_id == env_main,
                    incidents.c.group_key == "container:worker:service_not_running",
                )
            ).mappings().one()
        inc_worker_id = worker_inc["incident_id"]
        assert inc_worker_id not in {inc1_id, inc2_id}
        assert worker_inc["value_json"]["affected_services"] == ["worker"]
        assert "worker" in worker_inc["value_json"]["impact"] and "api-health" not in worker_inc["value_json"]["impact"]

        # 核对历史事故 inc1 的 IncidentDetail：incident_live_source 固化为 A 版，current_runtime 为 B 版
        detail1 = api.get(f"/api/projects/{project_id}/incidents/{inc1_id}")
        assert detail1.status_code == 200, detail1.text
        d1 = detail1.json()
        assert d1["confirmed_release_id"] == rel_a.release_id
        assert d1["incident_live_source"]["confirmed_release_id"] == rel_a.release_id
        assert d1["current_runtime"]["confirmed_release_id"] == rel_b.release_id
        checks.append("distinct_group_key_and_frozen_incident_live_source_vs_current_runtime")

        # ---- 2.4 仅重启成功不直接关单 + 观测数据过期保留上次确认结果并暂停恢复判断 ----
        # 对 worker 执行成功重启，但观测仍停留在重启完成前且无新恢复观测 -> 事故不直接关闭
        _sync_obs_at(remote, tok_m, target_m, env_main, state_b_worker_down, _db_now(hub.worker.normal))
        rst = create_restart(
            hub.api.normal,
            hub.actor,
            project_id,
            env_main,
            RestartRequest(
                expected_environment_revision=state_b.environment_revision,
                services=("worker",),
                incident_id=inc_worker_id,
            ),
            idempotency_key="g2-restart-worker",
        )
        approve_restart(
            hub.api.normal,
            hub.actor,
            project_id,
            env_main,
            rst.operation_id,
            RestartApproval(plan_digest=rst.plan_digest),
            idempotency_key="g2-restart-worker-appr",
        )
        polled_rst = remote.poll(
            SecretStr(tok_m),
            RemotePoll(executor_instance=target_m.executor_instance, generation=target_m.generation),
        )
        assert polled_rst.kind == "restart" and polled_rst.restart is not None
        _execute_restart_via_remote(remote, tok_m, target_m, polled_rst.restart, state_b_worker_down, status="succeeded")
        with hub.api.control.connect() as db:
            st_after_rst = db.scalar(select(incidents.c.status).where(incidents.c.incident_id == inc_worker_id))
        assert st_after_rst in {"investigating", "observing"}, st_after_rst

        # 观测数据过期（推进 90s 无新观测）-> 保留上次确认结果（rel_b），恢复判断被暂停
        t_stale = _db_now(hub.worker.normal) + timedelta(seconds=95)
        with UnitOfWork(hub.worker.normal) as uow:
            evaluate_incidents(uow.connection, env_main, now=t_stale)
            from modules.operations.incidents import evaluate_incident_recovery
            from modules.delivery.environment_state import resolve_environment_runtime

            b_row = uow.connection.execute(
                select(environment_bindings).where(environment_bindings.c.binding_id == env_main)
            ).mappings().one()
            rt_stale = resolve_environment_runtime(uow.connection, project_id, b_row, t_stale)
            inc_w_obj = read_object_incident(uow.connection, inc_worker_id)
            blocked_stale, _, _, _ = evaluate_incident_recovery(uow.connection, env_main, inc_w_obj, now=t_stale)
        assert rt_stale.confirmed_release_id == rel_b.release_id
        assert rt_stale.observation_status == "stale"
        assert any("60 秒" in line for line in blocked_stale), blocked_stale
        checks.append("restart_and_deploy_do_not_auto_close_and_stale_observation_pauses_recovery")

        # ---- 2.5 无业务探针环境按容器+版本核对并在接口明确返回 has_business_probes=False 与 recovery_note ----
        state_np_down = state_np.model_copy(
            update={"services": {**state_np.services, "worker": state_np.services["worker"].model_copy(update={"state": "stopped"})}}
        )
        _send_observation(remote, tok_np, target_np, env_np, state_np_down)
        with UnitOfWork(hub.worker.normal) as uow:
            evaluate_incidents(uow.connection, env_np)
        with hub.api.control.connect() as db:
            np_inc_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_np))
        assert np_inc_id is not None

        np_detail_down = api.get(f"/api/projects/{project_id}/incidents/{np_inc_id}").json()
        assert np_detail_down["has_business_probes"] is False
        assert np_detail_down["recovery_note"] and "未配置业务探针" in np_detail_down["recovery_note"]

        # 恢复 worker 容器运行并上报新一轮观测 -> 自动按容器+版本核对进入 resolved
        time.sleep(0.15)
        _send_observation(remote, tok_np, target_np, env_np, state_np)
        with UnitOfWork(hub.worker.normal) as uow:
            evaluate_incidents(uow.connection, env_np)
        np_detail_ok = api.get(f"/api/projects/{project_id}/incidents/{np_inc_id}").json()
        assert np_detail_ok["incident"]["status"] == "resolved", np_detail_ok
        assert np_detail_ok["has_business_probes"] is False
        assert np_detail_ok["recovery_note"] and "容器运行状态与版本核对" in np_detail_ok["recovery_note"], np_detail_ok
        checks.append("no_business_probes_recovery_and_explicit_recovery_note")

    return {"group": "incident_grouping_and_recovery", "ok": True, "checks": checks}


def read_object_incident(connection, incident_id: str):
    from packages.contracts.operations.incidents import Incident

    return Incident.model_validate(
        connection.scalar(select(incidents.c.value_json).where(incidents.c.incident_id == incident_id))
    )


# ==============================================================================
# 组 3（告警通知、回查与确认解耦）：通知尝试留痕、回查核对、升级与确认解耦
# ==============================================================================


def run_group3_notifications_and_reconciliation(hub, fixture) -> dict:
    checks: list[str] = []
    project_id = "ops03-notify"
    _create_project(hub, project_id, "通知留痕、回查核对与升级验证")
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)

    with _offline_delivery_patches(), closing(_build_api_client(hub, delivery_app=delivery_app)[0]) as api:
        defn = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER)
        rel = _seed_release(hub, project_id, defn, tag="ops03-v1")

        # 分别建 3 个隔离环境以便各类通知流程互不串台
        env1, t1, tok1 = _create_target_and_env(hub, delivery_app, remote, project_id, "env-n1")
        env2, t2, tok2 = _create_target_and_env(hub, delivery_app, remote, project_id, "env-n2")
        env3, t3, tok3 = _create_target_and_env(hub, delivery_app, remote, project_id, "env-n3")
        _, _, st1 = _deploy_release(api, remote, project_id, env1, t1, tok1, rel.release_id, key="g3-e1")
        _, _, st2 = _deploy_release(api, remote, project_id, env2, t2, tok2, rel.release_id, key="g3-e2")
        _, _, st3 = _deploy_release(api, remote, project_id, env3, t3, tok3, rel.release_id, key="g3-e3")

        wh_secret = "ops03-hmac-secret-12345"
        ch1 = _create_webhook_channel(
            api, project_id, env1, name="G3 渠道1", url="http://127.0.0.1:19801/hook", secret=wh_secret, max_retries=2,
        )
        _save_notification_policy(
            api, project_id, env1, channel_ids=(ch1,), key="g3-pol1",
            delivery_seconds=300, ack_seconds=120, retry_seconds=60, cooldown_seconds=180,
        )

        def _open_container_incident(env_id, target_obj, token_obj, base_state, svc_name: str, at: datetime) -> str:
            down = base_state.model_copy(
                update={"services": {**base_state.services, svc_name: base_state.services[svc_name].model_copy(update={"state": "stopped"})}}
            )
            _sync_obs_at(remote, token_obj, target_obj, env_id, down, at)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_id, now=at)
            with hub.api.control.connect() as db:
                return db.scalar(
                    select(incidents.c.incident_id)
                    .where(incidents.c.binding_id == env_id, incidents.c.group_key == f"container:{svc_name}:service_not_running")
                    .order_by(incidents.c.opened_at.desc())
                    .limit(1)
                )

        def _recover_container_incident(env_id, target_obj, token_obj, base_state, at: datetime) -> None:
            _sync_obs_at(remote, token_obj, target_obj, env_id, base_state, at)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_id, now=at)

        # ---- 3.1 首次失败后重试送达 + attempts_log + 超时未确认触发 ack_timeout 升级 ----
        base_t = _db_now(hub.worker.normal) + timedelta(seconds=5)
        inc_retry = _open_container_incident(env1, t1, tok1, st1, "api", base_t)

        send_calls: list[tuple[str, str, dict]] = []

        def _retry_transport(req: httpx.Request) -> httpx.Response:
            nid = req.headers["X-CloudHelm-Delivery-Id"]
            sig = req.headers.get("X-CloudHelm-Signature-256", "")
            expected_sig = "sha256=" + hmac.new(wh_secret.encode("utf-8"), req.content, hashlib.sha256).hexdigest()
            assert sig == expected_sig, "HMAC signature mismatch"
            payload = json.loads(req.content.decode("utf-8"))
            send_calls.append((nid, payload["change"], payload))
            if payload["change"] == "opened" and len([c for c in send_calls if c[0] == nid]) == 1:
                return httpx.Response(503, text="service busy")
            return httpx.Response(200, json={"receipt_id": f"rcpt-{len(send_calls)}"})

        # 第 1 次派发 -> 503 重试态
        assert ops_notifications.dispatch_due(hub.worker.normal, now=base_t, transport=httpx.MockTransport(_retry_transport)) >= 1
        d_after_1 = api.get(f"/api/projects/{project_id}/incidents/{inc_retry}").json()
        n1 = d_after_1["notifications"][0]
        assert n1["status"] == "pending" and n1["attempts"] == 1 and n1["last_status_code"] == 503
        assert len(n1["attempts_log"]) == 1 and n1["attempts_log"][0]["outcome"] == "retryable_failed"

        # 60s 后重试 -> 200 送达，attempts_log 完整留痕 2 次尝试
        t_delivered = base_t + timedelta(seconds=60)
        assert ops_notifications.dispatch_due(hub.worker.normal, now=t_delivered, transport=httpx.MockTransport(_retry_transport)) >= 1
        d_after_2 = api.get(f"/api/projects/{project_id}/incidents/{inc_retry}").json()
        n1_ok = d_after_2["notifications"][0]
        assert n1_ok["status"] == "delivered" and n1_ok["attempts"] == 2
        assert [a["outcome"] for a in n1_ok["attempts_log"]] == ["retryable_failed", "delivered"]

        # 推进 ack_seconds (120s) 未确认 -> 触发 ack_timeout 升级至 backup_id 并送达
        t_esc = t_delivered + timedelta(seconds=125)
        assert ops_notifications.dispatch_due(hub.worker.normal, now=t_esc, transport=httpx.MockTransport(_retry_transport)) >= 1
        d_after_esc = api.get(f"/api/projects/{project_id}/incidents/{inc_retry}").json()
        esc_notice = next((item for item in d_after_esc["notifications"] if item["change"] == "escalated"), None)
        assert esc_notice is not None
        assert esc_notice["recipient_id"] == "oncall-backup"
        assert esc_notice["escalation_reason"] == "ack_timeout"
        assert esc_notice["escalated_from_id"] == n1_ok["notification_id"]
        assert esc_notice["status"] == "delivered"
        checks.append("retry_delivery_attempts_log_and_ack_timeout_escalation")

        # ---- 3.2 人工确认后停止后续升级，但事故 status 保持未恢复 + 冷却外复发不受旧单确认抑制 ----
        t_ack_base = t_esc + timedelta(seconds=30)
        inc_ack = _open_container_incident(env1, t1, tok1, st1, "worker", t_ack_base)

        def _always_200(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"receipt_id": "rcpt-ok"})

        assert ops_notifications.dispatch_due(hub.worker.normal, now=t_ack_base, transport=httpx.MockTransport(_always_200)) >= 1
        d_ack0 = api.get(f"/api/projects/{project_id}/incidents/{inc_ack}").json()
        ack_nid = d_ack0["notifications"][0]["notification_id"]
        assert d_ack0["notifications"][0]["status"] == "delivered"

        ack_resp = api.post(
            f"/api/projects/{project_id}/incidents/{inc_ack}/actions",
            json=IncidentAction(action="acknowledge", notification_id=ack_nid).model_dump(mode="json"),
            headers={"Idempotency-Key": "g3-ack-worker"},
        )
        assert ack_resp.status_code == 200, ack_resp.text
        d_acked = api.get(f"/api/projects/{project_id}/incidents/{inc_ack}").json()
        assert d_acked["incident"]["acknowledged_at"] is not None
        assert d_acked["incident"]["status"] == "investigating"  # 确认与业务恢复解耦！

        # 超过 ack_seconds 再派发 -> 绝不产生 escalated
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_ack_base + timedelta(seconds=240), transport=httpx.MockTransport(_always_200),
        )
        d_no_esc = api.get(f"/api/projects/{project_id}/incidents/{inc_ack}").json()
        assert not any(n["change"] == "escalated" for n in d_no_esc["notifications"])

        # 恢复 worker（以及 api）-> resolved；先验冷却期内复发被抑制，再验冷却期外复发正常收到新告警且不受旧单确认抑制
        t_rec_w = t_ack_base + timedelta(seconds=60)
        _recover_container_incident(env1, t1, tok1, st1, t_rec_w)
        assert api.get(f"/api/projects/{project_id}/incidents/{inc_ack}").json()["incident"]["status"] == "resolved"

        # 冷却期内（t_ack_base + 100s < t_ack_base + 180s）复发 -> suppressed(cooldown)
        t_cool_in = t_ack_base + timedelta(seconds=100)
        inc_cool_in = _open_container_incident(env1, t1, tok1, st1, "worker", t_cool_in)
        n_cool_in = api.get(f"/api/projects/{project_id}/incidents/{inc_cool_in}").json()["notifications"][0]
        assert n_cool_in["status"] == "suppressed" and n_cool_in["suppression_reason"] == "cooldown"

        # 恢复后再在冷却期外（t_ack_base + 220s > t_ack_base + 180s）复发 -> 正常 pending 并送达，不受旧单确认抑制
        _recover_container_incident(env1, t1, tok1, st1, t_ack_base + timedelta(seconds=140))
        t_cool_out = t_ack_base + timedelta(seconds=220)
        inc_cool_out = _open_container_incident(env1, t1, tok1, st1, "worker", t_cool_out)
        d_cool_out0 = api.get(f"/api/projects/{project_id}/incidents/{inc_cool_out}").json()
        assert d_cool_out0["incident"]["acknowledged_at"] is None
        assert d_cool_out0["notifications"][0]["status"] == "pending"
        assert ops_notifications.dispatch_due(hub.worker.normal, now=t_cool_out, transport=httpx.MockTransport(_always_200)) >= 1
        d_cool_out1 = api.get(f"/api/projects/{project_id}/incidents/{inc_cool_out}").json()
        assert d_cool_out1["notifications"][0]["status"] == "delivered"
        checks.append("ack_stops_escalation_decoupled_from_recovery_and_cooldown_recomputed_on_recurrence")

        # ---- 3.3 业务恢复后停发过时旧告警并送出 resolved + 静默窗口验证 ----
        ch2 = _create_webhook_channel(
            api, project_id, env2, name="G3 渠道2", url="http://127.0.0.1:19802/hook", secret=None, signing_mode="none",
        )
        t_s2 = _db_now(hub.worker.normal) + timedelta(seconds=5)
        _save_notification_policy(
            api, project_id, env2, channel_ids=(ch2,), key="g3-pol2-silence",
            silence_until=t_s2 + timedelta(seconds=120),
        )
        inc_sil = _open_container_incident(env2, t2, tok2, st2, "api", t_s2)
        n_sil = api.get(f"/api/projects/{project_id}/incidents/{inc_sil}").json()["notifications"][0]
        assert n_sil["status"] == "suppressed" and n_sil["suppression_reason"] == "silenced" and n_sil["silence_until"] is not None
        _recover_container_incident(env2, t2, tok2, st2, t_s2 + timedelta(seconds=10))

        # 解除静默窗口后测试：opened 仍在 pending 未发时业务恢复 -> 旧 opened 被 suppressed(incident_recovered)，仅送出 resolved
        _save_notification_policy(api, project_id, env2, channel_ids=(ch2,), key="g3-pol2-active", silence_until=None)
        t_rec_fast = t_s2 + timedelta(seconds=30)
        inc_rec_fast = _open_container_incident(env2, t2, tok2, st2, "worker", t_rec_fast)
        _recover_container_incident(env2, t2, tok2, st2, t_rec_fast + timedelta(seconds=10))

        sent_changes: list[str] = []

        def _record_changes(req: httpx.Request) -> httpx.Response:
            sent_changes.append(json.loads(req.content.decode("utf-8"))["change"])
            return httpx.Response(204)

        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_rec_fast + timedelta(seconds=15), transport=httpx.MockTransport(_record_changes),
        )
        d_rec_fast = api.get(f"/api/projects/{project_id}/incidents/{inc_rec_fast}").json()
        by_change = {n["change"]: n for n in d_rec_fast["notifications"]}
        assert by_change["opened"]["status"] == "suppressed"
        assert by_change["opened"]["suppression_reason"] == "incident_recovered"
        assert by_change["resolved"]["status"] == "delivered"
        assert "resolved" in sent_changes and "opened" not in sent_changes
        checks.append("recovery_suppresses_stale_alert_and_sends_resolved_plus_silence_window")

        # ---- 3.4 网络超时与响应丢失：事务外执行、落态 unknown 不判 delivered + 3 种回查与人工核对路径 ----
        ch3 = _create_webhook_channel(
            api, project_id, env3, name="G3 回查渠道", url="http://127.0.0.1:19803/hook", secret=wh_secret, max_retries=2,
        )
        _save_notification_policy(
            api, project_id, env3, channel_ids=(ch3,), key="g3-pol3",
            delivery_seconds=600, ack_seconds=300, retry_seconds=60, cooldown_seconds=0,
        )
        t_u = _db_now(hub.worker.normal) + timedelta(seconds=5)

        # 路径 A：POST 超时（回调内另开连接验证事务已提交、绝不持锁阻塞）-> status="unknown" -> 回查 GET 返回 delivered
        inc_ua = _open_container_incident(env3, t3, tok3, st3, "api", t_u)
        checked_outside_tx = {"ok": False}

        def _timeout_then_query_delivered(req: httpx.Request) -> httpx.Response:
            if req.method == "POST":
                # 另开独立数据库连接更新/查询，验证发送网络请求时数据库行锁已释放且已落态 unknown
                nid = req.headers["X-CloudHelm-Delivery-Id"]
                with hub.api.control.connect() as db2:
                    st_now = db2.scalar(
                        select(notification_outbox.c.status).where(notification_outbox.c.notification_id == nid)
                    )
                assert st_now == "unknown", f"expected outbox committed as unknown before HTTP I/O, got {st_now}"
                checked_outside_tx["ok"] = True
                raise httpx.ReadTimeout("simulated timeout")
            # GET 状态回查
            assert req.method == "GET" and req.headers.get("X-CloudHelm-Query") == "status"
            qs = parse_qs(urlsplit(str(req.url)).query)
            assert qs.get("delivery_id") == [req.headers["X-CloudHelm-Delivery-Id"]]
            return httpx.Response(200, json={"status": "delivered", "receipt_id": "rcpt-query-hit"})

        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_u, transport=httpx.MockTransport(_timeout_then_query_delivered),
        )
        assert checked_outside_tx["ok"] is True
        n_ua1 = api.get(f"/api/projects/{project_id}/incidents/{inc_ua}").json()["notifications"][0]
        assert n_ua1["status"] == "unknown" and n_ua1["reconciliation_status"] == "query_pending"
        assert n_ua1["attempts_log"][-1]["kind"] == "send" and n_ua1["attempts_log"][-1]["outcome"] == "unknown"

        # 15s 后触发自动回查 -> delivered
        ops_notifications.dispatch_due(
            hub.worker.normal,
            now=t_u + timedelta(seconds=20),
            transport=httpx.MockTransport(_timeout_then_query_delivered),
        )
        n_ua2 = api.get(f"/api/projects/{project_id}/incidents/{inc_ua}").json()["notifications"][0]
        assert n_ua2["status"] == "delivered" and n_ua2["reconciliation_status"] == "none"
        assert [(a["kind"], a["outcome"]) for a in n_ua2["attempts_log"]] == [("send", "unknown"), ("query", "delivered")]
        _recover_container_incident(env3, t3, tok3, st3, t_u + timedelta(seconds=30))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_u + timedelta(seconds=35), transport=httpx.MockTransport(lambda _: httpx.Response(204)),
        )

        # 路径 B：POST 响应丢失（RemoteProtocolError）-> status="unknown" -> 回查返回 404 (not_found) -> 转回 pending -> 重试送达
        t_ub = t_u + timedelta(seconds=50)
        inc_ub = _open_container_incident(env3, t3, tok3, st3, "worker", t_ub)
        ub_nid = api.get(f"/api/projects/{project_id}/incidents/{inc_ub}").json()["notifications"][0]["notification_id"]
        ub_post_count = {"n": 0}

        def _lost_then_not_found_then_retry(req: httpx.Request) -> httpx.Response:
            if req.headers.get("X-CloudHelm-Delivery-Id") != ub_nid:
                return httpx.Response(204)
            if req.method == "POST":
                ub_post_count["n"] += 1
                if ub_post_count["n"] == 1:
                    raise httpx.RemoteProtocolError("connection reset before response")
                return httpx.Response(200, json={"receipt_id": "rcpt-retry-ok"})
            return httpx.Response(404)

        ub_transport = httpx.MockTransport(_lost_then_not_found_then_retry)
        ops_notifications.dispatch_due(hub.worker.normal, now=t_ub, transport=ub_transport)
        n_ub1 = api.get(f"/api/projects/{project_id}/incidents/{inc_ub}").json()["notifications"][0]
        assert n_ub1["status"] == "unknown" and n_ub1["reconciliation_status"] == "query_pending", n_ub1

        ops_notifications.dispatch_due(hub.worker.normal, now=t_ub + timedelta(seconds=20), transport=ub_transport)
        n_ub2 = api.get(f"/api/projects/{project_id}/incidents/{inc_ub}").json()["notifications"][0]
        assert n_ub2["status"] == "pending" and n_ub2["reconciliation_status"] == "none", n_ub2

        ops_notifications.dispatch_due(hub.worker.normal, now=t_ub + timedelta(seconds=90), transport=ub_transport)
        n_ub3 = api.get(f"/api/projects/{project_id}/incidents/{inc_ub}").json()["notifications"][0]
        assert n_ub3["status"] == "delivered" and ub_post_count["n"] == 2, n_ub3
        assert [(a["kind"], a["outcome"]) for a in n_ub3["attempts_log"]] == [
            ("send", "unknown"), ("query", "retryable_failed"), ("send", "delivered"),
        ]
        _recover_container_incident(env3, t3, tok3, st3, t_ub + timedelta(seconds=100))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_ub + timedelta(seconds=105), transport=httpx.MockTransport(lambda _: httpx.Response(204)),
        )

        # 路径 C：回查不支持 (405) / 持续超时 -> 转 manual_required -> 人工核对 3 种 resolution
        # 依次验证 confirmed_delivered / mark_failed(触发 manual_failed 升级) / retry_query(再次回查送达)
        def _timeout_and_405(req: httpx.Request) -> httpx.Response:
            if req.method == "POST":
                raise httpx.ReadTimeout("send timeout")
            return httpx.Response(405)

        def _timeout_and_query_timeout(req: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("always timeout")

        # C1: confirmed_delivered
        t_c1 = t_ub + timedelta(seconds=120)
        inc_c1 = _open_container_incident(env3, t3, tok3, st3, "api", t_c1)
        ops_notifications.dispatch_due(hub.worker.normal, now=t_c1, transport=httpx.MockTransport(_timeout_and_405))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c1 + timedelta(seconds=20), transport=httpx.MockTransport(_timeout_and_405),
        )
        n_c1 = api.get(f"/api/projects/{project_id}/incidents/{inc_c1}").json()["notifications"][0]
        assert n_c1["status"] == "unknown" and n_c1["reconciliation_status"] == "manual_required", n_c1
        rec_c1 = api.post(
            f"/api/projects/{project_id}/incidents/{inc_c1}/actions",
            json=IncidentAction(
                action="reconcile_notification",
                notification_id=n_c1["notification_id"],
                resolution="confirmed_delivered",
                note="电话联系值班人确认已收到消息",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g3-manual-confirmed"},
        )
        assert rec_c1.status_code == 200, rec_c1.text
        n_c1_done = api.get(f"/api/projects/{project_id}/incidents/{inc_c1}").json()["notifications"][0]
        assert n_c1_done["status"] == "delivered" and n_c1_done["reconciliation_status"] == "manual_confirmed"
        assert n_c1_done["manual_resolved_by"] == "owner"
        assert n_c1_done["attempts_log"][-1]["kind"] == "manual_resolve"
        assert n_c1_done["attempts_log"][-1]["outcome"] == "manual_confirmed"
        _recover_container_incident(env3, t3, tok3, st3, t_c1 + timedelta(seconds=30))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c1 + timedelta(seconds=35), transport=httpx.MockTransport(lambda _: httpx.Response(204)),
        )

        # C2: mark_failed -> 触发 manual_failed 升级
        t_c2 = t_c1 + timedelta(seconds=50)
        inc_c2 = _open_container_incident(env3, t3, tok3, st3, "worker", t_c2)
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c2, transport=httpx.MockTransport(_timeout_and_query_timeout),
        )
        ops_notifications.dispatch_due(
            hub.worker.normal,
            now=t_c2 + timedelta(seconds=20),
            transport=httpx.MockTransport(_timeout_and_query_timeout),
        )
        n_c2 = api.get(f"/api/projects/{project_id}/incidents/{inc_c2}").json()["notifications"][0]
        assert n_c2["status"] == "unknown" and n_c2["reconciliation_status"] == "manual_required", n_c2
        rec_c2 = api.post(
            f"/api/projects/{project_id}/incidents/{inc_c2}/actions",
            json=IncidentAction(
                action="reconcile_notification",
                notification_id=n_c2["notification_id"],
                resolution="mark_failed",
                note="对端未收到，确认失败并升级备选值班人",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g3-manual-failed"},
        )
        assert rec_c2.status_code == 200, rec_c2.text
        d_c2 = api.get(f"/api/projects/{project_id}/incidents/{inc_c2}").json()
        n_c2_orig = next(n for n in d_c2["notifications"] if n["notification_id"] == n_c2["notification_id"])
        n_c2_esc = next((n for n in d_c2["notifications"] if n["change"] == "escalated"), None)
        assert n_c2_orig["status"] == "failed" and n_c2_orig["reconciliation_status"] == "manual_failed"
        assert n_c2_esc is not None and n_c2_esc["escalation_reason"] == "manual_failed"
        assert n_c2_esc["escalated_from_id"] == n_c2["notification_id"]
        _recover_container_incident(env3, t3, tok3, st3, t_c2 + timedelta(seconds=30))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c2 + timedelta(seconds=35), transport=httpx.MockTransport(lambda _: httpx.Response(204)),
        )

        # C3: retry_query -> 重新进入 query_pending 并在下次 dispatch_due 回查成功
        t_c3 = t_c2 + timedelta(seconds=50)
        inc_c3 = _open_container_incident(env3, t3, tok3, st3, "api", t_c3)
        ops_notifications.dispatch_due(hub.worker.normal, now=t_c3, transport=httpx.MockTransport(_timeout_and_405))
        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c3 + timedelta(seconds=20), transport=httpx.MockTransport(_timeout_and_405),
        )
        n_c3 = api.get(f"/api/projects/{project_id}/incidents/{inc_c3}").json()["notifications"][0]
        assert n_c3["status"] == "unknown" and n_c3["reconciliation_status"] == "manual_required"
        rec_c3 = api.post(
            f"/api/projects/{project_id}/incidents/{inc_c3}/actions",
            json=IncidentAction(
                action="reconcile_notification",
                notification_id=n_c3["notification_id"],
                resolution="retry_query",
                note="对端状态查询接口已恢复，重新回查",
            ).model_dump(mode="json"),
            headers={"Idempotency-Key": "g3-manual-retry-query"},
        )
        assert rec_c3.status_code == 200, rec_c3.text
        n_c3_pending = api.get(f"/api/projects/{project_id}/incidents/{inc_c3}").json()["notifications"][0]
        assert n_c3_pending["status"] == "unknown" and n_c3_pending["reconciliation_status"] == "query_pending"

        def _query_now_delivered(req: httpx.Request) -> httpx.Response:
            assert req.method == "GET"
            return httpx.Response(200, json={"status": "delivered", "receipt_id": "rcpt-retry-query-ok"})

        ops_notifications.dispatch_due(
            hub.worker.normal, now=t_c3 + timedelta(seconds=60), transport=httpx.MockTransport(_query_now_delivered),
        )
        n_c3_done = api.get(f"/api/projects/{project_id}/incidents/{inc_c3}").json()["notifications"][0]
        assert n_c3_done["status"] == "delivered" and n_c3_done["reconciliation_status"] == "none"
        checks.append("unknown_outside_tx_query_delivered_not_found_and_manual_reconcile_all_3_modes")

    return {"group": "notifications_and_reconciliation", "ok": True, "checks": checks}


# ==============================================================================
# 组 4（独立处置账本、修复与回合并）：独立处置账本、多轮调查、无原任务修复与回合并
# ==============================================================================


def _run_readonly_investigation_turn(
    agent_app,
    run_id: str,
    *,
    requested_action: str | None,
    service: str = "api",
    evidence: str = "线上观测显示服务异常",
    inferences: str = "代码或运行态存在故障",
):
    calls = iter((
        ("incident_read", {}),
        ("incident_version", {}),
        ("incident_evidence", {"service": service}),
        (
            "final_result",
            {
                "evidence": evidence,
                "inferences": inferences,
                "unknowns": "待进一步核对业务日志",
                "suggestions": f"建议执行 {requested_action or '人工排查'}",
                "requested_action": requested_action,
            },
        ),
    ))

    def _respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        tools = {tool["function"]["name"] for tool in payload["tools"]}
        assert tools == {"incident_read", "incident_version", "incident_evidence", "final_result"}, tools
        name, arguments = next(calls)
        return _sse_tool_call("offline", f"call-{run_id[:8]}-{name}", name, arguments)

    with patch.object(
        agent_runtime_mod,
        "run_turn",
        partial(agent_runtime_mod.run_turn, transport=httpx.MockTransport(_respond)),
    ):
        return agent_app.advance_session(run_id)


def run_group4_investigation_repair_and_backmerge(hub, fixture) -> dict:
    checks: list[str] = []
    project_id = "ops04-responses"
    _create_project(hub, project_id, "独立处置账本、无原任务修复与回合并验证")
    _configure_offline_model(hub, project_id, config_id="ops04-model")
    register_operations_autopilot_handlers()

    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    agent_app = agent_runtime_mod.AgentRuntimeApplication(
        hub.worker.normal, hub.client, control_engine=hub.worker.control,
    )

    with (
        _offline_delivery_patches(),
        engineering(hub) as eng_worker,
        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_worker.registry),
    ):
        api_client, actor_box = _build_api_client(
            hub, delivery_app=delivery_app, engineering_registration=eng_worker.registry.registration,
        )
        with closing(api_client) as api:
            # ---- 4.1 真实 Git 仓库：导入版本 A（task_id=None 直接构建 Release A），主线推进到版本 B ----
            repo_dir = hub.directory / f"repo-{project_id}"
            repo_dir.mkdir(parents=True, exist_ok=True)
            _git_cmd(repo_dir, "init", "-b", "main")
            (repo_dir / "compose.yaml").write_text(COMPOSE_APP_WORKER, encoding="utf-8")
            (repo_dir / "cloudhelm.project.json").write_text(
                json.dumps(DESCRIPTOR_APP_WORKER, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            (repo_dir / "Dockerfile").write_text(SAMPLE_DOCKERFILE, encoding="utf-8")
            (repo_dir / "app.py").write_text('VERSION = "A"\nFEATURE = "stable-a"\n', encoding="utf-8")
            _git_cmd(repo_dir, "add", ".")
            _git_cmd(repo_dir, "commit", "-qm", "release version A")
            commit_a = _git_cmd(repo_dir, "rev-parse", "HEAD")

            imp_a = _import_local_git_repo(hub, project_id, repo_dir, git_ref="main", key="g4-import-a")
            repo_id = imp_a.source_record.source.source_id
            srev_a_id = imp_a.source_revision_id
            assert imp_a.source_ref.revision == commit_a

            defn_a = _make_definition(
                COMPOSE_APP_WORKER,
                DESCRIPTOR_APP_WORKER,
                app_py='VERSION = "A"\nFEATURE = "stable-a"\n',
            )
            rel_a = _seed_release(
                hub,
                project_id,
                defn_a,
                tag="ops04-relA",
                repository_id=repo_id,
                source_revision_id=srev_a_id,
                source_commit=commit_a,
            )
            assert rel_a.task_id is None and rel_a.source_commit == commit_a

            # 主线继续推进到版本 B（包含仅主线可见的改动），并导入到托管裸仓库
            (repo_dir / "app.py").write_text(
                'VERSION = "B"\nFEATURE = "stable-a"\nMAIN_ONLY_FEATURE = "only-on-main-B"\n',
                encoding="utf-8",
            )
            _git_cmd(repo_dir, "add", "app.py")
            _git_cmd(repo_dir, "commit", "-qm", "advance main to version B")
            commit_b = _git_cmd(repo_dir, "rev-parse", "HEAD")
            assert commit_b != commit_a
            fetched_b = _fetch_local_git_repo(hub, project_id, repo_id, repo_dir, git_ref="main", key="g4-fetch-b")
            srev_b_id = fetched_b.source_revision_id
            defn_b = _make_definition(
                COMPOSE_APP_WORKER,
                DESCRIPTOR_APP_WORKER,
                app_py='VERSION = "B"\nFEATURE = "stable-a"\nMAIN_ONLY_FEATURE = "only-on-main-B"\n',
            )
            rel_b = _seed_release(
                hub,
                project_id,
                defn_b,
                tag="ops04-relB",
                repository_id=repo_id,
                source_revision_id=srev_b_id,
                source_commit=commit_b,
            )

            # 在 env-a 上部署版本 A（此时主线已在 B）
            env_a, target_a, tok_a = _create_target_and_env(hub, delivery_app, remote, project_id, "env-a")
            _, op_a, state_a = _deploy_release(
                api, remote, project_id, env_a, target_a, tok_a, rel_a.release_id, key="g4-deploy-a",
            )

            # 触发 api 异常容器故障
            state_a_down = state_a.model_copy(
                update={"services": {**state_a.services, "api": state_a.services["api"].model_copy(update={"state": "stopped"})}}
            )
            obs_down = _send_observation(remote, tok_a, target_a, env_a, state_a_down)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_a)
            with hub.api.control.connect() as db:
                inc_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_a))
            assert inc_id is not None
            checks.append("git_repo_version_a_no_task_and_main_at_version_b")

            # ---- 4.2 多轮只读调查（每轮独立 response_id，InvestigationView.items 完整留痕） ----
            inv_url = f"/api/projects/{project_id}/incidents/{inc_id}/investigation"
            inv_body = {"budget": {"amount": "2", "currency": "USD"}}
            inv1_resp = api.post(inv_url, json=inv_body, headers={"Idempotency-Key": "g4-inv-round-1"})
            assert inv1_resp.status_code == 202, inv1_resp.text
            inv1 = inv1_resp.json()
            assert inv1["response_id"] is not None
            res1 = _run_readonly_investigation_turn(
                agent_app, inv1["run_id"], requested_action="request_restart", evidence="第 1 轮调查发现 api 退出",
            )
            assert res1["state"] == "succeeded", res1

            inv2_resp = api.post(inv_url, json=inv_body, headers={"Idempotency-Key": "g4-inv-round-2"})
            assert inv2_resp.status_code == 202, inv2_resp.text
            inv2 = inv2_resp.json()
            assert inv2["response_id"] is not None and inv2["response_id"] != inv1["response_id"]
            assert inv2["run_id"] != inv1["run_id"]
            res2 = _run_readonly_investigation_turn(
                agent_app, inv2["run_id"], requested_action="request_repair", evidence="第 2 轮调查确认代码空指针需修复",
            )
            assert res2["state"] == "succeeded", res2

            inv_view = api.get(inv_url).json()
            assert len(inv_view["items"]) == 2
            assert [item["response_id"] for item in inv_view["items"]] == [inv1["response_id"], inv2["response_id"]]
            assert inv_view["latest_response_id"] == inv2["response_id"]
            assert inv_view["agent_requested_action"] == "request_repair"
            checks.append("multi_round_readonly_investigations_recorded")

            # ---- 4.3 重启服务（写入处置账本） ----
            _send_observation(remote, tok_a, target_a, env_a, state_a_down)
            rst_resp = api.post(
                f"/api/projects/{project_id}/environments/{env_a}/restarts",
                json={
                    "expected_environment_revision": state_a.environment_revision,
                    "services": ["api"],
                    "incident_id": inc_id,
                    "reason": "验证尝试重启 api",
                },
                headers={"Idempotency-Key": "g4-restart-1"},
            )
            assert rst_resp.status_code == 201, rst_resp.text
            rst_op = rst_resp.json()
            appr_rst = api.post(
                f"/api/projects/{project_id}/environments/{env_a}/restarts/{rst_op['operation_id']}/approve",
                json={"plan_digest": rst_op["plan_digest"]},
                headers={"Idempotency-Key": "g4-restart-1-appr"},
            )
            assert appr_rst.status_code == 200, appr_rst.text
            polled_r = remote.poll(
                SecretStr(tok_a),
                RemotePoll(executor_instance=target_a.executor_instance, generation=target_a.generation),
            )
            assert polled_r.kind == "restart" and polled_r.restart is not None
            _execute_restart_via_remote(remote, tok_a, target_a, polled_r.restart, state_a_down, status="succeeded")

            # ---- 4.4 对版本 A 发起无原任务修复：检查 RepairSource 无 original_task_id、分支起点严格为 commit_a 且不含 B 改动 ----
            obs_for_repair = _send_observation(remote, tok_a, target_a, env_a, state_a_down)
            src_resp = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/repair-source")
            assert src_resp.status_code == 200, src_resp.text
            repair_src = src_resp.json()
            assert "original_task_id" not in repair_src
            assert repair_src["release_id"] == rel_a.release_id
            assert repair_src["source_commit"] == commit_a and repair_src["source_commit"] != commit_b

            rep1_body = {
                "observation_id": obs_for_repair.observation_id,
                "acceptance_criteria": "修复版本 A 中 api 启动空指针异常并通过验证",
                "target_services": ["api"],
            }
            rep1_resp = api.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/repair",
                json=rep1_body,
                headers={"Idempotency-Key": "g4-repair-1"},
            )
            assert rep1_resp.status_code == 201, rep1_resp.text
            rep1 = rep1_resp.json()
            assert "original_task_id" not in rep1["source"]
            assert rep1["source"]["source_commit"] == commit_a
            assert rep1["maintenance_branch"].startswith("refs/heads/cloudhelm/repair-")

            # 核对托管裸仓库中该维护分支起点严格等于 commit_a，且不包含主线 B 的独立改动
            bare_dir = hub.directory / "git" / managed_repository_slot(imp_a.source_record.source)
            branch1_tip = _git_cmd(bare_dir, "rev-parse", rep1["maintenance_branch"])
            assert branch1_tip == commit_a
            branch1_app_py = _git_cmd(bare_dir, "show", f"{rep1['maintenance_branch']}:app.py")
            assert 'VERSION = "A"' in branch1_app_py and "MAIN_ONLY_FEATURE" not in branch1_app_py

            # 重复提交同一修复（同幂等键）-> 返回原任务
            rep1_replay = api.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/repair",
                json=rep1_body,
                headers={"Idempotency-Key": "g4-repair-1"},
            )
            assert rep1_replay.status_code == 201 and rep1_replay.json()["task_id"] == rep1["task_id"]
            assert rep1_replay.json()["response_id"] == rep1["response_id"]

            # 主动发起一次补充修复（新幂等键）-> 新 response_id、新维护分支与新任务，旧记录与进度均完整可查
            rep2_resp = api.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/repair",
                json={
                    "observation_id": obs_for_repair.observation_id,
                    "acceptance_criteria": "补充修复版本 A 配置解析边界异常",
                    "target_services": ["api"],
                },
                headers={"Idempotency-Key": "g4-repair-2"},
            )
            assert rep2_resp.status_code == 201, rep2_resp.text
            rep2 = rep2_resp.json()
            assert rep2["response_id"] != rep1["response_id"]
            assert rep2["task_id"] != rep1["task_id"]
            assert rep2["maintenance_branch"] != rep1["maintenance_branch"]
            assert _git_cmd(bare_dir, "rev-parse", rep2["maintenance_branch"]) == commit_a

            repairs_list = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/repairs").json()
            assert [item["task_id"] for item in repairs_list["items"]] == [rep1["task_id"], rep2["task_id"]]
            prog_before = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/repair-progress").json()
            assert len(prog_before["items"]) == 2
            assert [item["repair_task_id"] for item in prog_before["items"]] == [rep1["task_id"], rep2["task_id"]]
            assert prog_before["repair_task_id"] == rep2["task_id"]
            checks.append("standalone_repair_idempotent_and_multiple_repairs_on_version_a")

            # ---- 4.5 优先排队与应急预算支持多修复任务 ----
            for idx, r_item in enumerate((rep1, rep2), start=1):
                prio = api.post(
                    f"/api/projects/{project_id}/incidents/{inc_id}/priority",
                    json={"task_id": r_item["task_id"], "reason": f"故障修复任务 {idx} 优先排队", "minutes": 15},
                    headers={"Idempotency-Key": f"g4-prio-{idx}"},
                )
                assert prio.status_code == 201, prio.text
                pov = api.get(
                    f"/api/projects/{project_id}/incidents/{inc_id}/priority",
                    params={"task_id": r_item["task_id"]},
                ).json()
                assert pov["active"] is True and pov["approval"]["task_id"] == r_item["task_id"]

                bud_req = api.post(
                    f"/api/projects/{project_id}/incidents/{inc_id}/budgets",
                    json={
                        "task_id": r_item["task_id"],
                        "amount": "5",
                        "currency": "USD",
                        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                        "reason": f"修复任务 {idx} 应急预算",
                    },
                    headers={"Idempotency-Key": f"g4-bud-req-{idx}"},
                )
                assert bud_req.status_code == 201, bud_req.text
                bud_id = bud_req.json()["budget_id"]
                bud_dec = api.post(
                    f"/api/projects/{project_id}/incidents/{inc_id}/budgets/{bud_id}/decision",
                    json={"decision": "approved"},
                    headers={"Idempotency-Key": f"g4-bud-dec-{idx}"},
                )
                assert bud_dec.status_code == 200 and bud_dec.json()["status"] == "approved", bud_dec.text

            all_budgets = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/budgets").json()
            assert {b["task_id"] for b in all_budgets["items"]} == {rep1["task_id"], rep2["task_id"]}
            checks.append("priority_and_emergency_budgets_support_multiple_repair_tasks")

            # ---- 4.6 回合并任务单独留痕且不污染修复分支 ----
            # 在维护分支上提交一个真实修复提交（仅基于 commit_a，不含主线 B），再经 create_backmerge 创建独立回合并任务
            fix_worktree = hub.directory / f"fix-wt-{project_id}"
            _git_cmd(hub.directory, "clone", "--no-hardlinks", str(bare_dir), str(fix_worktree))
            _git_cmd(fix_worktree, "checkout", "-B", "repair-fix", commit_a)
            (fix_worktree / "app.py").write_text('VERSION = "A-hotfix-1"\nFEATURE = "stable-a"\n', encoding="utf-8")
            _git_cmd(fix_worktree, "add", "app.py")
            _git_cmd(fix_worktree, "commit", "-qm", "hotfix version A")
            fix_commit = _git_cmd(fix_worktree, "rev-parse", "HEAD")
            _git_cmd(fix_worktree, "push", "origin", f"HEAD:{rep1['maintenance_branch']}")
            assert _git_cmd(bare_dir, "rev-parse", "refs/heads/main") == commit_b
            assert _git_cmd(bare_dir, "rev-parse", rep1["maintenance_branch"]) == fix_commit

            # 在真实数据库事务内通过 merge_queue + create_backmerge 登记回合并任务与处置账本
            from modules.integration.merge_tables import merge_queue as mq_table

            entry_id = "mq-" + uuid4().hex
            with UnitOfWork(hub.api.normal) as uow:
                db = uow.connection
                task1_row = read_task(db, rep1["task_id"], for_update=True)
                rec_actor = actor_for_command(uow, rep1["command_id"])
                auth_dec = authorize_current(
                    uow, rec_actor, AuthoritativeResource(project_id, "project", project_id), "task.command",
                )
                entry_source = imp_a.source_record.source.model_copy(update={"target_branch": rep1["maintenance_branch"]})
                fake_entry = SimpleNamespace(
                    entry_id=entry_id,
                    project_id=project_id,
                    task_id=rep1["task_id"],
                    version=1,
                    source=entry_source,
                )
                db.execute(
                    insert(mq_table).values(
                        entry_id=entry_id,
                        project_id=project_id,
                        task_id=rep1["task_id"],
                        source_id=repo_id,
                        target_branch=rep1["maintenance_branch"],
                        state="merged",
                        record_json={
                            "entry_id": entry_id,
                            "task_id": rep1["task_id"],
                            "state": "merged",
                            "source": entry_source.model_dump(mode="json"),
                        },
                    )
                )
                create_backmerge(
                    uow,
                    rec_actor,
                    auth_dec,
                    task1_row,
                    fake_entry,
                    BackmergeSource(
                        incident_id=inc_id,
                        integrated_commit=fix_commit,
                        main_branch="refs/heads/main",
                        main_commit=commit_b,
                    ),
                )

            # 验证修复分支未被污染、主线未变、回合并任务单独留痕于 responses 与 repair-progress
            assert _git_cmd(bare_dir, "rev-parse", rep1["maintenance_branch"]) == fix_commit
            assert "MAIN_ONLY_FEATURE" not in _git_cmd(bare_dir, "show", f"{rep1['maintenance_branch']}:app.py")
            assert _git_cmd(bare_dir, "rev-parse", "refs/heads/main") == commit_b

            prog_after = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/repair-progress").json()
            prog_rep1 = next(item for item in prog_after["items"] if item["repair_task_id"] == rep1["task_id"])
            assert prog_rep1["integrated_commit"] == fix_commit
            assert prog_rep1["backmerge_task_id"] is not None and prog_rep1["backmerge_task_id"] != rep1["task_id"]
            bm_task_id = prog_rep1["backmerge_task_id"]

            # ---- 4.7 GET /incidents/{id}/responses 与 IncidentDetail.responses 按时间列出全部处置并实时查各自状态 ----
            resp_list = api.get(f"/api/projects/{project_id}/incidents/{inc_id}/responses").json()["items"]
            detail_resp = api.get(f"/api/projects/{project_id}/incidents/{inc_id}").json()
            assert detail_resp["responses"] == resp_list
            kinds_order = [item["kind"] for item in resp_list]
            assert kinds_order == ["investigation", "investigation", "restart", "repair", "repair", "backmerge"], kinds_order
            assert [item["live_status"] for item in resp_list[:3]] == ["succeeded", "succeeded", "succeeded"]
            assert resp_list[3]["target_id"] == rep1["task_id"] and resp_list[3]["live_status"] == "draft"
            assert resp_list[4]["target_id"] == rep2["task_id"] and resp_list[4]["live_status"] == "draft"
            assert resp_list[5]["target_id"] == bm_task_id and resp_list[5]["live_status"] == "draft"
            checks.append("unified_responses_ledger_and_backmerge_isolation")

            # ---- 4.8 混合版本环境按 target_services 定位唯一已核验 Release，来源不明或跨多版本拒绝且不拿主线顶替 ----
            env_mix, target_mix, tok_mix = _create_target_and_env(hub, delivery_app, remote, project_id, "env-mix")
            _, op_mix_a, state_mix_a = _deploy_release(
                api, remote, project_id, env_mix, target_mix, tok_mix, rel_a.release_id, key="g4-mix-a",
            )
            _, op_mix_b, state_mix_b = _deploy_release(
                api, remote, project_id, env_mix, target_mix, tok_mix, rel_b.release_id, key="g4-mix-b",
            )
            # 构造真实的应急交还混合运行态：api 来自版本 A（op_mix_a），worker 来自版本 B（op_mix_b）
            mixed_state = EnvironmentState(
                environment_revision=state_mix_b.environment_revision,
                release_id=None,
                config_revision_id=None,
                services={
                    "api": state_mix_a.services["api"].model_copy(update={"state": "stopped"}),
                    "worker": state_mix_b.services["worker"].model_copy(update={"state": "running"}),
                },
            )
            handback_op_id = "em-handback-" + uuid4().hex[:16]
            recorded_mix, receipt_mix = _build_emergency_events(
                maintenance_id=handback_op_id,
                target=target_mix,
                binding_id=env_mix,
                original_operation_id=op_mix_b,
                recovery_operation_id=handback_op_id,
                before_state=state_mix_b,
                after_state=mixed_state,
            )
            with _maint_uow(fixture) as uow:
                cmd_mix = uow.connection.scalar(
                    select(event_log.c.command_id).where(event_log.c.project_id == project_id).limit(1)
                )
                append_event(
                    uow.connection,
                    command_id=cmd_mix,
                    project_id=project_id,
                    aggregate_kind="maintenance",
                    aggregate_id=handback_op_id,
                    aggregate_version=1,
                    event_id=handback_op_id + "-reported",
                    event_type="maintenance.reported",
                    schema_version="maintenance-report-r1",
                    payload=recorded_mix,
                )
                append_event(
                    uow.connection,
                    command_id=cmd_mix,
                    project_id=project_id,
                    aggregate_kind="maintenance",
                    aggregate_id=handback_op_id,
                    aggregate_version=2,
                    event_id=handback_op_id + "-reported-unlocked",
                    event_type="maintenance.unlocked",
                    schema_version="maintenance-receipt-r1",
                    correlation_id=handback_op_id + "-reported",
                    payload=receipt_mix,
                )
                uow.connection.execute(
                    update(environment_bindings)
                    .where(environment_bindings.c.binding_id == env_mix)
                    .values(
                        confirmed_state_source="emergency_handback",
                        confirmed_operation_id=handback_op_id,
                        confirmed_release_id=None,
                        confirmed_config_revision_id=None,
                    )
                )
            obs_mix = _send_observation(remote, tok_mix, target_mix, env_mix, mixed_state)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_mix)
            with hub.api.control.connect() as db:
                mix_inc_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_mix))
            assert mix_inc_id is not None

            # 指定单一服务 api -> 精准定位到版本 A（rel_a / commit_a），绝不拿主线 B 顶替
            src_mix_api = api.get(
                f"/api/projects/{project_id}/incidents/{mix_inc_id}/repair-source",
                params=[("services", "api")],
            )
            assert src_mix_api.status_code == 200, src_mix_api.text
            assert src_mix_api.json()["release_id"] == rel_a.release_id
            assert src_mix_api.json()["source_commit"] == commit_a

            # 指定单一服务 worker -> 精准定位到版本 B（rel_b / commit_b）
            src_mix_worker = api.get(
                f"/api/projects/{project_id}/incidents/{mix_inc_id}/repair-source",
                params=[("services", "worker")],
            )
            assert src_mix_worker.status_code == 200, src_mix_worker.text
            assert src_mix_worker.json()["release_id"] == rel_b.release_id
            assert src_mix_worker.json()["source_commit"] == commit_b

            # 指定跨多版本服务 api + worker -> 必须拒绝（409 repair_services_multiple_releases）
            src_mix_both = api.get(
                f"/api/projects/{project_id}/incidents/{mix_inc_id}/repair-source",
                params=[("services", "api"), ("services", "worker")],
            )
            assert src_mix_both.status_code == 409 and src_mix_both.json()["code"] == "repair_services_multiple_releases"

            # 来源不明（无有效 operation_id / 漂移镜像）-> 拒绝 repair_source_unverified，不拿主线顶替
            unverified_state = EnvironmentState(
                environment_revision=state_mix_b.environment_revision,
                services={
                    "api": state_mix_a.services["api"].model_copy(
                        update={"state": "stopped", "operation_id": None, "release_id": None}
                    ),
                    "worker": state_mix_b.services["worker"],
                },
            )
            _send_observation(remote, tok_mix, target_mix, env_mix, unverified_state)
            src_unverified = api.get(
                f"/api/projects/{project_id}/incidents/{mix_inc_id}/repair-source",
                params=[("services", "api")],
            )
            assert src_unverified.status_code == 409 and src_unverified.json()["code"] == "repair_source_unverified", (
                src_unverified.status_code, src_unverified.text,
            )
            checks.append("mixed_version_target_services_resolution_and_rejection")

            # ---- 4.9 权限撤销与线上来源变化时拒绝写入 ----
            # 1) 线上来源变化：env_a 切到新状态（worker 变为 stopped）导致旧 observation_id 对应现场已变 -> 409 repair_source_changed
            changed_state_a = state_a_down.model_copy(
                update={"services": {**state_a_down.services, "worker": state_a_down.services["worker"].model_copy(update={"state": "stopped"})}}
            )
            _send_observation(remote, tok_a, target_a, env_a, changed_state_a)
            stale_rep = api.post(
                f"/api/projects/{project_id}/incidents/{inc_id}/repair",
                json={
                    "observation_id": obs_for_repair.observation_id,
                    "acceptance_criteria": "使用过期观测号尝试修复应被拒",
                    "target_services": ["api"],
                },
                headers={"Idempotency-Key": "g4-repair-stale-obs"},
            )
            assert stale_rep.status_code == 409 and stale_rep.json()["code"] == "repair_source_changed", (
                stale_rep.status_code, stale_rep.text,
            )

            # 2) 协作者权限撤销后拒绝写入 -> 403 permission_denied
            maint_eng = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
            try:
                maint = IdentityMaintenance(maint_eng)
                maint.create_user(CreateUserRequest(user_id="ops-collab", display_name="运维协作者"))
                collab_sess = maint.issue_session(
                    IssueSessionRequest(
                        user_id="ops-collab",
                        credential_file=str(fixture.runtime_dir / "ops-collab-session"),
                    )
                )
            finally:
                maint_eng.dispose()
            proj_app = ProjectApplication(hub.api.normal)
            proj_view = api.get(f"/api/projects/{project_id}").json()
            gr = proj_app.grant_role(
                hub.actor,
                project_id,
                GrantProjectRoleRequest(
                    expected_project_revision=proj_view["revision"],
                    expected_permission_revision=proj_view["permission_revision"],
                    user_id="ops-collab",
                    role="deployment_approver",
                    actions=("resource.read", "incident.respond", "incident.request"),
                ),
                idempotency_key="g4-grant-collab",
            )
            assert gr.status_code == 200, gr.body
            rv = proj_app.revoke_role(
                hub.actor,
                project_id,
                RevokeProjectRoleRequest(
                    expected_project_revision=gr.body.project.revision,
                    expected_permission_revision=gr.body.project.permission_revision,
                    binding_id=gr.body.role_binding.binding_id,
                ),
                idempotency_key="g4-revoke-collab",
            )
            assert rv.status_code == 200, rv.body

            fresh_obs_a = _send_observation(remote, tok_a, target_a, env_a, state_a_down)
            actor_box["actor"] = _authenticated_actor("ops-collab", collab_sess.session_id, 1)
            try:
                denied_rep = api.post(
                    f"/api/projects/{project_id}/incidents/{inc_id}/repair",
                    json={
                        "observation_id": fresh_obs_a.observation_id,
                        "acceptance_criteria": "撤权后发起修复必须被拒",
                        "target_services": ["api"],
                    },
                    headers={"Idempotency-Key": "g4-repair-revoked-actor"},
                )
                assert denied_rep.status_code == 403 and denied_rep.json()["code"] == "permission_denied", (
                    denied_rep.status_code, denied_rep.text,
                )
            finally:
                actor_box["actor"] = hub.actor
            checks.append("revoked_permission_and_changed_live_source_rejected")

    return {"group": "investigation_repair_and_backmerge", "ok": True, "checks": checks}


# ==============================================================================
# 组 5（自动处置与安全边界）：故障自动处置、限额继承、修复重上与超限停手
# ==============================================================================


def _latest_autopilot_job(engine, action: str, subject_id: str) -> str | None:
    with engine.connect() as db:
        return db.scalar(
            select(autopilot_jobs.c.workflow_id)
            .where(autopilot_jobs.c.action == action, autopilot_jobs.c.subject_id == subject_id)
            .order_by(autopilot_jobs.c.created_at.desc(), autopilot_jobs.c.workflow_id.desc())
            .limit(1)
        )


def run_group5_automated_remediation_boundaries(hub, fixture) -> dict:
    checks: list[str] = []
    register_operations_autopilot_handlers()
    delivery_app = DeliveryApplication(hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    agent_app = agent_runtime_mod.AgentRuntimeApplication(
        hub.worker.normal, hub.client, control_engine=hub.worker.control,
    )

    with (
        _offline_delivery_patches(),
        engineering(hub) as eng_worker,
        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_worker.registry),
    ):
        eng_worker.registry.registration = SimpleNamespace(storage=eng_worker.registry.storage)
        ap_runtime = AutopilotRuntime(
            hub.worker.normal,
            hub.worker.control,
            hub.client,
            tasks=hub.tasks,
            engineering=eng_worker,
            agent_runtime=hub.agents,
        )
        api_client, _ = _build_api_client(
            hub, delivery_app=delivery_app, engineering_registration=eng_worker.registry.registration,
        )
        with closing(api_client) as api:
            # ==================================================================
            # 场景 1（自动重启恢复）：request_restart -> 自动 approved 重启（不代填 ack）-> 恢复窗口 -> auto_close
            # ==================================================================
            proj_restart = "auto_remed-restart"
            _create_project(
                hub,
                proj_restart,
                "自动重启验证",
                automation=ProjectAutomationSettings(
                    default_budget_amount="5",
                    default_budget_currency="USD",
                    max_auto_rework_attempts=2,
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="environment",
                        incident_actions=("investigate", "restart"),
                        auto_close_resolved_incidents=True,
                    ),
                ),
            )
            _configure_offline_model(hub, proj_restart, config_id="auto_remed-m1")
            defn1 = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER)
            rel1 = _seed_release(hub, proj_restart, defn1, tag="auto_remed-r1")
            env1, t1, tok1 = _create_target_and_env(hub, delivery_app, remote, proj_restart, "env-r1")
            plan1_id, _, st1 = _deploy_release(api, remote, proj_restart, env1, t1, tok1, rel1.release_id, key="g5-s1-dep")
            _set_preauth(
                hub, proj_restart, env1,
                expected_revision=0,
                source_id=rel1.repository_id,
                actions=("deploy", "restart"),
                configuration_plan_id=plan1_id,
                key="g5-s1-preauth",
            )
            ch1 = _create_webhook_channel(api, proj_restart, env1, name="G5-S1 渠道", secret=None, signing_mode="none")
            _save_notification_policy(api, proj_restart, env1, channel_ids=(ch1,), key="g5-s1-npol")

            # 配置 30s 业务探针并制造容器停机故障
            rp1 = api.post(
                f"/api/projects/{proj_restart}/environments/{env1}/probes",
                json=ProbeSettings(
                    probe_key="api-p",
                    source="external_http",
                    service="api",
                    port=8080,
                    path="/health",
                    external_url="http://127.0.0.1:19101",
                    interval_seconds=30,
                    timeout_seconds=5,
                    failure_threshold=2,
                    recovery_seconds=30,
                ).model_dump(mode="json"),
                headers={"Idempotency-Key": "g5-s1-probe"},
            )
            assert rp1.status_code == 201, rp1.text
            restart_probe_id = rp1.json()["policy_id"]

            st1_down = st1.model_copy(
                update={"services": {**st1.services, "api": st1.services["api"].model_copy(update={"state": "stopped"})}}
            )
            t_s1 = _db_now(hub.worker.normal) - timedelta(milliseconds=50)
            _sync_obs_at(remote, tok1, t1, env1, st1_down, t_s1)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env1, client=hub.client, now=t_s1)
            with hub.api.control.connect() as db:
                inc1_id = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env1))
            assert inc1_id is not None

            # 1) 自动调查入队并运行 -> 建议 request_restart -> 同事务入队 incident.auto_remediate
            wf_inv1 = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc1_id)
            assert wf_inv1 is not None
            inv1_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv1, runtime=ap_runtime)
            assert inv1_out["reason_code"] == "incident_investigation_queued", inv1_out
            inv1_run_id = api.get(f"/api/projects/{proj_restart}/incidents/{inc1_id}/investigation").json()["run_id"]
            assert _run_readonly_investigation_turn(
                agent_app, inv1_run_id, requested_action="request_restart", service="api",
            )["state"] == "succeeded"

            # 2) 运行 incident.auto_remediate -> 自动创建 approved 重启单，绝不代填 acknowledged_at
            wf_rem1 = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc1_id)
            assert wf_rem1 is not None
            rem1_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem1, runtime=ap_runtime)
            assert rem1_out == {"workflow_id": wf_rem1, "state": "waiting_external", "reason_code": "auto_restart_queued"}, rem1_out

            d_s1_mid = api.get(f"/api/projects/{proj_restart}/incidents/{inc1_id}").json()
            assert d_s1_mid["incident"]["acknowledged_at"] is None, "auto remediation must not forge acknowledged_at"
            assert d_s1_mid["remediation"]["restart_count"] == 1 and d_s1_mid["remediation"]["status"] == "waiting_action"

            # 3) Remote 领取并完成重启 -> 连续通过 30s 恢复窗口 -> 自动 resolved 并因 auto_close_resolved_incidents=True 自动 closed
            polled_s1 = remote.poll(SecretStr(tok1), RemotePoll(executor_instance=t1.executor_instance, generation=1))
            assert polled_s1.kind == "restart" and polled_s1.restart is not None
            _execute_restart_via_remote(remote, tok1, t1, polled_s1.restart, st1_down, status="succeeded")

            t_rec0 = _db_now(hub.worker.normal) + timedelta(seconds=5)
            with _maint_uow(fixture) as uow:
                uow.connection.execute(
                    update(probe_schedules)
                    .where(probe_schedules.c.binding_id == env1, probe_schedules.c.enabled.is_(True))
                    .values(next_scheduled_at=t_rec0)
                )
            for offset in (0, 30, 60):
                cur = t_rec0 + timedelta(seconds=offset)
                obs_cur = _sync_obs_at(remote, tok1, t1, env1, st1, cur)
                # 同步回报自动启用的机内 TCP 探针（如 auto-api-tcp-8080）与手动配置的机外 HTTP 探针（api-p）
                with UnitOfWork(hub.worker.normal) as uow:
                    int_jobs, _ = next_remote_probes(
                        uow.connection,
                        t1.installation_id,
                        cur,
                        executor_instance=t1.executor_instance,
                        generation=t1.generation,
                    )
                    if int_jobs:
                        record_remote_probes(
                            uow.connection,
                            env1,
                            obs_cur,
                            tuple(
                                ProbeReport(
                                    job=j,
                                    observed_at=cur,
                                    result=ProbeResult(
                                        status_code=200 if j.settings.kind == "http" else None,
                                        duration_ms=5,
                                        passed=True,
                                        reason="ok",
                                    ),
                                )
                                for j in int_jobs
                            ),
                            client=hub.client,
                            now=cur,
                        )
                _run_external_step(hub, env1, "api-p", cur, _probe_ok(), client=hub.client)

            d_s1_done = api.get(f"/api/projects/{proj_restart}/incidents/{inc1_id}").json()
            assert d_s1_done["incident"]["status"] == "closed", d_s1_done["incident"]
            assert d_s1_done["incident"]["resolved_at"] is not None and d_s1_done["incident"]["closed_at"] is not None
            checks.append("auto_restart_without_forged_ack_and_auto_close_after_recovery_window")

            # ==================================================================
            # 场景 2（自动回滚边界）：安全历史版本自动回滚 + 迁移风险/配置缺项 waiting_human + 数据恢复/本机应急绝不自动
            # ==================================================================
            # 2a. 契约边界：restore 和 emergency 绝不允许写入预授权或项目自动处置策略
            for forbidden_action in ("restore", "emergency"):
                try:
                    EnvironmentScope(
                        source_id=rel1.repository_id,
                        target_branch="refs/heads/main",
                        actions=(forbidden_action,),  # type: ignore[arg-type]
                        resources=DEFAULT_QUOTA,
                        migration="none",
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                    )
                    raise AssertionError(f"{forbidden_action} should not be allowed in EnvironmentScope")
                except ValidationError:
                    pass
                try:
                    DeliveryPolicy(incident_actions=(forbidden_action,))  # type: ignore[arg-type]
                    raise AssertionError(f"{forbidden_action} should not be allowed in DeliveryPolicy")
                except ValidationError:
                    pass

            proj_rollback = "auto_remed-rollback"
            _create_project(
                hub,
                proj_rollback,
                "自动回滚与安全边界验证",
                automation=ProjectAutomationSettings(
                    default_budget_amount="5",
                    default_budget_currency="USD",
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "rollback"),
                    ),
                ),
            )
            _configure_offline_model(hub, proj_rollback, config_id="auto_remed-m2")

            # 2b. 安全历史版本预授权自动回滚：V1 -> V2（无迁移风险、配置兼容），调查建议 request_rollback -> 自动批准回滚计划
            defn_safe_v1 = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER, app_py='V="1"\n')
            defn_safe_v2 = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER, app_py='V="2"\n')
            rel_safe_v1 = _seed_release(hub, proj_rollback, defn_safe_v1, tag="rb-safe-v1")
            rel_safe_v2 = _seed_release(
                hub, proj_rollback, defn_safe_v2, tag="rb-safe-v2", repository_id=rel_safe_v1.repository_id,
            )
            env_rb_ok, t_rb_ok, tok_rb_ok = _create_target_and_env(hub, delivery_app, remote, proj_rollback, "env-rb-ok")
            plan_rb_v1, _, _ = _deploy_release(api, remote, proj_rollback, env_rb_ok, t_rb_ok, tok_rb_ok, rel_safe_v1.release_id, key="g5-rb-v1")
            plan_rb_v2, _, st_rb_v2 = _deploy_release(api, remote, proj_rollback, env_rb_ok, t_rb_ok, tok_rb_ok, rel_safe_v2.release_id, key="g5-rb-v2")
            _set_preauth(
                hub, proj_rollback, env_rb_ok,
                expected_revision=0,
                source_id=rel_safe_v1.repository_id,
                actions=("deploy", "rollback"),
                configuration_plan_id=plan_rb_v2,
                key="g5-rb-preauth",
            )
            ch_rb_ok = _create_webhook_channel(api, proj_rollback, env_rb_ok, name="G5-RB-OK", secret=None, signing_mode="none")
            _save_notification_policy(api, proj_rollback, env_rb_ok, channel_ids=(ch_rb_ok,), key="g5-rb-ok-npol")

            st_rb_down = st_rb_v2.model_copy(
                update={"services": {**st_rb_v2.services, "api": st_rb_v2.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _send_observation(remote, tok_rb_ok, t_rb_ok, env_rb_ok, st_rb_down)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_rb_ok, client=hub.client)
            with hub.api.control.connect() as db:
                inc_rb_ok = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_rb_ok))
            wf_inv_rb = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_rb_ok)
            run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv_rb, runtime=ap_runtime)
            inv_rb_run = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_rb_ok}/investigation").json()["run_id"]
            assert _run_readonly_investigation_turn(
                agent_app, inv_rb_run, requested_action="request_rollback", service="api",
            )["state"] == "succeeded"

            wf_rem_rb = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_rb_ok)
            rem_rb_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_rb, runtime=ap_runtime)
            assert rem_rb_out["reason_code"] == "auto_rollback_queued", rem_rb_out
            polled_rb = remote.poll(SecretStr(tok_rb_ok), RemotePoll(executor_instance=t_rb_ok.executor_instance, generation=1))
            assert polled_rb.kind == "deployment" and polled_rb.deployment is not None
            assert polled_rb.deployment.plan.release_id == rel_safe_v1.release_id
            d_rb_ok = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_rb_ok}").json()
            assert d_rb_ok["remediation"]["rollback_count"] == 1
            assert any(r["kind"] == "rollback" and r["origin"] == "automatic" for r in d_rb_ok["responses"])

            # 2c. 迁移风险拦截：V1(0001) -> V2(0001, 0002)，自动回滚停在 waiting_human 并发 remediation_stopped 告警
            defn_mig_v1 = _make_definition(
                COMPOSE_WITH_DB_MIGRATION,
                DESCRIPTOR_WITH_DB_MIGRATION,
                migrations={"migrations/versions/0001.py": MIGRATION_0001},
            )
            defn_mig_v2 = _make_definition(
                COMPOSE_WITH_DB_MIGRATION,
                DESCRIPTOR_WITH_DB_MIGRATION,
                migrations={
                    "migrations/versions/0001.py": MIGRATION_0001,
                    "migrations/versions/0002.py": MIGRATION_0002,
                },
            )
            rel_mig_v1 = _seed_release(
                hub, proj_rollback, defn_mig_v1, tag="rb-mig-suite", seed_salt="rb-mig-v1",
                role_salts={"postgres": "shared-pg-g5", "api": "api-mig-v1"},
                repository_id=rel_safe_v1.repository_id,
            )
            rel_mig_v2 = _seed_release(
                hub, proj_rollback, defn_mig_v2, tag="rb-mig-suite", seed_salt="rb-mig-v2",
                role_salts={"postgres": "shared-pg-g5", "api": "api-mig-v2"},
                repository_id=rel_safe_v1.repository_id,
            )
            env_rb_mig, t_rb_mig, tok_rb_mig = _create_target_and_env(hub, delivery_app, remote, proj_rollback, "env-rb-mig")
            mig_secs = {}
            for slot, val in (("DB_PASS", "pgpass-g5"), ("APP_DB_URL", "postgresql://appuser:pgpass-g5@postgres:5432/appdb")):
                sr = api.post(
                    f"/api/projects/{proj_rollback}/environments/{env_rb_mig}/secrets",
                    json={"name": slot, "kind": "env", "value": val},
                )
                assert sr.status_code == 201, sr.text
                mig_secs[slot] = sr.json()["secret_ref"]
            _deploy_release(api, remote, proj_rollback, env_rb_mig, t_rb_mig, tok_rb_mig, rel_mig_v1.release_id, key="g5-mig-v1", secret_refs=mig_secs)
            plan_mig_v2, op_mig_v2, st_mig_v2 = _deploy_release(
                api, remote, proj_rollback, env_rb_mig, t_rb_mig, tok_rb_mig, rel_mig_v2.release_id, key="g5-mig-v2", secret_refs=mig_secs,
            )
            _set_preauth(
                hub, proj_rollback, env_rb_mig,
                expected_revision=0,
                source_id=rel_safe_v1.repository_id,
                actions=("deploy", "rollback"),
                configuration_plan_id=plan_mig_v2,
                migration="alembic",
                key="g5-mig-preauth",
            )
            ch_mig = _create_webhook_channel(api, proj_rollback, env_rb_mig, name="G5-MIG", secret=None, signing_mode="none")
            _save_notification_policy(api, proj_rollback, env_rb_mig, channel_ids=(ch_mig,), key="g5-mig-npol")

            st_mig_down = st_mig_v2.model_copy(
                update={"services": {**st_mig_v2.services, "api": st_mig_v2.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _send_observation(remote, tok_rb_mig, t_rb_mig, env_rb_mig, st_mig_down)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_rb_mig, client=hub.client)
            with hub.api.control.connect() as db:
                inc_mig = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_rb_mig))
            wf_inv_mig = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_mig)
            run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv_mig, runtime=ap_runtime)
            inv_mig_run = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_mig}/investigation").json()["run_id"]
            assert _run_readonly_investigation_turn(
                agent_app, inv_mig_run, requested_action="request_rollback", service="api",
            )["state"] == "succeeded"
            wf_rem_mig = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_mig)
            rem_mig_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_mig, runtime=ap_runtime)
            assert rem_mig_out["state"] == "waiting_user", rem_mig_out
            assert rem_mig_out["reason_code"] == "rollback_migration_risk_confirmation_required", rem_mig_out
            d_mig = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_mig}").json()
            assert d_mig["remediation"]["status"] == "waiting_human"
            assert d_mig["remediation"]["pending_todo_kind"] == "rollback_migration_risk_confirmation_required"
            assert any(n["change"] == "remediation_stopped" for n in d_mig["notifications"])

            # 2d. 配置缺项拦截：V1 需必填旧密钥（已在环境撤销）-> 自动回滚停在 waiting_human 并发 remediation_stopped
            defn_sec_v1 = _make_definition(COMPOSE_WITH_OLD_REQUIRED_SECRET, DESCRIPTOR_APP_WORKER)
            defn_sec_v2 = _make_definition(COMPOSE_WITHOUT_OLD_SECRET, DESCRIPTOR_APP_WORKER)
            rel_sec_v1 = _seed_release(hub, proj_rollback, defn_sec_v1, tag="rb-sec-v1", repository_id=rel_safe_v1.repository_id)
            rel_sec_v2 = _seed_release(hub, proj_rollback, defn_sec_v2, tag="rb-sec-v2", repository_id=rel_safe_v1.repository_id)
            env_rb_cfg, t_rb_cfg, tok_rb_cfg = _create_target_and_env(hub, delivery_app, remote, proj_rollback, "env-rb-cfg")
            sec_old = api.post(
                f"/api/projects/{proj_rollback}/environments/{env_rb_cfg}/secrets",
                json={"name": "LEGACY_SECRET", "kind": "env", "value": "old-secret-v1"},
            )
            assert sec_old.status_code == 201, sec_old.text
            old_sec_ref = sec_old.json()["secret_ref"]
            old_sec_id = sec_old.json()["secret_version_id"]
            _deploy_release(
                api, remote, proj_rollback, env_rb_cfg, t_rb_cfg, tok_rb_cfg, rel_sec_v1.release_id,
                key="g5-cfg-v1", secret_refs={"LEGACY_SECRET": old_sec_ref},
            )
            plan_sec_v2, _, st_sec_v2 = _deploy_release(
                api, remote, proj_rollback, env_rb_cfg, t_rb_cfg, tok_rb_cfg, rel_sec_v2.release_id, key="g5-cfg-v2",
            )
            # 撤销旧密钥使回滚至 V1 缺少必填密钥槽位
            rev_old = api.post(
                f"/api/projects/{proj_rollback}/environments/{env_rb_cfg}/secrets/{old_sec_id}/revoke",
                json={},
                headers={"Idempotency-Key": "g5-revoke-old-secret"},
            )
            assert rev_old.status_code == 200, rev_old.text
            _set_preauth(
                hub, proj_rollback, env_rb_cfg,
                expected_revision=0,
                source_id=rel_safe_v1.repository_id,
                actions=("deploy", "rollback"),
                configuration_plan_id=plan_sec_v2,
                key="g5-cfg-preauth",
            )
            ch_cfg = _create_webhook_channel(api, proj_rollback, env_rb_cfg, name="G5-CFG", secret=None, signing_mode="none")
            _save_notification_policy(api, proj_rollback, env_rb_cfg, channel_ids=(ch_cfg,), key="g5-cfg-npol")

            st_cfg_down = st_sec_v2.model_copy(
                update={"services": {**st_sec_v2.services, "api": st_sec_v2.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _send_observation(remote, tok_rb_cfg, t_rb_cfg, env_rb_cfg, st_cfg_down)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_rb_cfg, client=hub.client)
            with hub.api.control.connect() as db:
                inc_cfg = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_rb_cfg))
            wf_inv_cfg = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_cfg)
            run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv_cfg, runtime=ap_runtime)
            inv_cfg_run = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_cfg}/investigation").json()["run_id"]
            assert _run_readonly_investigation_turn(
                agent_app, inv_cfg_run, requested_action="request_rollback", service="api",
            )["state"] == "succeeded"
            wf_rem_cfg = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_cfg)
            rem_cfg_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_cfg, runtime=ap_runtime)
            assert rem_cfg_out["state"] == "waiting_user"
            assert rem_cfg_out["reason_code"] == "deployment_configuration_required", rem_cfg_out
            d_cfg = api.get(f"/api/projects/{proj_rollback}/incidents/{inc_cfg}").json()
            assert d_cfg["remediation"]["status"] == "waiting_human"
            assert d_cfg["remediation"]["pending_todo_kind"] == "deployment_configuration_required"
            assert any(n["change"] == "remediation_stopped" for n in d_cfg["notifications"])

            # 2e. 存在结果不明的数据恢复或本机应急锁定 -> 立即停在 waiting_human 不做自动写入
            with _maint_uow(fixture) as uow:
                from modules.maintenance.tables import environment_backups

                # 登记一条测试备份和 status="unknown" 的 restore 记录
                cmd_any = uow.connection.scalar(
                    select(event_log.c.command_id).where(event_log.c.project_id == proj_rollback).limit(1)
                )
                bk_id = "bk-" + uuid4().hex[:16]
                rst_id = "rst-" + uuid4().hex[:16]
                uow.connection.execute(
                    insert(environment_backups).values(
                        backup_id=bk_id, project_id=proj_rollback, binding_id=env_rb_cfg,
                        operation_id="op-" + bk_id, status="succeeded", manifest_json={},
                        command_id=cmd_any, created_by="owner",
                    )
                )
                uow.connection.execute(
                    insert(environment_restores).values(
                        restore_id=rst_id, backup_id=bk_id, project_id=proj_rollback, binding_id=env_rb_cfg,
                        operation_id="op-" + rst_id, status="unknown", plan_json={}, command_id=cmd_any,
                    )
                )
            with UnitOfWork(hub.worker.normal) as uow:
                wf_rst_unk = enqueue_auto_remediation(
                    uow.connection, client=hub.client, project_id=proj_rollback, incident_id=inc_cfg,
                    trigger_key="check-unknown-restore", command_id=None,
                )
            rst_unk_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rst_unk, runtime=ap_runtime)
            assert rst_unk_out["reason_code"] == "manual_intervention_required"
            assert api.get(f"/api/projects/{proj_rollback}/incidents/{inc_cfg}").json()["remediation"]["stop_reason"] == "restore_result_unknown"

            # 登记一条未交还的本机应急维护事件 -> emergency_maintenance_active 拦截
            recorded_em, _ = _build_emergency_events(
                maintenance_id="maint-g5-em",
                target=t_rb_mig,
                binding_id=env_rb_mig,
                original_operation_id=op_mig_v2,
                recovery_operation_id="em-rec-g5-em",
                before_state=st_mig_v2,
                after_state=st_mig_down,
            )
            with _maint_uow(fixture) as uow:
                cmd_any2 = uow.connection.scalar(
                    select(event_log.c.command_id).where(event_log.c.project_id == proj_rollback).limit(1)
                )
                append_event(
                    uow.connection,
                    command_id=cmd_any2,
                    project_id=proj_rollback,
                    aggregate_kind="emergency_maintenance",
                    aggregate_id="maint-g5-em",
                    aggregate_version=1,
                    event_id="maint-g5-em-reported",
                    event_type="maintenance.reported",
                    schema_version="maintenance-report-r1",
                    payload=recorded_em,
                )
            with UnitOfWork(hub.worker.normal) as uow:
                wf_em = enqueue_auto_remediation(
                    uow.connection, client=hub.client, project_id=proj_rollback, incident_id=inc_mig,
                    trigger_key="check-emergency-active", command_id=None,
                )
            em_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_em, runtime=ap_runtime)
            assert em_out["reason_code"] == "manual_intervention_required"
            assert api.get(f"/api/projects/{proj_rollback}/incidents/{inc_mig}").json()["remediation"]["stop_reason"] == "emergency_maintenance_active"
            checks.append("auto_rollback_safe_and_migration_config_restore_emergency_boundaries")

            # ==================================================================
            # 场景 3（自动修复重上与防越权）+ 场景 4（监测断连、冲突拦截、返工/预算超限与费用未知停手）
            # ==================================================================
            p3 = "auto_remed-repair"
            _create_project(
                hub,
                p3,
                "自动修复重上、防越权与超限停手",
                automation=ProjectAutomationSettings(
                    default_budget_amount="1.5",
                    default_budget_currency="USD",
                    max_auto_rework_attempts=2,
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "repair"),
                    ),
                ),
            )
            _configure_offline_model(hub, p3, config_id="auto_remed-m3")

            repo3_dir = hub.directory / f"repo-{p3}"
            repo3_dir.mkdir(parents=True, exist_ok=True)
            _git_cmd(repo3_dir, "init", "-b", "main")
            (repo3_dir / "compose.yaml").write_text(COMPOSE_APP_WORKER, encoding="utf-8")
            (repo3_dir / "cloudhelm.project.json").write_text(
                json.dumps(DESCRIPTOR_APP_WORKER, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            (repo3_dir / "Dockerfile").write_text(SAMPLE_DOCKERFILE, encoding="utf-8")
            (repo3_dir / "app.py").write_text('VERSION = "A"\n', encoding="utf-8")
            _git_cmd(repo3_dir, "add", ".")
            _git_cmd(repo3_dir, "commit", "-qm", "auto_remed version A")
            commit3_a = _git_cmd(repo3_dir, "rev-parse", "HEAD")

            imp3 = _import_local_git_repo(hub, p3, repo3_dir, git_ref="main", key="g5-s3-imp")
            repo3_id = imp3.source_record.source.source_id
            defn3_a = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER, app_py='VERSION = "A"\n')
            rel3_a = _seed_release(
                hub, p3, defn3_a, tag="auto_remed-relA",
                repository_id=repo3_id, source_revision_id=imp3.source_revision_id, source_commit=commit3_a,
            )

            env_fail, t_fail, tok_fail = _create_target_and_env(hub, delivery_app, remote, p3, "env-fail")
            env_other, t_other, tok_other = _create_target_and_env(hub, delivery_app, remote, p3, "env-other")
            plan_fail_a, _, st_fail = _deploy_release(api, remote, p3, env_fail, t_fail, tok_fail, rel3_a.release_id, key="g5-fail-a")
            plan_other_a, _, st_other = _deploy_release(api, remote, p3, env_other, t_other, tok_other, rel3_a.release_id, key="g5-other-a")

            # 两个环境均开启 deploy + repair 预授权，以检验防越权逻辑
            grant_fail = _set_preauth(
                hub, p3, env_fail,
                expected_revision=0, source_id=repo3_id,
                actions=("deploy", "repair"), configuration_plan_id=plan_fail_a, key="g5-preauth-fail",
            )
            grant_other = _set_preauth(
                hub, p3, env_other,
                expected_revision=0, source_id=repo3_id,
                actions=("deploy", "repair"), configuration_plan_id=plan_other_a, key="g5-preauth-other",
            )
            ch_fail = _create_webhook_channel(api, p3, env_fail, name="G5-FAIL", secret=None, signing_mode="none")
            _save_notification_policy(api, p3, env_fail, channel_ids=(ch_fail,), key="g5-fail-npol")

            st_fail_down = st_fail.model_copy(
                update={"services": {**st_fail.services, "api": st_fail.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _send_observation(remote, tok_fail, t_fail, env_fail, st_fail_down)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_fail, client=hub.client)
            with hub.api.control.connect() as db:
                inc_rep = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env_fail))

            # 调查建议 request_repair
            wf_inv3 = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_rep)
            run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv3, runtime=ap_runtime)
            inv3_run = api.get(f"/api/projects/{p3}/incidents/{inc_rep}/investigation").json()["run_id"]
            assert _run_readonly_investigation_turn(
                agent_app, inv3_run, requested_action="request_repair", service="api",
            )["state"] == "succeeded"

            # ---- 场景 4a：监测断连 -> waiting_observation(monitoring_disconnected)，不做任何写入 ----
            # 将 env_fail 最新观测调为 120s 前（stale）
            from modules.delivery.deployment_tables import target_observations

            with _maint_uow(fixture) as uow:
                uow.connection.execute(
                    update(target_observations)
                    .where(target_observations.c.binding_id == env_fail)
                    .values(observed_at=func.clock_timestamp() - timedelta(seconds=120))
                )
            wf_rem_disc = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_rep)
            disc_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_disc, runtime=ap_runtime)
            assert disc_out["state"] == "waiting_external" and disc_out["reason_code"] == "monitoring_disconnected", disc_out
            d_disc = api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()
            assert d_disc["remediation"]["status"] == "waiting_observation"
            assert d_disc["remediation"]["pending_todo_kind"] == "monitoring_disconnected"
            assert d_disc["remediation"]["repair_count"] == 0

            # ---- 场景 4b：存在活跃冲突操作时不叠加发起互斥处置 ----
            _send_observation(remote, tok_fail, t_fail, env_fail, st_fail_down)
            conflict_rst = create_restart(
                hub.api.normal,
                hub.actor,
                p3,
                env_fail,
                RestartRequest(expected_environment_revision=st_fail.environment_revision, services=("worker",)),
                idempotency_key="g5-conflict-rst",
            )
            with UnitOfWork(hub.worker.normal) as uow:
                wf_rem_busy = enqueue_auto_remediation(
                    uow.connection, client=hub.client, project_id=p3, incident_id=inc_rep,
                    trigger_key="check-conflict-busy", command_id=None,
                )
            busy_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_busy, runtime=ap_runtime)
            assert busy_out["state"] == "waiting_external" and busy_out["reason_code"] == "remediation_action_in_progress", busy_out
            assert api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()["remediation"]["repair_count"] == 0
            # 将冲突重启标记为 expired 以解除占用，继续测自动修复
            with _maint_uow(fixture) as uow:
                uow.connection.execute(
                    update(environment_restarts)
                    .where(environment_restarts.c.operation_id == conflict_rst.operation_id)
                    .values(status="expired")
                )

            # ---- 场景 3：自动创建 origin="incident_repair" 修复交付与任务（binding_ids=[env_fail], ack=None）
            #             并验证 covers_plan 放行至 env_fail、拒绝越权推向 env_other ----
            _send_observation(remote, tok_fail, t_fail, env_fail, st_fail_down)
            with UnitOfWork(hub.worker.normal) as uow:
                wf_rem_rep = enqueue_auto_remediation(
                    uow.connection, client=hub.client, project_id=p3, incident_id=inc_rep,
                    trigger_key="trigger-auto-repair", command_id=None,
                )
            rep_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_rep, runtime=ap_runtime)
            assert rep_out["reason_code"] == "auto_repair_queued", rep_out

            d_rep = api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()
            assert d_rep["incident"]["acknowledged_at"] is None, "auto repair must keep claim_and_acknowledge=False"
            assert d_rep["remediation"]["repair_count"] == 1
            assert d_rep["remediation"]["rework_attempts_limit"] == 2
            assert d_rep["remediation"]["repair_budget_amount"] == "1.5"
            auto_rep = api.get(f"/api/projects/{p3}/incidents/{inc_rep}/repair").json()
            assert auto_rep["origin"] == "automatic" and auto_rep["delivery_id"] is not None
            rep_delivery_id = auto_rep["delivery_id"]
            rep_task_id = auto_rep["task_id"]

            with hub.api.control.connect() as db:
                deliv_row = db.execute(
                    select(
                        project_deliveries.c.origin,
                        project_deliveries.c.incident_id,
                        project_deliveries.c.binding_ids,
                        project_deliveries.c.rework_limit,
                    ).where(project_deliveries.c.delivery_id == rep_delivery_id)
                ).mappings().one()
            assert deliv_row["origin"] == "incident_repair"
            assert deliv_row["incident_id"] == inc_rep
            assert list(deliv_row["binding_ids"]) == [env_fail]
            assert deliv_row["rework_limit"] == 2

            # 构造修复维护分支产出的新 Release（关联同一 delivery_id），分别在 env_fail 和 env_other 建计划验证 covers_plan
            defn3_fix = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER, app_py='VERSION = "A-fix"\n')
            rel3_fix = _seed_release(
                hub, p3, defn3_fix, tag="auto_remed-relFix",
                repository_id=repo3_id, delivery_id=rep_delivery_id,
            )
            _send_observation(remote, tok_fail, t_fail, env_fail, st_fail_down)
            _send_observation(remote, tok_other, t_other, env_other, st_other)
            prep_fail_fix = api.post(
                f"/api/projects/{p3}/environments/{env_fail}/prepare-deployment",
                json={"release_id": rel3_fix.release_id, "resources": DEFAULT_QUOTA.model_dump(mode="json")},
                headers={"Idempotency-Key": "g5-prep-fix-fail"},
            )
            assert prep_fail_fix.status_code == 201, prep_fail_fix.text
            prep_other_fix = api.post(
                f"/api/projects/{p3}/environments/{env_other}/prepare-deployment",
                json={"release_id": rel3_fix.release_id, "resources": DEFAULT_QUOTA.model_dump(mode="json")},
                headers={"Idempotency-Key": "g5-prep-fix-other"},
            )
            assert prep_other_fix.status_code == 201, prep_other_fix.text

            with hub.api.control.connect() as db:
                now_cov = db.scalar(select(func.clock_timestamp()))
                plan_fix_fail = read_object(db, p3, "plan", prep_fail_fix.json()["plan_id"]).value
                plan_fix_other = read_object(db, p3, "plan", prep_other_fix.json()["plan_id"]).value
                allowed_fail = covers_plan(
                    db, grant_fail, plan_fix_fail, rel3_fix, now_cov, delivery_id=rep_delivery_id,
                )
                allowed_other = covers_plan(
                    db, grant_other, plan_fix_other, rel3_fix, now_cov, delivery_id=rep_delivery_id,
                )
            assert allowed_fail is True, "repair maintenance branch must be allowed on original incident env"
            assert allowed_other is False, "repair maintenance branch must be denied on other envs"
            checks.append("auto_repair_delivery_and_covers_plan_prevents_cross_env_escalation")

            # ---- 场景 4c：连续返工触及继承上限（绝不清零限额）-> 停手 stopped 并发 remediation_stopped 告警 ----
            with UnitOfWork(hub.worker.normal) as uow:
                record_rework_attempt_in_uow(uow.connection, incident_id=inc_rep, workflow_id="wf-rw-1", used=1)
                record_rework_attempt_in_uow(uow.connection, incident_id=inc_rep, workflow_id="wf-rw-2", used=2)
                t_row = read_task(uow.connection, rep_task_id)
                inc_resolved, used_rw, limit_rw, exhausted_rw = _resolve_rework_budget(uow.connection, t_row)
                assert (inc_resolved, used_rw, limit_rw, exhausted_rw) == (inc_rep, 2, 2, True)
                on_repair_rework_limit_reached_in_uow(
                    uow.connection,
                    client=hub.client,
                    project_id=p3,
                    incident_id=inc_rep,
                    task_id=rep_task_id,
                    used=2,
                    limit=2,
                    command_id=auto_rep["command_id"],
                )
            wf_rem_lim = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_rep)
            lim_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_lim, runtime=ap_runtime)
            assert lim_out["state"] == "waiting_user" and lim_out["reason_code"] == "remediation_limit_reached", lim_out
            d_lim = api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()
            assert d_lim["remediation"]["status"] == "stopped"
            assert d_lim["remediation"]["stop_reason"] == "remediation_limit_reached"
            assert d_lim["remediation"]["rework_attempts_used"] == 2 and d_lim["remediation"]["rework_attempts_limit"] == 2
            assert any(n["change"] == "remediation_stopped" for n in d_lim["notifications"])
            checks.append("monitoring_disconnected_conflict_blocked_and_rework_limit_stops_with_alert")

            # ---- 场景 4d：费用未知（unknown_request_count > 0）与预算触及上限 -> 立即停手 stopped 并发 remediation_stopped ----
            # 1) 在调查运行下挂一笔未结算模型请求 -> remediation_cost_unknown
            from modules.agent_runtime.billing_tables import agent_model_request_results
            from modules.tasks.tables import work_items as work_items_tbl

            with UnitOfWork(hub.worker.normal) as uow:
                db = uow.connection
                sess_id = db.scalar(select(agent_sessions.c.session_id).where(agent_sessions.c.incident_id == inc_rep).limit(1))
                run_id_inv = db.scalar(select(agent_runs.c.run_id).where(agent_runs.c.session_id == sess_id).limit(1))
                max_seq = db.scalar(
                    select(func.max(agent_model_requests.c.request_sequence)).where(
                        agent_model_requests.c.run_id == run_id_inv
                    )
                ) or 0
                unk_req_id = "mreq-unk-" + uuid4().hex[:16]
                db.execute(
                    insert(agent_model_requests).values(
                        request_record_id=unk_req_id,
                        run_id=run_id_inv,
                        request_sequence=int(max_seq) + 1,
                        body_digest=_sha256_text(unk_req_id),
                        body_bytes=128,
                        reserved_cost="0.50",
                        state="unknown",
                    )
                )
                wf_cost_unk = enqueue_auto_remediation(
                    db, client=hub.client, project_id=p3, incident_id=inc_rep,
                    trigger_key="check-cost-unknown", command_id=None,
                )
            cost_unk_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_cost_unk, runtime=ap_runtime)
            assert cost_unk_out["reason_code"] == "remediation_cost_unknown", cost_unk_out
            d_unk = api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()
            assert d_unk["remediation"]["status"] == "stopped" and d_unk["remediation"]["stop_reason"] == "remediation_cost_unknown"

            # 2) 结清未知费用并使修复任务已确认花费 >= 1.5 USD -> remediation_budget_exhausted
            with _maint_uow(fixture) as uow:
                db = uow.connection
                db.execute(
                    insert(agent_model_request_results).values(
                        request_record_id=unk_req_id,
                        revision=1,
                        result_json={},
                        price_revision="test-r1",
                        calculated_cost="0.01",
                        billed_amount="0.01",
                        billed_currency="USD",
                    )
                )
                # 在修复任务（task_id=rep_task_id）的会话中登记一笔已结算 1.60 USD 的模型费用（>= 1.50 上限）
                rep_wi_id = db.scalar(
                    select(work_items_tbl.c.work_item_id).where(work_items_tbl.c.task_id == rep_task_id).limit(1)
                )
                assert rep_wi_id is not None
                rep_sess_id = db.scalar(select(agent_sessions.c.session_id).where(agent_sessions.c.task_id == rep_task_id).limit(1))
                if rep_sess_id is None:
                    rep_sess_id = "agent-session-" + uuid4().hex[:20]
                    db.execute(
                        insert(agent_sessions).values(
                            session_id=rep_sess_id,
                            task_id=rep_task_id,
                            work_item_id=rep_wi_id,
                            source_command_id=auto_rep["command_id"],
                            state="paused",
                            version=1,
                            history_key=_sha256_text(rep_sess_id),
                            epoch_id="ep-g5",
                        )
                    )
                rep_run_id = "agent-run-" + uuid4().hex[:20]
                db.execute(
                    insert(agent_runs).values(
                        run_id=rep_run_id,
                        session_id=rep_sess_id,
                        source_command_id=auto_rep["command_id"],
                        workflow_id="wf-" + rep_run_id,
                        request_digest=_sha256_text(rep_run_id),
                        state="failed",
                        request_count=1,
                        reserved_cost="1.60",
                        start_json={},
                    )
                )
                ex_req_id = "mreq-exh-" + uuid4().hex[:16]
                db.execute(
                    insert(agent_model_requests).values(
                        request_record_id=ex_req_id,
                        run_id=rep_run_id,
                        request_sequence=1,
                        body_digest=_sha256_text(ex_req_id),
                        body_bytes=128,
                        reserved_cost="1.60",
                        state="unknown",
                    )
                )
                db.execute(
                    insert(agent_model_request_results).values(
                        request_record_id=ex_req_id,
                        revision=1,
                        result_json={},
                        price_revision="test-r1",
                        calculated_cost="1.60",
                        billed_amount="1.60",
                        billed_currency="USD",
                    )
                )
            with UnitOfWork(hub.worker.normal) as uow:
                wf_bud_exh = enqueue_auto_remediation(
                    uow.connection, client=hub.client, project_id=p3, incident_id=inc_rep,
                    trigger_key="check-budget-exhausted", command_id=None,
                )
            bud_exh_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_bud_exh, runtime=ap_runtime)
            assert bud_exh_out["reason_code"] == "remediation_budget_exhausted", bud_exh_out
            d_exh = api.get(f"/api/projects/{p3}/incidents/{inc_rep}").json()
            assert d_exh["remediation"]["status"] == "stopped"
            assert d_exh["remediation"]["stop_reason"] == "remediation_budget_exhausted"
            assert d_exh["remediation"]["pending_todo_kind"] == "budget_exhausted"
            checks.append("unknown_cost_and_exhausted_budget_stop_remediation_with_alert")

            # ---- 场景 4e：模型不可用时采样、告警和授权维护照常可用 ----
            proj_nomodel = "auto_remed-nomodel"
            _create_project(
                hub,
                proj_nomodel,
                "无模型降级验证",
                automation=ProjectAutomationSettings(
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "restart"),
                    ),
                ),
            )
            # 故意不配置任何模型（模型不可用）
            defn4 = _make_definition(COMPOSE_APP_WORKER, DESCRIPTOR_APP_WORKER)
            rel4 = _seed_release(hub, proj_nomodel, defn4, tag="auto_remed-nm-v1")
            env4, t4, tok4 = _create_target_and_env(hub, delivery_app, remote, proj_nomodel, "env-nm")
            plan4_id, _, st4 = _deploy_release(api, remote, proj_nomodel, env4, t4, tok4, rel4.release_id, key="g5-nm-dep")
            _set_preauth(
                hub, proj_nomodel, env4,
                expected_revision=0, source_id=rel4.repository_id,
                actions=("deploy", "restart"), configuration_plan_id=plan4_id, key="g5-nm-preauth",
            )
            ch4 = _create_webhook_channel(api, proj_nomodel, env4, name="G5-NM 渠道", secret=None, signing_mode="none")
            _save_notification_policy(api, proj_nomodel, env4, channel_ids=(ch4,), key="g5-nm-npol")
            rp4 = api.post(
                f"/api/projects/{proj_nomodel}/environments/{env4}/probes",
                json=ProbeSettings(
                    probe_key="nm-probe",
                    source="external_http",
                    service="api",
                    port=8080,
                    path="/health",
                    external_url="http://127.0.0.1:19101",
                    interval_seconds=30,
                    timeout_seconds=5,
                    failure_threshold=2,
                    recovery_seconds=30,
                ).model_dump(mode="json"),
                headers={"Idempotency-Key": "g5-nm-probe"},
            )
            assert rp4.status_code == 201, rp4.text
            nomodel_probe_id = rp4.json()["policy_id"]
            time.sleep(0.1)
            t_nm = _db_now(hub.worker.normal) - timedelta(milliseconds=20)
            with _maint_uow(fixture) as uow:
                uow.connection.execute(
                    update(probe_schedules).where(probe_schedules.c.policy_id == nomodel_probe_id).values(next_scheduled_at=t_nm)
                )

            # 1) 采样照常工作，容器故障照常建单
            st4_down = st4.model_copy(
                update={"services": {**st4.services, "api": st4.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _sync_obs_at(remote, tok4, t4, env4, st4_down, t_nm)
            job_nm, ok_nm = _run_external_step(hub, env4, "nm-probe", t_nm, _probe_fail(500), client=hub.client)
            assert ok_nm and job_nm.sequence == 1
            with hub.api.control.connect() as db:
                inc_nm = db.scalar(select(incidents.c.incident_id).where(incidents.c.binding_id == env4))
            assert inc_nm is not None

            # 2) 自动调查因模型未配置降级为自动处置，不报错崩溃
            wf_inv_nm = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_nm)
            assert wf_inv_nm is not None
            nm_inv_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_inv_nm, runtime=ap_runtime)
            assert nm_inv_out["reason_code"] == "incident_remediation_queued", nm_inv_out

            # 3) 告警通知派发照常送达
            nm_hits = []
            ops_notifications.dispatch_due(
                hub.worker.normal,
                now=t_nm,
                transport=httpx.MockTransport(lambda req: (nm_hits.append(req.url), httpx.Response(204))[1]),
            )
            assert len(nm_hits) >= 1

            # 4) 降级后的自动重启（以及授权维护）照常执行成功
            wf_rem_nm = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_nm)
            assert wf_rem_nm is not None
            nm_rem_out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_rem_nm, runtime=ap_runtime)
            assert nm_rem_out["reason_code"] == "auto_restart_queued", nm_rem_out
            polled_nm = remote.poll(SecretStr(tok4), RemotePoll(executor_instance=t4.executor_instance, generation=1))
            assert polled_nm.kind == "restart" and polled_nm.restart is not None
            _execute_restart_via_remote(remote, tok4, t4, polled_nm.restart, st4_down, status="succeeded")
            checks.append("model_unavailable_keeps_sampling_notifications_and_maintenance_operational")

    return {"group": "automated_remediation_boundaries", "ok": True, "checks": checks}


# ==============================================================================
# 主入口：依次运行全部 5 组并输出 JSON 汇总
# ==============================================================================


def main() -> int:
    started = time.monotonic()
    groups_spec = (
        ("probe_sampling_and_isolation", run_group1_probe_sampling_and_isolation),
        ("incident_grouping_and_recovery", run_group2_incident_grouping_and_recovery),
        ("notifications_and_reconciliation", run_group3_notifications_and_reconciliation),
        ("investigation_repair_and_backmerge", run_group4_investigation_repair_and_backmerge),
        ("automated_remediation_boundaries", run_group5_automated_remediation_boundaries),
    )
    results: list[dict] = []

    with TemporaryDirectory(prefix="ch-operations-root-") as root:
        root_path = Path(root)
        delivery_key = _create_secret_key_file(root_path, "delivery-secret.key")
        notif_key = _create_secret_key_file(root_path, "notification-secret.key")
        model_key = _create_secret_key_file(root_path, "model-secret.key")
        env_patch = {
            "CLOUDHELM_STATE_ROOT": str(root_path / "state"),
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
            "CLOUDHELM_NOTIFICATION_SECRET_KEY_FILE": str(notif_key),
            "CLOUDHELM_MODEL_SECRET_KEY_FILE": str(model_key),
        }
        with patch.dict(os.environ, env_patch):
            with isolated_hub() as source, services(*source) as hub:
                fixture = source[0]
                for name, runner in groups_spec:
                    t0 = time.monotonic()
                    try:
                        res = runner(hub, fixture)
                        res["elapsed_s"] = round(time.monotonic() - t0, 3)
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
        "suite": "monitoring_and_remediation",
        "ok": all(item["ok"] for item in results),
        "total_groups": len(results),
        "passed_groups": sum(1 for item in results if item["ok"]),
        "failed_groups": sum(1 for item in results if not item["ok"]),
        "elapsed_s": round(time.monotonic() - started, 3),
        "groups": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
