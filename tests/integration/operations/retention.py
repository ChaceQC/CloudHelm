"""数据保留窗口清理与运维逻辑修复专项集成测试套件。

在真实隔离临时 PostgreSQL 与最小权限角色（cloudhelm_api / cloudhelm_worker）下独立运行，
端到端验证 3 组核心场景：
1. 高频业务表保留窗口安全清理（使用 cloudhelm_worker 最小权限角色执行）：
   覆盖 evidence_logs、evidence_metrics（60s 与 300s 窗口）、delivery_target_observations、
   drift_records（含外键安全、每环境最新观测保护、未关闭事故引用保护）、probe_samples
   （按 sequence 倒序至少保留 16 条）、delivery_remote_samples（按 created_at 清理）、
   agent_run_stream_chunks（终态清理与活跃 Run 保护）、outbox（已分发清理与未分发保护）、
   sync_dispatch_events 与 sync_streams.retained_from 同事务推进及旧游标 409 snapshot_required、
   notification_attempts（终态清理与待重试/待核对保护）。
2. DBOS 历史工作流保留窗口清理（通过 DBOS 官方公开接口）：
   在隔离测试库启动真实 DBOS 运行时并结合 DBOSClient 生成 SUCCESS/ERROR/CANCELLED 终态记录
   与 PENDING/ENQUEUED 活跃记录，区分定时/临时工作流与绑定业务对象工作流两档窗口；验证
   cleanup_dbos_workflows 同步清理 dbos.workflow_status / workflow_input / workflow_output /
   operation_outputs，跳过活跃 autopilot_jobs 与 agent_runs 及窗口内记录，并核对
   MAINTENANCE_SCHEDULES 与 10 条 WORKER_QUEUES 配置。
3. 运维逻辑修复专项回归：
   - 数据库服务禁止自动重启后的降级链（允许 rollback 时降级回滚；允许 repair 且回滚未授权时
     降级修复；仅允许 restart 时停在 waiting_human 并保留 database_or_init_service_restart_forbidden）；
   - 通知 message_detail 独立列在首次 Webhook 失败覆写 last_detail 后重试仍完整保留原始停止摘要，
     以及事故确认与事故恢复后 notification_outbox.suppression_reason 显式写入并符合表 CHECK 约束。
"""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
import hashlib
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
from uuid import uuid4

from dbos import DBOS, DBOSConfig, DBOSPortableJSONSerializer, SetWorkflowID, WorkflowSerializationFormat
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as agent_runtime_mod
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.tables import agent_run_stream_chunks, agent_runs, agent_sessions
from modules.delivery.deployment_application import DeliveryApplication
from modules.compose.step_planning import SUPPORTED_STEPS
from modules.delivery.deployment_tables import environment_bindings, target_observations
from modules.delivery.preauthorization import environment_authorization
from modules.orchestration.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_tables import remote_samples
from modules.delivery.target_facts import (
    collect_target_observation,
    collect_target_registration,
    register_observation,
    register_target,
)
from modules.operations import notifications as ops_notifications
from modules.operations.application import save_policy
from modules.orchestration.operations_handlers import register_operations_autopilot_handlers
from modules.operations.evidence_tables import evidence_logs, evidence_metrics
from modules.operations.incidents import evaluate as evaluate_incidents
from modules.operations.investigation_tables import incident_investigations
from modules.operations.notifications import (
    enqueue_incident_notifications,
    list_incident_notifications,
)
from modules.operations.response_tables import incident_remediation_states
from modules.operations.retention import (
    RetentionPolicy,
    cleanup_business_tables,
    cleanup_dbos_workflows,
    run_data_retention,
)
from modules.operations.tables import (
    drift_records,
    incidents,
    notification_attempts,
    notification_outbox,
    probe_samples,
)
from modules.projects.commands import ProjectApplication
from modules.projects.tables import projects
from modules.queries.application import QueryApplication
from modules.repositories.commands import RepositoryApplication
from modules.sync.application import SyncApplication
from modules.common.errors import SyncBoundaryError
from modules.sync.tables import dispatch_events, event_log, outbox, streams
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from modules.workflow.preflight import (
    DATA_RETENTION_WORKFLOW,
    MAINTENANCE_SCHEDULES,
    MODEL_PROBE_QUEUE,
    MODEL_PROBE_WORKFLOW,
)
from modules.workflow.tables import autopilot_jobs
from modules.workflow.version import (
    APPLICATION_NAME,
    APPLICATION_VERSION,
    AUTOPILOT_QUEUE,
    AUTOPILOT_WORKFLOW,
    DBOS_SCHEMA,
)
from modules.repositories.git_url_import import ExternalGitSourceImporter
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.common.primitives import delivery_digest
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
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import (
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
from packages.contracts.nodes.remote_channel import (
    RemoteHello,
    RemoteObservationRequest,
    RemotePermit,
    RemotePermitRequest,
    RemotePoll,
    RemoteStepResult,
)
from packages.contracts.operations.drift import DriftRecord
from packages.contracts.operations.incidents import (
    Incident,
    IncidentAction,
    IncidentLiveSource,
    NotificationSettings,
    TriggerSampleRef,
)
from packages.contracts.operations.probes import ProbeSettings
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    DeliveryPolicy,
    ProjectAutomationSettings,
    RenameProjectRequest,
)
from packages.contracts.projects.sources import ImportGitSourceRequest
from tests.fixtures.agent_mock import _sse_tool_call
from tests.fixtures.hub import client_for, isolated_hub, seed_release_in_uow, services
from tests.fixtures.workspace import engineering

API_SCHEMA = import_module("services.hub-api.contracts").API_SCHEMA_REVISION
DEFINITION_MOD = import_module("modules.builds.definition")
ENG_REGISTRY_MOD = import_module("modules.execution.engineering_registry")
WORKER_RUNTIME_MOD = import_module("services.hub-worker.runtime")

DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=64)
HOST_CAPACITY = ResourceVector(memory_mib=4096, cpu_millicores=8000, disk_bytes=16 * 1024**3, pids=1024)
SAMPLE_DOCKERFILE = "FROM scratch\nCOPY app.py /app/app.py\n"
SYNC_EPOCH = "retention-sync-epoch"

COMPOSE_WITH_DB_MIGRATION = """\
name: retention-db-app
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
      - "127.0.0.1:19401:8080"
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

COMPOSE_SIMPLE_APP = """\
name: retention-simple-app
services:
  api:
    build:
      context: .
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19402:8080"
    environment:
      APP_MODE: "${APP_MODE:-standard}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_SIMPLE_APP = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "api",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

MIGRATION_0001 = 'revision = "0001"\ndown_revision = None\n'

# ==============================================================================
# DBOS 清理测试专用的最小真实工作流与步骤（使用测试独立命名避免与生产注册冲突）
# ==============================================================================

_PENDING_WORKFLOW_STARTED = threading.Event()
_PENDING_WORKFLOW_RELEASE = threading.Event()


@DBOS.step(name="tests.operations.retention.sample_step.v1", retries_allowed=False)
def _retention_sample_step(label: str, should_fail: bool = False) -> dict[str, str]:
    if should_fail:
        raise RuntimeError(f"retention_simulated_error:{label}")
    return {"label": label, "status": "ok"}


@DBOS.workflow(
    name="tests.operations.retention.sample_workflow.v1",
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=1,
)
def _retention_sample_workflow(label: str, should_fail: bool = False) -> dict[str, str]:
    return _retention_sample_step(label, should_fail)


@DBOS.step(name="tests.operations.retention.pending_step.v1", retries_allowed=False)
def _retention_pending_step(label: str) -> dict[str, str]:
    _PENDING_WORKFLOW_STARTED.set()
    _PENDING_WORKFLOW_RELEASE.wait(timeout=20.0)
    return {"label": label, "status": "released"}


@DBOS.workflow(
    name="tests.operations.retention.pending_workflow.v1",
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=1,
)
def _retention_pending_workflow(label: str) -> dict[str, str]:
    return _retention_pending_step(label)


# ==============================================================================
# 通用辅助与测试夹具
# ==============================================================================


def _noop_enqueuer(*_args, **_kwargs):
    return None


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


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


def _create_project(hub, project_id: str, name: str, *, automation: ProjectAutomationSettings | None = None):
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name, automation=automation),
        idempotency_key=f"create-proj-{project_id}",
    )
    assert res.status_code == 201, res.body
    return res.body.project


def _configure_offline_model(hub, project_id: str, *, config_id: str = "retention-offline-model"):
    config = UpsertModelConfigRequest(
        config_id=config_id,
        display_name="离线测试模型",
        auth_mode="none",
        api_protocol="openai_chat_completions",
        base_url="https://offline.invalid/v1",
        default_model_name="offline",
        set_as_default=True,
        enabled=True,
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


def _build_api_client(hub, *, delivery_app: DeliveryApplication, engineering_registration=None) -> TestClient:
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
        sync_epoch=SYNC_EPOCH,
    )
    app.dependency_overrides[auth.control_actor] = lambda: hub.actor
    app.dependency_overrides[auth.normal_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})


def _create_target_and_env(
    hub,
    delivery_app: DeliveryApplication,
    remote: RemoteApplication,
    project_id: str,
    env_name: str,
) -> tuple[str, TargetRegistration, str, str]:
    suffix = f"{project_id}-{env_name}"
    target = TargetRegistration(
        physical_host_id=f"host-{suffix}",
        target_id=f"target-{suffix}",
        installation_id=f"inst-{suffix}-{secrets.token_hex(6)}",
        executor_instance=f"exec-{suffix}",
        generation=1,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=HOST_CAPACITY,
        emergency_enabled=False,
    )
    hub.register_target_hosts(target)
    token = "chra1_" + secrets.token_urlsafe(32)
    credential_id = f"cred-{suffix}-{secrets.token_hex(4)}"
    with UnitOfWork(hub.api.normal) as uow:
        register_target(
            uow,
            project_id,
            collect_target_registration(SimpleNamespace(read_registration=lambda: target)),
            allow_api_bootstrap=True,
        )
        enroll_remote(
            uow,
            credential_id=credential_id,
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
    return binding_id, target, token, credential_id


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


def _sync_obs_at(
    remote: RemoteApplication,
    token: str,
    target: TargetRegistration,
    binding_id: str,
    state: EnvironmentState,
    at: datetime,
) -> TargetObservation:
    db_now = _db_now(remote.engine)
    if -0.2 <= (db_now - at).total_seconds() < 55.0:
        return _send_observation(remote, token, target, binding_id, state, observed_at=at)
    obs = TargetObservation(
        observation_id="obs-" + uuid4().hex[:20],
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=True,
        state=state,
        observed_at=at,
    )
    with UnitOfWork(remote.engine) as uow:
        project_id = uow.connection.scalar(
            select(environment_bindings.c.project_id).where(environment_bindings.c.binding_id == binding_id)
        )
        register_observation(
            uow,
            project_id,
            collect_target_observation(SimpleNamespace(read_observation=lambda _b: obs), obs),
            received_at=at,
            client=None,
        )
    return obs


def _read_attempted_actions(engine, incident_id: str) -> list[dict]:
    with engine.connect() as db:
        summary_json = db.scalar(
            select(incident_remediation_states.c.summary_json).where(
                incident_remediation_states.c.incident_id == incident_id,
            )
        )
    if not isinstance(summary_json, dict):
        return []
    return list(summary_json.get("attempted_actions") or [])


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
    su = plan.step_inputs["service_update"]
    hv = plan.step_inputs["health_verify"]
    init_services = set(hv.get("init_services") or ())
    downtime = set(su.get("downtime_services") or ())
    prev_services = dict(plan.expected_state.services)
    svc_cfg_digests = su.get("service_config_digests") or {}
    new_services: dict[str, ObservedService] = {}
    for role, svc_spec in plan.normalized_spec.services.items():
        manifest_digest = svc_spec.image.partition("@")[2]
        loaded_id = su["expected_loaded_image_ids"][role]
        cfg_digest = su["expected_config_digests"][role]
        svc_cfg_digest = svc_cfg_digests.get(role)
        state_val = "completed" if role in init_services else "running"
        if role not in downtime and role in prev_services:
            new_services[role] = prev_services[role].model_copy(update={"state": state_val})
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
) -> EnvironmentState:
    plan = deployment.plan
    cur_state = plan.expected_state
    predecessors: list[RemoteStepResult] = []
    target_rev = plan.expected_state.environment_revision + 1
    health_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    ts = datetime.now(UTC)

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
    secret_refs: dict | None = None,
) -> tuple[str, str, EnvironmentState]:
    body: dict[str, object] = {
        "release_id": release_id,
        "resources": DEFAULT_QUOTA.model_dump(mode="json"),
    }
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
    state = _complete_deployment(remote, token, target, polled.deployment)
    return plan_id, polled.deployment.operation_id, state


def _make_definition(
    compose_source: str,
    descriptor: dict,
    *,
    app_py: str = "VERSION = 'v1'\n",
    migrations: dict[str, str] | None = None,
):
    files: dict[str, bytes] = {
        "compose.yaml": compose_source.encode("utf-8"),
        "cloudhelm.project.json": (json.dumps(descriptor, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        "Dockerfile": SAMPLE_DOCKERFILE.encode("utf-8"),
        "app.py": app_py.encode("utf-8"),
    }
    if migrations:
        for rel_path, body in migrations.items():
            files[rel_path] = body.encode("utf-8")
    return DEFINITION_MOD.definition_for_source_revision(files, platform="linux/amd64")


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
):
    salt = seed_salt or tag
    artifacts_spec = []
    for role in sorted(definition.output_roles):
        role_salt = (role_salts or {}).get(role, f"{salt}:{role}")
        artifacts_spec.append((
            role,
            _sha256_text(f"arch:{project_id}:{role_salt}"),
            _sha256_text(f"man:{project_id}:{role_salt}"),
            _sha256_text(f"cfg:{project_id}:{role_salt}"),
        ))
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
        )


def _create_webhook_channel(
    api: TestClient,
    project_id: str,
    binding_id: str,
    *,
    name: str,
    url: str = "http://127.0.0.1:19950/hooks",
    max_retries: int = 2,
) -> str:
    payload = {
        "name": name,
        "channel_type": "webhook",
        "target_url": url,
        "allow_private_network": True,
        "signing_mode": "none",
        "timeout_seconds": 5,
        "max_retries": max_retries,
        "enabled": True,
    }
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
    retry_seconds: int = 60,
    delivery_seconds: int = 300,
    ack_seconds: int = 120,
    cooldown_seconds: int = 0,
) -> dict:
    body = NotificationSettings(
        recipient_id="oncall-primary",
        backup_id="oncall-backup",
        delivery_seconds=delivery_seconds,
        ack_seconds=ack_seconds,
        retry_seconds=retry_seconds,
        cooldown_seconds=cooldown_seconds,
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
    configuration_plan_id: str,
    migration: str = "alembic",
    key: str,
):
    scope = EnvironmentScope(
        source_id=source_id,
        target_branch="refs/heads/main",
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


def _git_cmd(repo_dir: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-c", "user.name=CloudHelm Test", "-c", "user.email=test@cloudhelm.invalid", *args],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        encoding="utf-8",
    )
    return res.stdout.strip()


def _import_local_git_repo(hub, project_id: str, repo_dir: Path, *, key: str):
    with hub.api.control.connect() as db:
        proj_rev = db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id))
    repo_app_api = RepositoryApplication(hub.api.normal, hub.api.control)
    imp = repo_app_api.import_git_repository(
        hub.actor,
        project_id,
        ImportGitSourceRequest(
            expected_project_revision=proj_rev,
            repository_url=f"https://example.invalid/{project_id}.git",
            git_ref="main",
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


def _latest_autopilot_job(engine, action: str, subject_id: str) -> str | None:
    with engine.connect() as db:
        return db.scalar(
            select(autopilot_jobs.c.workflow_id)
            .where(autopilot_jobs.c.action == action, autopilot_jobs.c.subject_id == subject_id)
            .order_by(autopilot_jobs.c.created_at.desc(), autopilot_jobs.c.workflow_id.desc())
            .limit(1)
        )


def _run_readonly_investigation_turn(
    agent_app,
    run_id: str,
    *,
    requested_action: str,
    service: str,
):
    calls = iter((
        ("incident_read", {}),
        ("incident_version", {}),
        ("incident_evidence", {"service": service}),
        (
            "final_result",
            {
                "evidence": f"线上观测显示服务 {service} 异常停止",
                "inferences": f"服务 {service} 需要按策略触发进一步处置",
                "unknowns": "待确认服务恢复后的探针结果",
                "suggestions": f"建议执行 {requested_action}",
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


def _insert_observation_row(
    connection,
    *,
    observation_id: str,
    binding_id: str,
    target: TargetRegistration,
    observed_at: datetime,
    environment_revision: int = 0,
) -> TargetObservation:
    obs = TargetObservation(
        observation_id=observation_id,
        binding_id=binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=True,
        state=EnvironmentState(environment_revision=environment_revision),
        observed_at=observed_at,
    )
    connection.execute(
        insert(target_observations).values(
            observation_id=obs.observation_id,
            binding_id=binding_id,
            digest=delivery_digest(obs),
            value_json=obs.model_dump(mode="json"),
            observed_at=observed_at,
        )
    )
    return obs


def _insert_drift_row(
    connection,
    *,
    drift_id: str,
    binding_id: str,
    observation_id: str,
    observed_at: datetime,
) -> DriftRecord:
    record = DriftRecord(
        drift_id=drift_id,
        binding_id=binding_id,
        observation_id=observation_id,
        observed_at=observed_at,
        kind="matched",
        differences=(),
    )
    connection.execute(
        insert(drift_records).values(
            drift_id=record.drift_id,
            binding_id=binding_id,
            observation_id=observation_id,
            observed_at=observed_at,
            value_json=record.model_dump(mode="json"),
        )
    )
    return record


def _insert_incident_row(
    connection,
    *,
    incident_id: str,
    project_id: str,
    binding_id: str,
    environment_id: str,
    group_key: str,
    status: str,
    opened_at: datetime,
    live_observation_id: str | None = None,
    trigger_observation_id: str | None = None,
    trigger_drift_id: str | None = None,
) -> Incident:
    live_source = (
        IncidentLiveSource(
            version_status="confirmed",
            observation_id=live_observation_id,
            observed_at=opened_at,
            environment_revision=1,
        )
        if live_observation_id is not None
        else None
    )
    trigger_sample = (
        TriggerSampleRef(
            kind="drift" if trigger_drift_id is not None else "container",
            observed_at=opened_at,
            observation_id=trigger_observation_id,
            drift_id=trigger_drift_id,
        )
        if (trigger_observation_id is not None or trigger_drift_id is not None)
        else None
    )
    inc = Incident(
        incident_id=incident_id,
        project_id=project_id,
        binding_id=binding_id,
        environment_id=environment_id,
        group_key=group_key,
        source="drift" if trigger_drift_id is not None else "container",
        status=status,  # type: ignore[arg-type]
        severity="critical",
        reason="service_not_running",
        impact=f"测试故障 {incident_id}",
        first_failed_at=opened_at,
        opened_at=opened_at,
        updated_at=opened_at,
        last_observed_at=opened_at,
        resolved_at=opened_at if status in {"resolved", "closed"} else None,
        closed_at=opened_at if status == "closed" else None,
        live_source=live_source,
        trigger_sample=trigger_sample,
    )
    connection.execute(
        insert(incidents).values(
            incident_id=inc.incident_id,
            binding_id=binding_id,
            project_id=project_id,
            group_key=group_key,
            status=status,
            opened_at=opened_at,
            updated_at=opened_at,
            last_observed_at=opened_at,
            value_json=inc.model_dump(mode="json"),
        )
    )
    return inc


# ==============================================================================
# 测试组 1：高频业务表保留窗口安全清理（使用 cloudhelm_worker 最小权限角色执行）
# ==============================================================================


def run_business_tables_retention(hub, fixture) -> dict:
    checks: list[str] = []
    project_id = "retention-business-tables"
    _create_project(hub, project_id, "高频业务表保留窗口安全清理测试")
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=None,
    )
    remote = RemoteApplication(hub.worker.normal, client=None)

    binding_active, target_active, token_active, _ = _create_target_and_env(
        hub, delivery_app, remote, project_id, "env-active",
    )
    binding_stale, target_stale, _, _ = _create_target_and_env(
        hub, delivery_app, remote, project_id, "env-stale-only",
    )

    now = _db_now(hub.worker.normal)
    # 使用小批量大小同步覆盖分批清理循环边界。
    policy = RetentionPolicy(
        observations_days=7,
        probe_samples_days=7,
        remote_samples_hours=24,
        stream_chunks_days=7,
        outbox_hours=24,
        sync_events_days=7,
        notification_attempts_days=30,
        batch_size=3,
        max_batches_per_table=30,
    )

    # ---- 1.1 evidence_logs 与 evidence_metrics（60s 与 300s 两个窗口）----
    log_expired_times = (now - timedelta(hours=4), now - timedelta(hours=2, minutes=15))
    log_fresh_times = (now - timedelta(hours=1), now - timedelta(minutes=15))
    metric_60_expired = (now - timedelta(hours=36), now - timedelta(hours=25))
    metric_60_fresh = (now - timedelta(hours=12), now - timedelta(hours=1))
    metric_300_expired = (now - timedelta(days=10), now - timedelta(days=8))
    # 3 天超过 60s 的 24 小时窗口，但处于 300s 的 7 天窗口内，用于核实两档窗口互不误杀。
    metric_300_fresh = (now - timedelta(days=3), now - timedelta(hours=2))

    with UnitOfWork(hub.worker.normal) as uow:
        db = uow.connection
        for ts in (*log_expired_times, *log_fresh_times):
            db.execute(
                insert(evidence_logs).values(
                    binding_id=binding_active,
                    service="api",
                    at=ts,
                    lines_json=[],
                    truncated=False,
                    gap=False,
                )
            )
        for period, points in (
            (60, (*metric_60_expired, *metric_60_fresh)),
            (300, (*metric_300_expired, *metric_300_fresh)),
        ):
            for ts in points:
                db.execute(
                    insert(evidence_metrics).values(
                        binding_id=binding_active,
                        period_seconds=period,
                        at=ts,
                        source="api",
                        last_at=ts,
                        samples=1,
                        state="running",
                        cpu_millicores=50,
                        memory_bytes=64 * 1024 * 1024,
                        duration_ms=12,
                        failures=0,
                        gap=False,
                    )
                )

    # ---- 1.2 delivery_target_observations 与 drift_records ----
    with _maint_uow(fixture) as uow:
        db = uow.connection
        # 将两个环境初始化时的原始观测统一归位到受控时间点。
        init_active_obs = db.scalar(
            select(target_observations.c.observation_id).where(target_observations.c.binding_id == binding_active)
        )
        init_stale_obs = db.scalar(
            select(target_observations.c.observation_id).where(target_observations.c.binding_id == binding_stale)
        )
        assert init_active_obs is not None and init_stale_obs is not None
        db.execute(
            update(target_observations)
            .where(target_observations.c.observation_id == init_active_obs)
            .values(observed_at=now - timedelta(days=20))
        )
        db.execute(
            update(target_observations)
            .where(target_observations.c.observation_id == init_stale_obs)
            .values(observed_at=now - timedelta(days=20))
        )
        db.execute(
            update(drift_records)
            .where(drift_records.c.observation_id == init_active_obs)
            .values(observed_at=now - timedelta(days=20))
        )
        # 移除 env-stale-only 初始化时的 drift，使下方最新超期观测无任何外键或事故引用，纯粹验证最新观测保护。
        db.execute(
            delete(drift_records).where(drift_records.c.binding_id == binding_stale)
        )

        # env-active：普通超期、带关联旧 drift 超期、未关闭事故引用、已关闭事故引用、最新窗口内观测
        obs_active_plain = "obs-ret-active-plain"
        obs_active_with_drift = "obs-ret-active-drift"
        obs_active_open_live = "obs-ret-active-open-live"
        obs_active_open_drift = "obs-ret-active-open-drift"
        obs_active_closed_inc = "obs-ret-active-closed"
        obs_active_recent = "obs-ret-active-recent"
        for oid, delta in (
            (obs_active_plain, timedelta(days=16)),
            (obs_active_with_drift, timedelta(days=14)),
            (obs_active_open_live, timedelta(days=12)),
            (obs_active_open_drift, timedelta(days=12) - timedelta(minutes=1)),
            (obs_active_closed_inc, timedelta(days=11)),
            (obs_active_recent, timedelta(days=1)),
        ):
            _insert_observation_row(
                db, observation_id=oid, binding_id=binding_active, target=target_active, observed_at=now - delta,
            )

        drift_active_old = "drift-ret-active-old"
        drift_active_open = "drift-ret-active-open"
        drift_active_latest = "drift-ret-active-latest"
        _insert_drift_row(
            db, drift_id=drift_active_old, binding_id=binding_active,
            observation_id=obs_active_with_drift, observed_at=now - timedelta(days=14),
        )
        _insert_drift_row(
            db, drift_id=drift_active_open, binding_id=binding_active,
            observation_id=obs_active_open_drift, observed_at=now - timedelta(days=12) + timedelta(minutes=1),
        )
        _insert_drift_row(
            db, drift_id=drift_active_latest, binding_id=binding_active,
            observation_id=obs_active_recent, observed_at=now - timedelta(days=1),
        )

        # 未关闭事故同时通过 live_source 与 trigger_sample 引用两条超期观测和一条超期漂移记录。
        inc_open_id = "inc-ret-open"
        _insert_incident_row(
            db,
            incident_id=inc_open_id,
            project_id=project_id,
            binding_id=binding_active,
            environment_id="env-active",
            group_key="drift:open",
            status="investigating",
            opened_at=now - timedelta(days=12),
            live_observation_id=obs_active_open_live,
            trigger_observation_id=obs_active_open_drift,
            trigger_drift_id=drift_active_open,
        )
        # 已关闭事故引用的超期观测不受保护，允许按窗口正常清理。
        inc_closed_id = "inc-ret-closed"
        _insert_incident_row(
            db,
            incident_id=inc_closed_id,
            project_id=project_id,
            binding_id=binding_active,
            environment_id="env-active",
            group_key="container:closed",
            status="closed",
            opened_at=now - timedelta(days=11),
            live_observation_id=obs_active_closed_inc,
        )

        # env-stale-only：全部观测均超期且无任何 drift/incident 引用，最新 1 条观测即使超期也绝不能被删除。
        obs_stale_latest = "obs-ret-stale-latest"
        _insert_observation_row(
            db, observation_id=obs_stale_latest, binding_id=binding_stale,
            target=target_stale, observed_at=now - timedelta(days=10),
        )

    # ---- 1.3 probe_samples（按 sequence 倒序每策略至少保留最新 16 条）----
    def _create_probe_policy(probe_key: str) -> str:
        rev = save_policy(
            hub.api.normal,
            hub.actor,
            project_id,
            binding_active,
            ProbeSettings(
                probe_key=probe_key,
                source="external_http",
                service="api",
                port=8080,
                path="/health",
                external_url="http://127.0.0.1:19401",
                interval_seconds=60,
                timeout_seconds=5,
                failure_threshold=2,
                recovery_seconds=60,
            ),
            f"probe-pol-{probe_key}",
        )
        return rev.policy_id

    pol_mixed_id = _create_probe_policy("mixed-window")
    pol_all_expired_id = _create_probe_policy("all-expired")
    pol_small_id = _create_probe_policy("small-count")
    pol_mostly_fresh_id = _create_probe_policy("mostly-fresh")
    # 提前创建通知策略，避免其写入事件在后续 outbox/sync 精确分组之后产生额外未分发记录。
    npol_rev = save_policy(
        hub.api.normal,
        hub.actor,
        project_id,
        binding_active,
        NotificationSettings(
            recipient_id="oncall-primary",
            backup_id="oncall-backup",
            delivery_seconds=300,
            ack_seconds=120,
            retry_seconds=60,
            cooldown_seconds=0,
            channel_ids=(),
        ),
        "ret-notif-pol",
    )

    with UnitOfWork(hub.worker.normal) as uow:
        db = uow.connection

        def _insert_sample(policy_id: str, seq: int, received_at: datetime) -> None:
            db.execute(
                insert(probe_samples).values(
                    policy_id=policy_id,
                    sequence=seq,
                    executor_instance="hub-external",
                    generation=1,
                    observed_at=received_at,
                    received_at=received_at,
                    result_json={"status_code": 200, "duration_ms": 10, "passed": True, "reason": "ok"},
                    passed=True,
                    gap_before=False,
                )
            )

        # mixed-window：28 条（1..24 超期、25..28 窗口内）-> 删 1..12（12 条），保留最新 16 条（13..28）
        for seq in range(1, 29):
            ts = (now - timedelta(days=15) + timedelta(minutes=seq)) if seq <= 24 else (now - timedelta(hours=2) + timedelta(minutes=seq))
            _insert_sample(pol_mixed_id, seq, ts)
        # all-expired：20 条全超期 -> 删 1..4（4 条），保留最新 16 条（5..20）
        for seq in range(1, 21):
            _insert_sample(pol_all_expired_id, seq, now - timedelta(days=15) + timedelta(minutes=seq))
        # small-count：10 条全超期（<= 16 条）-> 全部保留（0 条删除）
        for seq in range(1, 11):
            _insert_sample(pol_small_id, seq, now - timedelta(days=15) + timedelta(minutes=seq))
        # mostly-fresh：22 条（仅 1..2 超期，3..22 均在窗口内）-> 仅删 1..2（2 条），窗口内 3..6 不误删
        for seq in range(1, 23):
            ts = (now - timedelta(days=15) + timedelta(minutes=seq)) if seq <= 2 else (now - timedelta(days=1) + timedelta(minutes=seq))
            _insert_sample(pol_mostly_fresh_id, seq, ts)

    # ---- 1.4 delivery_remote_samples（按 created_at 清理）----
    sample_ids: list[str] = []
    for idx in range(5):
        resp = remote.sample(
            SecretStr(token_active),
            RemoteHello(
                executor_instance=target_active.executor_instance,
                generation=target_active.generation,
                mapping_epoch=f"ret-map-{idx}",
                clock_continuity_id="ret-clk-1",
                sample_nonce=secrets.token_hex(16),
            ),
        )
        sample_ids.append(resp.channel_binding_id)
    with _maint_uow(fixture) as uow:
        db = uow.connection
        rs_ids = db.scalars(
            select(remote_samples.c.id).order_by(remote_samples.c.created_at.asc(), remote_samples.c.id.asc())
        ).all()
        assert len(rs_ids) == 5, rs_ids
        rs_expired_ids = set(rs_ids[:3])
        rs_fresh_ids = set(rs_ids[3:])
        for sid, hours in zip(rs_ids, (48, 30, 25, 12, 1), strict=True):
            db.execute(
                update(remote_samples)
                .where(remote_samples.c.id == sid)
                .values(created_at=now - timedelta(hours=hours))
            )

    # ---- 1.5 agent_run_stream_chunks（终态清理，活跃 Run 绝不删除）----
    with _maint_uow(fixture) as uow:
        db = uow.connection
        seed_cmd_id = db.scalar(
            select(event_log.c.command_id).where(event_log.c.project_id == project_id).limit(1)
        )
        assert seed_cmd_id is not None

        # 为终态、queued、running 分别挂接独立 session，遵守 uq_agent_runs_active_session 唯一索引。
        inc_extra_id = "inc-ret-stream-extra"
        _insert_incident_row(
            db,
            incident_id=inc_extra_id,
            project_id=project_id,
            binding_id=binding_stale,
            environment_id="env-stale-only",
            group_key="container:stream-extra",
            status="closed",
            opened_at=now - timedelta(days=2),
        )
        for inc_key in (inc_open_id, inc_closed_id, inc_extra_id):
            db.execute(
                insert(incident_investigations).values(
                    incident_id=inc_key,
                    project_id=project_id,
                    report_json={},
                )
            )
        sess_terminal = "sess-ret-terminal"
        sess_queued = "sess-ret-queued"
        sess_running = "sess-ret-running"
        for sid, inc_key in (
            (sess_terminal, inc_closed_id),
            (sess_queued, inc_open_id),
            (sess_running, inc_extra_id),
        ):
            db.execute(
                insert(agent_sessions).values(
                    session_id=sid,
                    incident_id=inc_key,
                    source_command_id=seed_cmd_id,
                    epoch_id="ep-ret",
                    state="running" if sid != sess_terminal else "completed",
                )
            )

        run_specs = (
            ("run-ret-succeeded", sess_terminal, "succeeded"),
            ("run-ret-failed", sess_terminal, "failed"),
            ("run-ret-interrupted", sess_terminal, "interrupted"),
            ("run-ret-queued", sess_queued, "queued"),
            ("run-ret-running", sess_running, "running"),
        )
        for rid, sid, state in run_specs:
            db.execute(
                insert(agent_runs).values(
                    run_id=rid,
                    session_id=sid,
                    source_command_id=seed_cmd_id,
                    workflow_id=f"wf-stream-{rid}",
                    request_digest=_sha256_text(rid),
                    start_json={},
                    state=state,
                )
            )

        chunk_rows = (
            # 终态超期 -> 必须删除（4 条）
            ("run-ret-succeeded", 1, now - timedelta(days=10)),
            ("run-ret-succeeded", 2, now - timedelta(days=9)),
            ("run-ret-failed", 1, now - timedelta(days=10)),
            ("run-ret-interrupted", 1, now - timedelta(days=10)),
            # 终态窗口内 -> 必须保留（1 条）
            ("run-ret-succeeded", 3, now - timedelta(days=1)),
            # 活跃 Run（queued/running）即使超期也绝不删除（4 条）
            ("run-ret-queued", 1, now - timedelta(days=12)),
            ("run-ret-queued", 2, now - timedelta(days=11)),
            ("run-ret-running", 1, now - timedelta(days=12)),
            ("run-ret-running", 2, now - timedelta(days=11)),
        )
        run_to_session = {rid: sid for rid, sid, _ in run_specs}
        session_seq_counter: dict[str, int] = {}
        for rid, seq, ts in chunk_rows:
            sid = run_to_session[rid]
            session_seq_counter[sid] = session_seq_counter.get(sid, 0) + 1
            db.execute(
                insert(agent_run_stream_chunks).values(
                    run_id=rid,
                    seq=seq,
                    session_id=sid,
                    session_seq=session_seq_counter[sid],
                    kind="text_delta",
                    payload_json={"text": f"{rid}-{seq}"},
                    created_at=ts,
                )
            )
        for sid, max_seq in session_seq_counter.items():
            db.execute(
                update(agent_sessions)
                .where(agent_sessions.c.session_id == sid)
                .values(last_stream_seq=max_seq)
            )

    # ---- 1.6 outbox、sync_dispatch_events 与 sync_streams.retained_from ----
    projects_app = ProjectApplication(hub.api.normal)
    sync_app = SyncApplication(hub.api.normal, SYNC_EPOCH)
    queries_app = QueryApplication(hub.api.normal, SYNC_EPOCH)

    with hub.api.control.connect() as db:
        proj_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == project_id)))

    def _emit_project_events(count: int, tag: str) -> None:
        nonlocal proj_rev
        for idx in range(count):
            res = projects_app.rename(
                hub.actor,
                project_id,
                RenameProjectRequest(expected_project_revision=proj_rev, name=f"保留清理-{tag}-{idx}"),
                idempotency_key=f"ret-rename-{tag}-{idx}",
            )
            assert res.status_code == 200, res.body
            proj_rev = int(res.body.project.revision)

    # A 组：搬运后时间设为 10 天前（超出 outbox 24h 与 sync_dispatch_events 7d 窗口）
    _emit_project_events(4, "expired")
    sync_app.drain_project(project_id)
    with hub.api.control.connect() as db:
        group_a_rows = db.execute(
            select(dispatch_events.c.cursor, dispatch_events.c.event_id)
            .where(dispatch_events.c.project_id == project_id)
            .order_by(dispatch_events.c.cursor.asc())
        ).all()
    group_a_cursors = [int(r.cursor) for r in group_a_rows]
    group_a_event_ids = [str(r.event_id) for r in group_a_rows]
    assert len(group_a_cursors) >= 4
    max_expired_cursor = max(group_a_cursors)

    # B 组：搬运后时间设为 2 天前（超出 outbox 24h，但在 sync_dispatch_events 7d 窗口内）
    _emit_project_events(2, "mid")
    sync_app.drain_project(project_id)
    with hub.api.control.connect() as db:
        group_b_rows = db.execute(
            select(dispatch_events.c.cursor, dispatch_events.c.event_id)
            .where(
                dispatch_events.c.project_id == project_id,
                dispatch_events.c.cursor > max_expired_cursor,
            )
            .order_by(dispatch_events.c.cursor.asc())
        ).all()
    group_b_event_ids = [str(r.event_id) for r in group_b_rows]
    max_b_cursor = max(int(r.cursor) for r in group_b_rows)

    # C 组：搬运后时间设为 1 小时前（同时在 outbox 与 sync_dispatch_events 窗口内）
    _emit_project_events(2, "recent")
    sync_app.drain_project(project_id)
    with hub.api.control.connect() as db:
        group_c_rows = db.execute(
            select(dispatch_events.c.cursor, dispatch_events.c.event_id)
            .where(
                dispatch_events.c.project_id == project_id,
                dispatch_events.c.cursor > max_b_cursor,
            )
            .order_by(dispatch_events.c.cursor.asc())
        ).all()
    group_c_event_ids = [str(r.event_id) for r in group_c_rows]

    # D 组：不搬运，保持 outbox.dispatched_at IS NULL，并故意把 created_at 调为 10 天前
    _emit_project_events(2, "pending")
    with hub.api.control.connect() as db:
        group_d_event_ids = list(
            db.scalars(
                select(outbox.c.event_id)
                .join(event_log, outbox.c.event_id == event_log.c.event_id)
                .where(
                    event_log.c.project_id == project_id,
                    outbox.c.dispatched_at.is_(None),
                )
            ).all()
        )
    assert len(group_d_event_ids) == 2

    with _maint_uow(fixture) as uow:
        db = uow.connection
        db.execute(
            update(outbox)
            .where(outbox.c.event_id.in_(group_a_event_ids))
            .values(dispatched_at=now - timedelta(days=10))
        )
        db.execute(
            update(dispatch_events)
            .where(dispatch_events.c.event_id.in_(group_a_event_ids))
            .values(dispatched_at=now - timedelta(days=10))
        )
        db.execute(
            update(outbox)
            .where(outbox.c.event_id.in_(group_b_event_ids))
            .values(dispatched_at=now - timedelta(days=2))
        )
        db.execute(
            update(dispatch_events)
            .where(dispatch_events.c.event_id.in_(group_b_event_ids))
            .values(dispatched_at=now - timedelta(days=2))
        )
        db.execute(
            update(outbox)
            .where(outbox.c.event_id.in_(group_c_event_ids))
            .values(dispatched_at=now - timedelta(hours=1))
        )
        db.execute(
            update(dispatch_events)
            .where(dispatch_events.c.event_id.in_(group_c_event_ids))
            .values(dispatched_at=now - timedelta(hours=1))
        )
        db.execute(
            update(outbox)
            .where(outbox.c.event_id.in_(group_d_event_ids))
            .values(created_at=now - timedelta(days=10))
        )

    overview_before = queries_app.overview(hub.actor, project_id)

    # ---- 1.7 notification_attempts（终态超期清理，pending 与 unknown+manual_required/query_pending 保护）----
    with _maint_uow(fixture) as uow:
        db = uow.connection
        notif_specs = (
            ("ntf-ret-delivered", "ch-1", "delivered", None, "none"),
            ("ntf-ret-failed", "ch-2", "failed", None, "manual_failed"),
            ("ntf-ret-suppressed", "ch-3", "suppressed", "incident_recovered", "none"),
            ("ntf-ret-pending", "ch-4", "pending", None, "none"),
            ("ntf-ret-unknown-manual", "ch-5", "unknown", None, "manual_required"),
            ("ntf-ret-unknown-query", "ch-6", "unknown", None, "query_pending"),
        )
        for nid, ch_id, st, supp_reason, rec_status in notif_specs:
            db.execute(
                insert(notification_outbox).values(
                    notification_id=nid,
                    incident_id=inc_open_id,
                    policy_id=npol_rev.policy_id,
                    policy_revision=1,
                    channel_id=ch_id,
                    change="opened",
                    recipient_id="oncall-primary",
                    status=st,
                    attempts=1,
                    created_at=now - timedelta(days=45),
                    suppression_reason=supp_reason,
                    reconciliation_status=rec_status,
                )
            )
        attempt_specs = (
            # 应删除（3 条）：终态且非阻塞核对且超 30 天
            ("natt-ret-deliv-old", "ntf-ret-delivered", 1, now - timedelta(days=40), "delivered"),
            ("natt-ret-fail-old", "ntf-ret-failed", 1, now - timedelta(days=35), "failed"),
            ("natt-ret-supp-old", "ntf-ret-suppressed", 1, now - timedelta(days=35), "suppressed"),
            # 应保留（4 条）：终态窗口内 1 条 + pending/unknown 保护 3 条
            ("natt-ret-deliv-fresh", "ntf-ret-delivered", 2, now - timedelta(days=5), "delivered"),
            ("natt-ret-pending-old", "ntf-ret-pending", 1, now - timedelta(days=45), "retryable_failed"),
            ("natt-ret-unk-manual-old", "ntf-ret-unknown-manual", 1, now - timedelta(days=45), "unknown"),
            ("natt-ret-unk-query-old", "ntf-ret-unknown-query", 1, now - timedelta(days=45), "unknown"),
        )
        for aid, nid, att_no, started_at, outcome in attempt_specs:
            db.execute(
                insert(notification_attempts).values(
                    attempt_id=aid,
                    notification_id=nid,
                    attempt_no=att_no,
                    kind="send",
                    started_at=started_at,
                    finished_at=started_at + timedelta(seconds=1),
                    outcome=outcome,
                )
            )

    # ==========================================================================
    # 使用 cloudhelm_worker 最小权限角色真实执行高频业务表清理
    # ==========================================================================
    summary = cleanup_business_tables(hub.worker.normal, now=now, policy=policy)

    # 断言 1：evidence_logs 与 evidence_metrics
    assert summary["evidence_logs"] == 2, summary
    assert summary["evidence_metrics"] == 4, summary
    with hub.api.control.connect() as db:
        rem_logs = db.scalars(select(evidence_logs.c.at).where(evidence_logs.c.binding_id == binding_active)).all()
        rem_m60 = db.scalars(
            select(evidence_metrics.c.at).where(
                evidence_metrics.c.binding_id == binding_active,
                evidence_metrics.c.period_seconds == 60,
            )
        ).all()
        rem_m300 = db.scalars(
            select(evidence_metrics.c.at).where(
                evidence_metrics.c.binding_id == binding_active,
                evidence_metrics.c.period_seconds == 300,
            )
        ).all()
    assert len(rem_logs) == 2 and all(ts >= now - timedelta(hours=2) for ts in rem_logs), rem_logs
    assert len(rem_m60) == 2 and all(ts >= now - timedelta(hours=24) for ts in rem_m60), rem_m60
    assert len(rem_m300) == 2 and all(ts >= now - timedelta(days=7) for ts in rem_m300), rem_m300
    checks.append("evidence_logs_and_metrics_60s_300s_cleaned")

    # 断言 2：delivery_target_observations 与 drift_records（无外键 23503、保留最新观测与未关闭事故引用）
    with hub.api.control.connect() as db:
        rem_active_obs = set(
            db.scalars(
                select(target_observations.c.observation_id).where(target_observations.c.binding_id == binding_active)
            ).all()
        )
        rem_stale_obs = set(
            db.scalars(
                select(target_observations.c.observation_id).where(target_observations.c.binding_id == binding_stale)
            ).all()
        )
        rem_drifts = set(db.scalars(select(drift_records.c.drift_id)).all())

    assert rem_active_obs == {obs_active_open_live, obs_active_open_drift, obs_active_recent}, rem_active_obs
    assert rem_stale_obs == {obs_stale_latest}, rem_stale_obs
    assert rem_drifts == {drift_active_open, drift_active_latest}, rem_drifts
    assert summary["drift_records"] == 2 and summary["delivery_target_observations"] == 5, summary
    checks.append("observations_and_drifts_cleaned_with_latest_and_open_incident_protection")

    # 断言 3：probe_samples（按 sequence 倒序每策略至少保留最新 16 条）
    assert summary["probe_samples"] == 18, summary
    with hub.api.control.connect() as db:
        def _remaining_seqs(pid: str) -> list[int]:
            return [
                int(v)
                for v in db.scalars(
                    select(probe_samples.c.sequence)
                    .where(probe_samples.c.policy_id == pid)
                    .order_by(probe_samples.c.sequence.asc())
                ).all()
            ]

        assert _remaining_seqs(pol_mixed_id) == list(range(13, 29))
        assert _remaining_seqs(pol_all_expired_id) == list(range(5, 21))
        assert _remaining_seqs(pol_small_id) == list(range(1, 11))
        assert _remaining_seqs(pol_mostly_fresh_id) == list(range(3, 23))
    checks.append("probe_samples_cleaned_keeping_at_least_latest_16_per_policy")

    # 断言 4：delivery_remote_samples（按 created_at 清理）
    assert summary["delivery_remote_samples"] == 3, summary
    with hub.api.control.connect() as db:
        rem_rs = set(db.scalars(select(remote_samples.c.id)).all())
    assert rem_rs == rs_fresh_ids and not (rem_rs & rs_expired_ids), rem_rs
    checks.append("delivery_remote_samples_cleaned_by_created_at")

    # 断言 5：agent_run_stream_chunks（终态超期清理，活跃 queued/running 保护）
    assert summary["agent_run_stream_chunks"] == 4, summary
    with hub.api.control.connect() as db:
        rem_chunks = set(
            (row.run_id, int(row.seq))
            for row in db.execute(select(agent_run_stream_chunks.c.run_id, agent_run_stream_chunks.c.seq)).all()
        )
    assert rem_chunks == {
        ("run-ret-succeeded", 3),
        ("run-ret-queued", 1),
        ("run-ret-queued", 2),
        ("run-ret-running", 1),
        ("run-ret-running", 2),
    }, rem_chunks
    checks.append("agent_run_stream_chunks_cleaned_protecting_active_runs")

    # 断言 6：outbox（已分发超期清理，未分发绝不删除）
    assert summary["outbox"] == len(group_a_event_ids) + len(group_b_event_ids), summary
    with hub.api.control.connect() as db:
        rem_outbox = set(db.scalars(select(outbox.c.event_id)).all())
    assert rem_outbox == set(group_c_event_ids) | set(group_d_event_ids), rem_outbox
    checks.append("outbox_cleaned_protecting_undispatched_rows")

    # 断言 7：sync_dispatch_events、sync_streams.retained_from 推进及客户端旧游标 409 snapshot_required
    assert summary["sync_dispatch_events"] == len(group_a_event_ids), summary
    with hub.api.control.connect() as db:
        stream_row = db.execute(
            select(streams.c.retained_from, streams.c.last_cursor).where(streams.c.project_id == project_id)
        ).mappings().one()
        rem_sync_events = set(
            db.scalars(select(dispatch_events.c.event_id).where(dispatch_events.c.project_id == project_id)).all()
        )
    assert int(stream_row["retained_from"]) == max_expired_cursor, (stream_row, max_expired_cursor)
    assert rem_sync_events == set(group_b_event_ids) | set(group_c_event_ids), rem_sync_events

    for stale_cursor in (0, max_expired_cursor - 1):
        try:
            sync_app.poll(
                hub.actor,
                project_id,
                overview_before.stream_id,
                stale_cursor,
                overview_before.permission_revision,
            )
        except SyncBoundaryError as exc:
            assert exc.code == "snapshot_required" and exc.status_code == 409, (exc.code, exc.status_code)
        else:
            raise AssertionError(f"旧游标 {stale_cursor} 预期触发 409 snapshot_required，但调用成功返回")

    # 从 retained_from 开始拉取必须完整返回 B 组与 C 组，继续拉取可搬运并返回未分发 D 组，绝不静默丢事件。
    batch_bc = sync_app.poll(
        hub.actor,
        project_id,
        overview_before.stream_id,
        max_expired_cursor,
        overview_before.permission_revision,
    )
    assert {ev.event_id for ev in batch_bc.events} == set(group_b_event_ids) | set(group_c_event_ids)
    batch_d = sync_app.poll(
        hub.actor,
        project_id,
        overview_before.stream_id,
        batch_bc.cursor,
        overview_before.permission_revision,
    )
    assert {ev.event_id for ev in batch_d.events} == set(group_d_event_ids)
    checks.append("sync_dispatch_events_retained_from_advanced_and_stale_cursor_409_snapshot_required")

    # 断言 8：notification_attempts（终态超期清理，pending/unknown 保护）
    assert summary["notification_attempts"] == 3, summary
    with hub.api.control.connect() as db:
        rem_attempts = set(db.scalars(select(notification_attempts.c.attempt_id)).all())
    assert rem_attempts == {
        "natt-ret-deliv-fresh",
        "natt-ret-pending-old",
        "natt-ret-unk-manual-old",
        "natt-ret-unk-query-old",
    }, rem_attempts
    checks.append("notification_attempts_cleaned_protecting_pending_and_reconciling")

    return {"group": "business_tables_retention", "ok": True, "checks": checks, "summary": dict(summary)}


# ==============================================================================
# 测试组 2：DBOS 历史工作流保留窗口清理（走 DBOS 官方公开接口）
# ==============================================================================


def run_dbos_workflows_retention(hub, fixture) -> dict:
    checks: list[str] = []

    # 2.1 核对 MAINTENANCE_SCHEDULES 与 WORKER_QUEUES（严格保持 10 条队列）
    assert "cloudhelm-data-retention-v1" in MAINTENANCE_SCHEDULES, MAINTENANCE_SCHEDULES
    assert MAINTENANCE_SCHEDULES["cloudhelm-data-retention-v1"] == (
        DATA_RETENTION_WORKFLOW,
        "maintenance",
        "*/15 * * * *",
    ), MAINTENANCE_SCHEDULES["cloudhelm-data-retention-v1"]
    assert len(WORKER_RUNTIME_MOD.WORKER_QUEUES) == 10, WORKER_RUNTIME_MOD.WORKER_QUEUES
    checks.append("maintenance_schedule_registered_and_worker_queues_remain_10")

    project_id = "retention-dbos-workflows"
    _create_project(hub, project_id, "DBOS 历史工作流保留清理测试")
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=None,
    )
    remote = RemoteApplication(hub.worker.normal, client=None)
    binding_id, _, _, _ = _create_target_and_env(hub, delivery_app, remote, project_id, "env-dbos")

    now = _db_now(hub.worker.normal)
    worker_client = client_for(hub.worker.normal)
    dbos_engine = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
    pending_handle = None
    _PENDING_WORKFLOW_STARTED.clear()
    _PENDING_WORKFLOW_RELEASE.clear()

    def _enqueue_and_optionally_cancel(wf_id: str, wf_name: str, queue_name: str, *, cancel: bool) -> None:
        worker_client.enqueue(
            {
                "workflow_name": wf_name,
                "queue_name": queue_name,
                "workflow_id": wf_id,
                "app_version": APPLICATION_VERSION,
                "application_name": APPLICATION_NAME,
                "serialization_type": WorkflowSerializationFormat.PORTABLE,
            },
            wf_id,
        )
        if cancel:
            worker_client.cancel_workflow(wf_id)

    def _dbos_table_counts(connection, wf_ids: tuple[str, ...]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for tbl in ("workflow_status", "workflow_input", "workflow_output", "operation_outputs"):
            counts[tbl] = int(
                connection.scalar(
                    text(f"SELECT count(*) FROM {DBOS_SCHEMA}.{tbl} WHERE workflow_uuid = ANY(:ids)"),
                    {"ids": list(wf_ids)},
                )
                or 0
            )
        return counts

    def _dbos_total_counts(connection) -> dict[str, int]:
        return {
            tbl: int(connection.scalar(text(f"SELECT count(*) FROM {DBOS_SCHEMA}.{tbl}")) or 0)
            for tbl in ("workflow_status", "workflow_input", "workflow_output", "operation_outputs")
        }

    try:
        DBOS(config=DBOSConfig(
            name=APPLICATION_NAME,
            application_version=APPLICATION_VERSION,
            executor_id="cloudhelm-hub-retention-test",
            system_database_engine=dbos_engine,
            dbos_system_schema=DBOS_SCHEMA,
            run_migrations=False,
            serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=False,
            max_executor_threads=4,
            sys_db_polling_concurrency=1,
            enable_otlp=False,
            enable_patching=False,
            log_level="CRITICAL",
            console_log_level="CRITICAL",
        ))
        # 显式传入空队列监听列表，确保 ENQUEUED 工作流保持排队态不被后台线程消费。
        DBOS.listen_queues(())
        DBOS.launch()

        # 2.2 通过真实 DBOS 工作流与 DBOSClient 生成全部终态与活跃态记录
        wf_sched_old_ok = "wf-ret-sched-old-ok"
        wf_sched_old_err = "wf-ret-sched-old-err"
        wf_ephem_old_cancel = "wf-ret-ephem-old-cancel"
        wf_sched_recent_ok = "wf-ret-sched-recent-ok"
        wf_ephem_enqueued = "wf-ret-ephem-enqueued"

        wf_biz_mid_ok = "wf-ret-biz-mid-ok"
        wf_biz_old_ok = "wf-ret-biz-old-ok"
        wf_biz_old_err = "wf-ret-biz-old-err"
        wf_biz_old_cancel = "wf-ret-biz-old-cancel"
        wf_biz_active_ap_queued = "wf-ret-biz-ap-queued"
        wf_biz_active_ap_running = "wf-ret-biz-ap-running"
        wf_biz_active_run_queued = "wf-ret-biz-run-queued"
        wf_biz_active_run_running = "wf-ret-biz-run-running"
        wf_biz_enqueued = "wf-ret-biz-enqueued"
        wf_biz_pending = "wf-ret-biz-pending"

        for wf_id in (
            wf_sched_old_ok,
            wf_sched_recent_ok,
            wf_biz_mid_ok,
            wf_biz_old_ok,
            wf_biz_active_ap_queued,
            wf_biz_active_ap_running,
            wf_biz_active_run_queued,
            wf_biz_active_run_running,
        ):
            with SetWorkflowID(wf_id):
                res = _retention_sample_workflow(wf_id, False)
                assert res["status"] == "ok"

        for wf_id in (wf_sched_old_err, wf_biz_old_err):
            with SetWorkflowID(wf_id):
                try:
                    _retention_sample_workflow(wf_id, True)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError(f"工作流 {wf_id} 预期抛出异常进入 ERROR 状态")

        _enqueue_and_optionally_cancel(wf_ephem_old_cancel, MODEL_PROBE_WORKFLOW, MODEL_PROBE_QUEUE, cancel=True)
        _enqueue_and_optionally_cancel(wf_ephem_enqueued, MODEL_PROBE_WORKFLOW, MODEL_PROBE_QUEUE, cancel=False)
        _enqueue_and_optionally_cancel(wf_biz_old_cancel, AUTOPILOT_WORKFLOW, AUTOPILOT_QUEUE, cancel=True)
        _enqueue_and_optionally_cancel(wf_biz_enqueued, AUTOPILOT_WORKFLOW, AUTOPILOT_QUEUE, cancel=False)

        with SetWorkflowID(wf_biz_pending):
            pending_handle = DBOS.start_workflow(_retention_pending_workflow, wf_biz_pending)
        assert _PENDING_WORKFLOW_STARTED.wait(timeout=10.0), "真实 PENDING 工作流未在预期时间内进入步骤"

        # 调整定时标签与 completed_at（毫秒时间戳）模拟不同年龄，并在业务表写入活跃/终态绑定记录。
        ms_36h_ago = int((now - timedelta(hours=36)).timestamp() * 1000)
        ms_6h_ago = int((now - timedelta(hours=6)).timestamp() * 1000)
        ms_3d_ago = int((now - timedelta(days=3)).timestamp() * 1000)
        ms_10d_ago = int((now - timedelta(days=10)).timestamp() * 1000)

        with _maint_uow(fixture) as uow:
            db = uow.connection
            seed_cmd_id = db.scalar(
                select(event_log.c.command_id).where(event_log.c.project_id == project_id).limit(1)
            )
            assert seed_cmd_id is not None

            for wf_id, sched_name, completed_ms in (
                (wf_sched_old_ok, "cloudhelm-data-retention-v1", ms_36h_ago),
                (wf_sched_old_err, "cloudhelm-external-probe-v1", ms_36h_ago),
                (wf_ephem_old_cancel, None, ms_36h_ago),
                (wf_sched_recent_ok, "cloudhelm-data-retention-v1", ms_6h_ago),
                (wf_biz_mid_ok, None, ms_3d_ago),
                (wf_biz_old_ok, None, ms_10d_ago),
                (wf_biz_old_err, None, ms_10d_ago),
                (wf_biz_old_cancel, None, ms_10d_ago),
                (wf_biz_active_ap_queued, None, ms_10d_ago),
                (wf_biz_active_ap_running, None, ms_10d_ago),
                (wf_biz_active_run_queued, None, ms_10d_ago),
                (wf_biz_active_run_running, None, ms_10d_ago),
            ):
                db.execute(
                    text(
                        f"UPDATE {DBOS_SCHEMA}.workflow_status "
                        "SET schedule_name = :sched, completed_at = :ts, updated_at = :ts "
                        "WHERE workflow_uuid = :wf_id"
                    ),
                    {"sched": sched_name, "ts": completed_ms, "wf_id": wf_id},
                )

            # 写入 autopilot_jobs（1 条已终态可清理 + 2 条 queued/running 必须保护）
            for wf_id, state in (
                (wf_biz_old_ok, "completed"),
                (wf_biz_active_ap_queued, "queued"),
                (wf_biz_active_ap_running, "running"),
            ):
                db.execute(
                    insert(autopilot_jobs).values(
                        workflow_id=wf_id,
                        dedupe_key=f"dedupe-{wf_id}",
                        action="incident.auto_remediate",
                        subject_kind="incident",
                        subject_id=f"inc-{wf_id}",
                        project_id=project_id,
                        source_command_id=seed_cmd_id,
                        expected_permission_revision=1,
                        request_digest=_sha256_text(wf_id),
                        state=state,
                    )
                )

            # 写入 agent_runs（2 条 queued/running 必须保护，各自绑定独立 session）
            for idx, (wf_id, state) in enumerate(
                ((wf_biz_active_run_queued, "queued"), (wf_biz_active_run_running, "running")), start=1,
            ):
                inc_id = f"inc-dbos-run-{idx}"
                sess_id = f"sess-dbos-run-{idx}"
                _insert_incident_row(
                    db,
                    incident_id=inc_id,
                    project_id=project_id,
                    binding_id=binding_id,
                    environment_id="env-dbos",
                    group_key=f"container:dbos-run-{idx}",
                    status="investigating",
                    opened_at=now - timedelta(days=10),
                )
                db.execute(
                    insert(incident_investigations).values(
                        incident_id=inc_id,
                        project_id=project_id,
                        report_json={},
                    )
                )
                db.execute(
                    insert(agent_sessions).values(
                        session_id=sess_id,
                        incident_id=inc_id,
                        source_command_id=seed_cmd_id,
                        epoch_id="ep-dbos",
                        state=state,
                    )
                )
                db.execute(
                    insert(agent_runs).values(
                        run_id=f"run-dbos-{idx}",
                        session_id=sess_id,
                        source_command_id=seed_cmd_id,
                        workflow_id=wf_id,
                        request_digest=_sha256_text(wf_id),
                        start_json={},
                        state=state,
                    )
                )

        deletable_ids = (
            wf_sched_old_ok,
            wf_sched_old_err,
            wf_ephem_old_cancel,
            wf_biz_old_ok,
            wf_biz_old_err,
            wf_biz_old_cancel,
        )
        protected_ids = (
            wf_sched_recent_ok,
            wf_ephem_enqueued,
            wf_biz_mid_ok,
            wf_biz_active_ap_queued,
            wf_biz_active_ap_running,
            wf_biz_active_run_queued,
            wf_biz_active_run_running,
            wf_biz_enqueued,
            wf_biz_pending,
        )

        with hub.worker.normal.connect() as db:
            before_deletable = _dbos_table_counts(db, deletable_ids)
            before_totals = _dbos_total_counts(db)
            pending_status = db.scalar(
                text(f"SELECT status FROM {DBOS_SCHEMA}.workflow_status WHERE workflow_uuid = :wf_id"),
                {"wf_id": wf_biz_pending},
            )
        assert pending_status == "PENDING", pending_status
        assert before_deletable["workflow_status"] == 6, before_deletable
        assert before_deletable["workflow_input"] == 6, before_deletable
        assert before_deletable["workflow_output"] == 4, before_deletable
        assert before_deletable["operation_outputs"] == 4, before_deletable

        # 2.3 使用 cloudhelm_worker 角色的 DBOSClient 真实执行清理（小批量测试分批翻页偏移）
        dbos_policy = RetentionPolicy(
            dbos_scheduled_hours=24,
            dbos_workflow_days=7,
            batch_size=4,
            max_batches_per_table=20,
        )
        summary = cleanup_dbos_workflows(hub.worker.normal, worker_client, now=now, policy=dbos_policy)
        assert summary["dbos_scheduled_workflows"] == 3, summary
        assert summary["dbos_business_workflows"] == 3, summary

        with hub.worker.normal.connect() as db:
            after_deletable = _dbos_table_counts(db, deletable_ids)
            after_totals = _dbos_total_counts(db)
            remaining_protected = set(
                db.scalars(
                    text(f"SELECT workflow_uuid FROM {DBOS_SCHEMA}.workflow_status WHERE workflow_uuid = ANY(:ids)"),
                    {"ids": list(protected_ids)},
                ).all()
            )

        # 验证 4 张 DBOS 系统表关联记录均同步清空且总行数精准减少。
        assert after_deletable == {
            "workflow_status": 0,
            "workflow_input": 0,
            "workflow_output": 0,
            "operation_outputs": 0,
        }, after_deletable
        for tbl in ("workflow_status", "workflow_input", "workflow_output", "operation_outputs"):
            assert before_totals[tbl] - after_totals[tbl] == before_deletable[tbl], (
                tbl, before_totals[tbl], after_totals[tbl], before_deletable[tbl],
            )
        assert remaining_protected == set(protected_ids), (set(protected_ids) - remaining_protected)
        checks.append("dbos_expired_terminal_workflows_and_payload_tables_cleaned")
        checks.append("dbos_active_business_workflows_and_in_window_workflows_protected")

        # 2.4 验证主入口 run_data_retention 的过期调度防抖与正常调度
        stale_res = run_data_retention(
            hub.worker.normal,
            worker_client,
            scheduled_at=now - timedelta(seconds=600),
            now=now,
            policy=dbos_policy,
        )
        assert stale_res == {}, stale_res
        fresh_res = run_data_retention(
            hub.worker.normal,
            worker_client,
            scheduled_at=now,
            now=now,
            policy=dbos_policy,
        )
        assert "dbos_scheduled_workflows" in fresh_res and "sync_dispatch_events" in fresh_res, fresh_res
        checks.append("run_data_retention_schedule_freshness_guard_verified")
    finally:
        _PENDING_WORKFLOW_RELEASE.set()
        if pending_handle is not None:
            try:
                pending_handle.get_result()
            except Exception:
                pass
        try:
            DBOS.destroy(destroy_registry=False, workflow_completion_timeout_sec=5)
        finally:
            worker_client.destroy()
            dbos_engine.dispose()

    return {"group": "dbos_workflows_retention", "ok": True, "checks": checks}


# ==============================================================================
# 测试组 3：运维逻辑修复专项回归
# ==============================================================================


def run_operations_logic_regressions(hub, fixture) -> dict:
    checks: list[str] = []
    register_operations_autopilot_handlers()
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=_noop_enqueuer, autopilot_client=hub.client,
    )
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
        api_client = _build_api_client(
            hub, delivery_app=delivery_app, engineering_registration=eng_worker.registry.registration,
        )
        with closing(api_client) as api:
            def _setup_db_secrets(proj_id: str, binding_id: str) -> dict[str, str]:
                refs: dict[str, str] = {}
                for slot, val in (
                    ("DB_PASS", "retention-db-pass"),
                    ("APP_DB_URL", "postgresql://appuser:retention-db-pass@postgres:5432/appdb"),
                ):
                    sr = api.post(
                        f"/api/projects/{proj_id}/environments/{binding_id}/secrets",
                        json={"name": slot, "kind": "env", "value": val},
                    )
                    assert sr.status_code == 201, sr.text
                    refs[slot] = sr.json()["secret_ref"]
                return refs

            def _trigger_db_incident_and_investigate(
                proj_id: str,
                binding_id: str,
                target: TargetRegistration,
                token: str,
                live_state: EnvironmentState,
            ) -> str:
                # 仅让数据库服务 postgres 停机，应用服务 api 保持 running，精确触发数据库服务禁止重启分支。
                db_down_state = live_state.model_copy(
                    update={
                        "services": {
                            **live_state.services,
                            "postgres": live_state.services["postgres"].model_copy(update={"state": "stopped"}),
                        }
                    }
                )
                _send_observation(remote, token, target, binding_id, db_down_state)
                with UnitOfWork(hub.worker.normal) as uow:
                    evaluate_incidents(uow.connection, binding_id, client=hub.client)
                with hub.api.control.connect() as db:
                    inc_id = db.scalar(
                        select(incidents.c.incident_id).where(
                            incidents.c.binding_id == binding_id,
                            incidents.c.group_key == "container:postgres:service_not_running",
                        )
                    )
                assert inc_id is not None
                wf_inv = _latest_autopilot_job(hub.api.control, "incident.auto_investigate", inc_id)
                assert wf_inv is not None
                inv_out = run_autopilot_job(
                    hub.worker.normal, hub.worker.control, hub.client, wf_inv, runtime=ap_runtime,
                )
                assert inv_out["reason_code"] == "incident_investigation_queued", inv_out
                inv_run_id = api.get(f"/api/projects/{proj_id}/incidents/{inc_id}/investigation").json()["run_id"]
                turn = _run_readonly_investigation_turn(
                    agent_app, inv_run_id, requested_action="request_restart", service="postgres",
                )
                assert turn["state"] == "succeeded", turn
                return inc_id

            # ==================================================================
            # 3.1 数据库服务禁止自动重启后的降级链：允许 restart + rollback -> 降级自动回滚
            # ==================================================================
            proj_rb = "reg-db-fallback-rollback"
            _create_project(
                hub,
                proj_rb,
                "数据库禁重启降级回滚测试",
                automation=ProjectAutomationSettings(
                    default_budget_amount="5",
                    default_budget_currency="USD",
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "restart", "rollback"),
                    ),
                ),
            )
            _configure_offline_model(hub, proj_rb, config_id="reg-m-rb")
            defn_db_v1 = _make_definition(
                COMPOSE_WITH_DB_MIGRATION,
                DESCRIPTOR_WITH_DB_MIGRATION,
                app_py='VERSION = "1"\n',
                migrations={"migrations/versions/0001.py": MIGRATION_0001},
            )
            defn_db_v2 = _make_definition(
                COMPOSE_WITH_DB_MIGRATION,
                DESCRIPTOR_WITH_DB_MIGRATION,
                app_py='VERSION = "2"\n',
                migrations={"migrations/versions/0001.py": MIGRATION_0001},
            )
            rel_db_v1 = _seed_release(
                hub, proj_rb, defn_db_v1, tag="db-fb-suite", seed_salt="db-fb-v1",
                role_salts={"postgres": "shared-pg-fb", "api": "api-fb-v1"},
            )
            rel_db_v2 = _seed_release(
                hub, proj_rb, defn_db_v2, tag="db-fb-suite", seed_salt="db-fb-v2",
                role_salts={"postgres": "shared-pg-fb", "api": "api-fb-v2"},
                repository_id=rel_db_v1.repository_id,
            )
            env_rb, t_rb, tok_rb, _ = _create_target_and_env(hub, delivery_app, remote, proj_rb, "env-db-rb")
            secs_rb = _setup_db_secrets(proj_rb, env_rb)
            _deploy_release(api, remote, proj_rb, env_rb, t_rb, tok_rb, rel_db_v1.release_id, key="db-rb-v1", secret_refs=secs_rb)
            plan_rb_v2, _, st_rb_v2 = _deploy_release(
                api, remote, proj_rb, env_rb, t_rb, tok_rb, rel_db_v2.release_id, key="db-rb-v2", secret_refs=secs_rb,
            )
            _set_preauth(
                hub, proj_rb, env_rb,
                expected_revision=0,
                source_id=rel_db_v1.repository_id,
                actions=("deploy", "restart", "rollback"),
                configuration_plan_id=plan_rb_v2,
                migration="alembic",
                key="db-rb-preauth",
            )
            ch_rb = _create_webhook_channel(api, proj_rb, env_rb, name="回滚降级通道")
            _save_notification_policy(api, proj_rb, env_rb, channel_ids=(ch_rb,), key="db-rb-npol")

            inc_rb = _trigger_db_incident_and_investigate(proj_rb, env_rb, t_rb, tok_rb, st_rb_v2)
            wf_rem_rb = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_rb)
            assert wf_rem_rb is not None
            rem_rb_out = run_autopilot_job(
                hub.worker.normal, hub.worker.control, hub.client, wf_rem_rb, runtime=ap_runtime,
            )
            assert rem_rb_out == {
                "workflow_id": wf_rem_rb,
                "state": "waiting_external",
                "reason_code": "auto_rollback_queued",
            }, rem_rb_out
            d_rb = api.get(f"/api/projects/{proj_rb}/incidents/{inc_rb}").json()
            assert d_rb["remediation"]["restart_count"] == 0
            assert d_rb["remediation"]["rollback_count"] == 1
            assert d_rb["remediation"]["status"] == "waiting_action"
            attempts_rb = _read_attempted_actions(hub.api.control, inc_rb)
            assert any(
                item["kind"] == "restart" and item["outcome"] == "skipped_forbidden_service"
                for item in attempts_rb
            ), attempts_rb
            assert any(item["kind"] == "rollback" and item["outcome"] == "queued" for item in attempts_rb), attempts_rb
            polled_rb = remote.poll(SecretStr(tok_rb), RemotePoll(executor_instance=t_rb.executor_instance, generation=1))
            assert polled_rb.kind == "deployment" and polled_rb.deployment is not None
            assert polled_rb.deployment.plan.release_id == rel_db_v1.release_id
            checks.append("db_restart_forbidden_falls_back_to_rollback")

            # ==================================================================
            # 3.2 数据库服务禁止自动重启后的降级链：允许 restart + repair（回滚未授权）-> 降级自动修复
            # ==================================================================
            proj_rep = "reg-db-fallback-repair"
            _create_project(
                hub,
                proj_rep,
                "数据库禁重启降级修复测试",
                automation=ProjectAutomationSettings(
                    default_budget_amount="5",
                    default_budget_currency="USD",
                    max_auto_rework_attempts=2,
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "restart", "rollback", "repair"),
                    ),
                ),
            )
            _configure_offline_model(hub, proj_rep, config_id="reg-m-rep")

            repo_dir = hub.directory / f"repo-{proj_rep}"
            (repo_dir / "migrations" / "versions").mkdir(parents=True, exist_ok=True)
            _git_cmd(repo_dir, "init", "-b", "main")
            (repo_dir / "compose.yaml").write_text(COMPOSE_WITH_DB_MIGRATION, encoding="utf-8")
            (repo_dir / "cloudhelm.project.json").write_text(
                json.dumps(DESCRIPTOR_WITH_DB_MIGRATION, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            (repo_dir / "Dockerfile").write_text(SAMPLE_DOCKERFILE, encoding="utf-8")
            (repo_dir / "app.py").write_text('VERSION = "1"\n', encoding="utf-8")
            (repo_dir / "migrations" / "versions" / "0001.py").write_text(MIGRATION_0001, encoding="utf-8")
            _git_cmd(repo_dir, "add", ".")
            _git_cmd(repo_dir, "commit", "-qm", "initial db service release")
            commit_rep = _git_cmd(repo_dir, "rev-parse", "HEAD")

            imp_rep = _import_local_git_repo(hub, proj_rep, repo_dir, key="db-rep-import")
            repo_rep_id = imp_rep.source_record.source.source_id
            rel_rep = _seed_release(
                hub,
                proj_rep,
                defn_db_v1,
                tag="db-rep-v1",
                repository_id=repo_rep_id,
                source_revision_id=imp_rep.source_revision_id,
                source_commit=commit_rep,
            )
            env_rep, t_rep, tok_rep, _ = _create_target_and_env(hub, delivery_app, remote, proj_rep, "env-db-rep")
            secs_rep = _setup_db_secrets(proj_rep, env_rep)
            plan_rep, _, st_rep = _deploy_release(
                api, remote, proj_rep, env_rep, t_rep, tok_rep, rel_rep.release_id, key="db-rep-v1", secret_refs=secs_rep,
            )
            # 预授权只授予 restart 与 repair，不含 rollback。
            _set_preauth(
                hub, proj_rep, env_rep,
                expected_revision=0,
                source_id=repo_rep_id,
                actions=("deploy", "restart", "repair"),
                configuration_plan_id=plan_rep,
                migration="alembic",
                key="db-rep-preauth",
            )
            ch_rep = _create_webhook_channel(api, proj_rep, env_rep, name="修复降级通道")
            _save_notification_policy(api, proj_rep, env_rep, channel_ids=(ch_rep,), key="db-rep-npol")

            inc_rep = _trigger_db_incident_and_investigate(proj_rep, env_rep, t_rep, tok_rep, st_rep)
            wf_rem_rep = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_rep)
            assert wf_rem_rep is not None
            rem_rep_out = run_autopilot_job(
                hub.worker.normal, hub.worker.control, hub.client, wf_rem_rep, runtime=ap_runtime,
            )
            assert rem_rep_out == {
                "workflow_id": wf_rem_rep,
                "state": "waiting_external",
                "reason_code": "auto_repair_queued",
            }, rem_rep_out
            d_rep = api.get(f"/api/projects/{proj_rep}/incidents/{inc_rep}").json()
            assert d_rep["remediation"]["restart_count"] == 0
            assert d_rep["remediation"]["repair_count"] == 1
            assert d_rep["remediation"]["status"] == "waiting_action"
            attempts_rep = _read_attempted_actions(hub.api.control, inc_rep)
            assert any(
                item["kind"] == "restart" and item["outcome"] == "skipped_forbidden_service"
                for item in attempts_rep
            ), attempts_rep
            assert any(item["kind"] == "repair" and item["outcome"] == "queued" for item in attempts_rep), attempts_rep
            rep_view = api.get(f"/api/projects/{proj_rep}/incidents/{inc_rep}/repair").json()
            assert rep_view["origin"] == "automatic" and rep_view["task_id"] is not None
            checks.append("db_restart_forbidden_falls_back_to_repair")

            # ==================================================================
            # 3.3 数据库服务禁止自动重启后的降级链：仅允许 restart -> 停在 waiting_human 并保留原原因码
            # ==================================================================
            proj_only = "reg-db-restart-only"
            _create_project(
                hub,
                proj_only,
                "数据库禁重启仅重启策略测试",
                automation=ProjectAutomationSettings(
                    default_budget_amount="5",
                    default_budget_currency="USD",
                    incident_investigation_budget_amount="1",
                    delivery_policy=DeliveryPolicy(
                        auto_deploy=True,
                        monitoring="disabled",
                        incident_actions=("investigate", "restart"),
                    ),
                ),
            )
            _configure_offline_model(hub, proj_only, config_id="reg-m-only")
            rel_only = _seed_release(hub, proj_only, defn_db_v1, tag="db-only-v1")
            env_only, t_only, tok_only, _ = _create_target_and_env(hub, delivery_app, remote, proj_only, "env-db-only")
            secs_only = _setup_db_secrets(proj_only, env_only)
            plan_only, _, st_only = _deploy_release(
                api, remote, proj_only, env_only, t_only, tok_only, rel_only.release_id,
                key="db-only-v1", secret_refs=secs_only,
            )
            _set_preauth(
                hub, proj_only, env_only,
                expected_revision=0,
                source_id=rel_only.repository_id,
                actions=("deploy", "restart"),
                configuration_plan_id=plan_only,
                migration="alembic",
                key="db-only-preauth",
            )
            ch_only = _create_webhook_channel(
                api, proj_only, env_only, name="仅重启停止通知通道", url="http://127.0.0.1:19951/hooks",
            )
            _save_notification_policy(api, proj_only, env_only, channel_ids=(ch_only,), key="db-only-npol")

            inc_only = _trigger_db_incident_and_investigate(proj_only, env_only, t_only, tok_only, st_only)
            wf_rem_only = _latest_autopilot_job(hub.api.control, "incident.auto_remediate", inc_only)
            assert wf_rem_only is not None
            rem_only_out = run_autopilot_job(
                hub.worker.normal, hub.worker.control, hub.client, wf_rem_only, runtime=ap_runtime,
            )
            assert rem_only_out == {
                "workflow_id": wf_rem_only,
                "state": "waiting_user",
                "reason_code": "database_or_init_service_restart_forbidden",
            }, rem_only_out
            d_only = api.get(f"/api/projects/{proj_only}/incidents/{inc_only}").json()
            assert d_only["remediation"]["status"] == "waiting_human"
            assert d_only["remediation"]["stop_reason"] == "database_or_init_service_restart_forbidden"
            assert d_only["remediation"]["pending_todo_kind"] == "manual_intervention_required"
            attempts_only = _read_attempted_actions(hub.api.control, inc_only)
            assert any(
                item["kind"] == "restart" and item["outcome"] == "skipped_forbidden_service"
                for item in attempts_only
            ), attempts_only
            stop_notice_auto = next(
                (item for item in d_only["notifications"] if item["change"] == "remediation_stopped"), None,
            )
            assert stop_notice_auto is not None and stop_notice_auto["message_detail"]
            assert "数据库或初始化服务" in stop_notice_auto["message_detail"]
            checks.append("db_restart_forbidden_only_restart_stops_waiting_human_with_original_reason")

            # ==================================================================
            # 3.4 通知 message_detail 独立列防重试丢失 & suppression_reason 显式写入
            # ==================================================================
            proj_notif = "reg-notification-fields"
            _create_project(hub, proj_notif, "通知摘要防丢失与抑制原因显式写入测试")
            defn_simple = _make_definition(COMPOSE_SIMPLE_APP, DESCRIPTOR_SIMPLE_APP)
            rel_simple = _seed_release(hub, proj_notif, defn_simple, tag="notif-simple-v1")
            env_n, t_n, tok_n, _ = _create_target_and_env(hub, delivery_app, remote, proj_notif, "env-notif")
            _, _, st_n = _deploy_release(api, remote, proj_notif, env_n, t_n, tok_n, rel_simple.release_id, key="notif-v1")

            ch_n = _create_webhook_channel(
                api, proj_notif, env_n, name="通知回归通道", url="http://127.0.0.1:19952/hooks", max_retries=2,
            )
            _save_notification_policy(
                api, proj_notif, env_n, channel_ids=(ch_n,), key="notif-pol", retry_seconds=60,
            )

            # 3.4a 构造 remediation_stopped 通知：第 1 次 Webhook 503 覆写 last_detail，第 2 次重试完整保留原始停止摘要
            t_notif = _db_now(hub.worker.normal) + timedelta(seconds=5)
            st_n_down = st_n.model_copy(
                update={"services": {**st_n.services, "api": st_n.services["api"].model_copy(update={"state": "stopped"})}}
            )
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n_down, t_notif)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_notif)
            with hub.api.control.connect() as db:
                inc_msg_row = db.execute(
                    select(incidents).where(incidents.c.binding_id == env_n).order_by(incidents.c.opened_at.desc()).limit(1)
                ).mappings().one()
            inc_msg_id = str(inc_msg_row["incident_id"])
            inc_msg_obj = Incident.model_validate(inc_msg_row["value_json"])

            original_stop_summary = "原因：数据库服务禁止自动重启且未授权回滚；已尝试：调查 1 次；请值班人员核对现场。"
            with UnitOfWork(hub.worker.normal) as uow:
                created_stop_ids = enqueue_incident_notifications(
                    uow.connection, inc_msg_obj, "remediation_stopped", t_notif, detail=original_stop_summary,
                )
            assert len(created_stop_ids) == 1
            stop_nid = created_stop_ids[0]

            # 先清空同批其他待发通知避免干扰，重点核验 remediation_stopped 的两次投递
            stop_webhook_payloads: list[dict] = []

            def _flaky_stop_transport(req: httpx.Request) -> httpx.Response:
                body = json.loads(req.content.decode("utf-8"))
                if body.get("notification_id") == stop_nid:
                    stop_webhook_payloads.append(body)
                    if len(stop_webhook_payloads) == 1:
                        return httpx.Response(503, text="upstream network error temporary unavailable")
                    return httpx.Response(200, json={"receipt_id": "rcpt-stop-retry-ok"})
                return httpx.Response(204)

            # 第 1 次派发：503 失败覆写 last_detail，但 message_detail 必须纹丝不动
            ops_notifications.dispatch_due(
                hub.worker.normal, limit=32, now=t_notif, transport=httpx.MockTransport(_flaky_stop_transport),
            )
            assert len(stop_webhook_payloads) == 1
            with hub.api.control.connect() as db:
                row_after_fail = db.execute(
                    select(
                        notification_outbox.c.status,
                        notification_outbox.c.attempts,
                        notification_outbox.c.last_detail,
                        notification_outbox.c.message_detail,
                    ).where(notification_outbox.c.notification_id == stop_nid)
                ).mappings().one()
            assert row_after_fail["status"] == "pending" and int(row_after_fail["attempts"]) == 1, row_after_fail
            assert row_after_fail["last_detail"] != original_stop_summary
            assert row_after_fail["last_detail"] and "503" in row_after_fail["last_detail"], row_after_fail
            assert row_after_fail["message_detail"] == original_stop_summary

            # 第 2 次重试成功：验证第 2 次 Webhook 实际正文与 NotificationView.message_detail 均完整保留原始摘要
            t_retry = t_notif + timedelta(seconds=65)
            ops_notifications.dispatch_due(
                hub.worker.normal, limit=32, now=t_retry, transport=httpx.MockTransport(_flaky_stop_transport),
            )
            assert len(stop_webhook_payloads) == 2
            second_payload = stop_webhook_payloads[1]
            assert second_payload["change"] == "remediation_stopped"
            assert second_payload.get("detail") == original_stop_summary, second_payload

            with hub.api.control.connect() as db:
                views = list_incident_notifications(db, inc_msg_id)
            stop_view = next(item for item in views if item.notification_id == stop_nid)
            assert stop_view.status == "delivered" and stop_view.attempts == 2
            assert stop_view.message_detail == original_stop_summary
            checks.append("remediation_stopped_message_detail_preserved_across_retry")

            # 恢复第一个事故以便在独立故障上验证 suppression_reason 显式写入
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n, t_retry + timedelta(seconds=5))
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_retry + timedelta(seconds=5))

            # 3.4b 事故确认 -> notification_outbox.suppression_reason 显式写入 incident_acknowledged
            t_ack_inc = t_retry + timedelta(seconds=20)
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n_down, t_ack_inc)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_ack_inc)
            with hub.api.control.connect() as db:
                inc_ack_id = db.scalar(
                    select(incidents.c.incident_id)
                    .where(incidents.c.binding_id == env_n, incidents.c.status == "investigating")
                    .order_by(incidents.c.opened_at.desc())
                    .limit(1)
                )
            assert inc_ack_id is not None and inc_ack_id != inc_msg_id
            ack_resp = api.post(
                f"/api/projects/{proj_notif}/incidents/{inc_ack_id}/actions",
                json=IncidentAction(action="acknowledge").model_dump(mode="json"),
                headers={"Idempotency-Key": "reg-ack-suppress"},
            )
            assert ack_resp.status_code == 200, ack_resp.text
            with hub.api.control.connect() as db:
                ack_outbox = db.execute(
                    select(notification_outbox.c.status, notification_outbox.c.suppression_reason)
                    .where(
                        notification_outbox.c.incident_id == inc_ack_id,
                        notification_outbox.c.change == "opened",
                    )
                ).mappings().one()
            assert ack_outbox["status"] == "suppressed"
            assert ack_outbox["suppression_reason"] == "incident_acknowledged", ack_outbox

            # 恢复该事故并开启下一事故验证事故恢复抑制原因
            t_ack_rec = t_ack_inc + timedelta(seconds=10)
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n, t_ack_rec)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_ack_rec)

            # 3.4c 事故恢复 -> notification_outbox.suppression_reason 显式写入 incident_recovered
            t_rec_open = t_ack_rec + timedelta(seconds=15)
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n_down, t_rec_open)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_rec_open)
            with hub.api.control.connect() as db:
                inc_rec_id = db.scalar(
                    select(incidents.c.incident_id)
                    .where(incidents.c.binding_id == env_n, incidents.c.status == "investigating")
                    .order_by(incidents.c.opened_at.desc())
                    .limit(1)
                )
            assert inc_rec_id is not None and inc_rec_id != inc_ack_id

            t_rec_done = t_rec_open + timedelta(seconds=10)
            _sync_obs_at(remote, tok_n, t_n, env_n, st_n, t_rec_done)
            with UnitOfWork(hub.worker.normal) as uow:
                evaluate_incidents(uow.connection, env_n, now=t_rec_done)
            with hub.api.control.connect() as db:
                rec_outbox = db.execute(
                    select(notification_outbox.c.status, notification_outbox.c.suppression_reason)
                    .where(
                        notification_outbox.c.incident_id == inc_rec_id,
                        notification_outbox.c.change == "opened",
                    )
                ).mappings().one()
            assert rec_outbox["status"] == "suppressed"
            assert rec_outbox["suppression_reason"] == "incident_recovered", rec_outbox

            # 3.4d 核实表 CHECK 约束拦截非法抑制原因或 suppressed 缺抑制原因
            with _maint_uow(fixture) as uow:
                db = uow.connection
                for bad_values in (
                    {"suppression_reason": "invalid_reason"},
                    {"status": "suppressed", "suppression_reason": None},
                ):
                    try:
                        with db.begin_nested():
                            db.execute(
                                update(notification_outbox)
                                .where(
                                    notification_outbox.c.incident_id == inc_rec_id,
                                    notification_outbox.c.change == "opened",
                                )
                                .values(**bad_values)
                            )
                    except DBAPIError as exc:
                        assert getattr(exc.orig, "sqlstate", None) == "23514", exc.orig
                    else:
                        raise AssertionError(f"表 CHECK 约束应拒绝非法抑制字段写入：{bad_values}")
            checks.append("suppression_reason_explicitly_written_and_checked_by_constraint")

    return {"group": "operations_logic_regressions", "ok": True, "checks": checks}


# ==============================================================================
# 主入口：依次执行全部 3 组集成测试并输出 JSON 汇总
# ==============================================================================


def main() -> int:
    started = time.monotonic()
    groups_spec = (
        ("business_tables_retention", run_business_tables_retention),
        ("dbos_workflows_retention", run_dbos_workflows_retention),
        ("operations_logic_regressions", run_operations_logic_regressions),
    )
    results: list[dict] = []

    with TemporaryDirectory(prefix="ch-retention-root-") as root:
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
        "suite": "operations_retention",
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
