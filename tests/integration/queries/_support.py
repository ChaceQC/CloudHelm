"""阶段 7 测试共用工具：SQL/连接池/审计统计探针、实时 Uvicorn/SSE、隔离项目与部署辅助函数。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
from pathlib import Path
import re
import secrets
import socket
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
from pydantic import SecretStr
import rfc8785
from sqlalchemy import event, func, select
import uvicorn

from database.uow import UnitOfWork
from modules.collaboration.application import TaskApplication
from modules.collaboration.project_inputs import project_checks, register_project_inputs
from modules.collaboration.records import contract_digest, register_fact_source, register_reference
from modules.delivery.deployment_planning import SUPPORTED_STEPS
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.tables import audit_records
from modules.projects.commands import ProjectApplication
from modules.queries.application import QueryApplication
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.readiness import DeploymentCheck
from packages.contracts.deployments.records import EnvironmentState, TargetRegistration
from packages.contracts.deployments.requests import CreateEnvironmentRequest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.projects.settings import (
    CreateProjectApiRequest,
    ProjectAutomationSettings,
)
from packages.contracts.tasks.facts import (
    MethodMetadata,
    RegisteredReference,
    SourceMetadata,
    TaskFactSource,
)
from packages.contracts.tasks.requests import CreateTaskRequest, TaskBudget, TaskDeclaration
from tests.e2e import universal_compose_release as compose_release

API_SCHEMA = importlib.import_module("services.hub-api.contracts").API_SCHEMA_REVISION
DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=1024**3, pids=64)
HOST_CAPACITY = ResourceVector(memory_mib=2048, cpu_millicores=2000, disk_bytes=8 * 1024**3, pids=512)

_AUTH_TABLE_PATTERN = re.compile(
    r"\b(?:cloudhelm\.)?(users|device_sessions|project_policies|role_bindings)\b",
    re.IGNORECASE,
)


@dataclass
class PoolCounter:
    """单个连接池的 SQL、事务、权限表查询与连接等待统计。"""

    sql_count: int = 0
    tx_count: int = 0
    tx_ms_total: float = 0.0
    checkout_count: int = 0
    checkout_wait_ms_total: float = 0.0
    checkout_wait_ms_max: float = 0.0
    auth_sql_count: int = 0
    auth_table_hits: dict[str, int] = field(default_factory=lambda: {
        "users": 0,
        "device_sessions": 0,
        "project_policies": 0,
        "role_bindings": 0,
    })

    def to_dict(self) -> dict[str, object]:
        avg_tx = round(self.tx_ms_total / self.tx_count, 3) if self.tx_count else 0.0
        return {
            "sql_count": self.sql_count,
            "tx_count": self.tx_count,
            "tx_ms_total": round(self.tx_ms_total, 3),
            "tx_ms_avg": avg_tx,
            "checkout_count": self.checkout_count,
            "checkout_wait_ms_total": round(self.checkout_wait_ms_total, 3),
            "checkout_wait_ms_max": round(self.checkout_wait_ms_max, 3),
            "auth_sql_count": self.auth_sql_count,
            "auth_table_hits": dict(self.auth_table_hits),
        }


class DualPoolAuditProbe:
    """严格复刻 baseline.md 口径，同时观测 normal 与 control 连接池以及独立连接的 audit_records 增量。"""

    def __init__(self, normal_engine, control_engine, audit_count_engine) -> None:
        self._normal = normal_engine
        self._control = control_engine
        self._audit_engine = audit_count_engine
        self._lock = threading.Lock()
        self._active = False
        self._counters: dict[str, PoolCounter] = {
            "normal": PoolCounter(),
            "control": PoolCounter(),
        }
        self._tx_starts: dict[tuple[str, int], float] = {}
        self._orig_do_get: dict[str, object] = {}
        self._listeners: list[tuple[object, str, object]] = []
        self._audit_start = 0

    def _audit_total(self) -> int:
        with self._audit_engine.connect() as conn:
            return int(conn.scalar(select(func.count()).select_from(audit_records)) or 0)

    def _attach(self, name: str, engine) -> None:
        def on_before_cursor(conn, cursor, statement, parameters, context, executemany):
            del conn, cursor, parameters, context, executemany
            if not self._active:
                return
            matched = set(_AUTH_TABLE_PATTERN.findall(statement or ""))
            with self._lock:
                counter = self._counters[name]
                counter.sql_count += 1
                if matched:
                    counter.auth_sql_count += 1
                    for tbl in matched:
                        key = tbl.lower()
                        if key in counter.auth_table_hits:
                            counter.auth_table_hits[key] += 1

        def on_begin(conn):
            if not self._active:
                return
            raw_id = id(conn.connection.dbapi_connection)
            now = time.perf_counter()
            with self._lock:
                self._counters[name].tx_count += 1
                self._tx_starts[(name, raw_id)] = now

        def on_checkin(dbapi_conn, conn_record):
            del conn_record
            if not self._active or dbapi_conn is None:
                return
            now = time.perf_counter()
            with self._lock:
                started = self._tx_starts.pop((name, id(dbapi_conn)), None)
                if started is not None:
                    self._counters[name].tx_ms_total += (now - started) * 1000.0

        event.listen(engine, "before_cursor_execute", on_before_cursor)
        event.listen(engine, "begin", on_begin)
        event.listen(engine.pool, "checkin", on_checkin)
        self._listeners.append((engine, "before_cursor_execute", on_before_cursor))
        self._listeners.append((engine, "begin", on_begin))
        self._listeners.append((engine.pool, "checkin", on_checkin))

        pool = engine.pool
        orig_do_get = pool._do_get
        self._orig_do_get[name] = (pool, orig_do_get)

        def timed_do_get():
            if not self._active:
                return orig_do_get()
            t0 = time.perf_counter()
            conn = orig_do_get()
            wait_ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                c = self._counters[name]
                c.checkout_count += 1
                c.checkout_wait_ms_total += wait_ms
                if wait_ms > c.checkout_wait_ms_max:
                    c.checkout_wait_ms_max = wait_ms
            return conn

        pool._do_get = timed_do_get

    def _detach(self) -> None:
        self._active = False
        for target, ev_name, fn in reversed(self._listeners):
            event.remove(target, ev_name, fn)
        self._listeners.clear()
        for pool, orig in self._orig_do_get.values():
            pool._do_get = orig
        self._orig_do_get.clear()

    @contextmanager
    def measure(self):
        self._counters = {"normal": PoolCounter(), "control": PoolCounter()}
        self._tx_starts.clear()
        self._attach("normal", self._normal)
        self._attach("control", self._control)
        self._audit_start = self._audit_total()
        t0 = time.perf_counter()
        self._active = True
        result: dict[str, object] = {}
        try:
            yield result
        finally:
            self._active = False
            wall_seconds = time.perf_counter() - t0
            audit_delta = self._audit_total() - self._audit_start
            self._detach()
            normal = self._counters["normal"]
            control = self._counters["control"]
            total_sql = normal.sql_count + control.sql_count
            total_tx = normal.tx_count + control.tx_count
            total_tx_ms = normal.tx_ms_total + control.tx_ms_total
            result.update({
                "wall_seconds": round(wall_seconds, 4),
                "total_sql": total_sql,
                "total_tx": total_tx,
                "total_tx_ms": round(total_tx_ms, 3),
                "avg_tx_ms": round(total_tx_ms / total_tx, 3) if total_tx else 0.0,
                "audit_rows_added": audit_delta,
                "normal": normal.to_dict(),
                "control": control.to_dict(),
            })


def reserve_free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_uvicorn(app, *, port: int | None = None) -> tuple[str, int, uvicorn.Server, threading.Thread]:
    selected_port = port if port is not None else reserve_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=selected_port, log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        assert time.monotonic() < deadline, "测试 Uvicorn 服务启动超时"
        time.sleep(0.02)
    return f"http://127.0.0.1:{selected_port}", selected_port, server, thread


def stop_uvicorn(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=6.0)


def iter_sse_events(response: httpx.Response):
    event_name: str | None = None
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if event_name is not None or data_lines:
                raw_data = "\n".join(data_lines)
                yield event_name or "message", json.loads(raw_data) if raw_data else {}
                event_name = None
                data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def fake_inspect_delivery(manifest, *_args, **_kwargs):
    checks = [
        DeploymentCheck(kind="https", passed=True, code="deployment_https_ready", detail="离线通道"),
    ]
    for role in manifest.definition.output_roles:
        checks.append(
            DeploymentCheck(
                kind="archive",
                role=role,
                passed=True,
                code="deployment_archive_verified",
                detail="离线归档",
            )
        )
    return tuple(checks)


def create_secret_key_file(directory: Path, name: str) -> Path:
    path = directory / name
    path.write_bytes(secrets.token_bytes(32))
    path.chmod(0o600)
    return path


def create_project(
    hub,
    project_id: str,
    name: str,
    *,
    automation: ProjectAutomationSettings | None = None,
    key: str | None = None,
):
    res = ProjectApplication(hub.api.normal).create_project(
        hub.actor,
        CreateProjectApiRequest(project_id=project_id, name=name, automation=automation),
        idempotency_key=key or f"create-proj-{project_id}",
    )
    assert res.status_code == 201, (res.status_code, res.body)
    return res.body


def register_synthetic_source(engine, actor, project_id: str, *, repo_id: str = "qry-repo") -> EngineeringRef:
    commit = hashlib.sha1(f"src-{project_id}-{repo_id}".encode("utf-8")).hexdigest()
    source_meta = SourceMetadata(commit=commit)
    source_bytes = rfc8785.dumps(source_meta.model_dump(mode="json"))
    source_ref = EngineeringRef(
        kind="source",
        object_id=repo_id,
        revision=commit,
        authority="projects",
        digest="sha256:" + hashlib.sha256(source_bytes).hexdigest(),
        digest_algorithm="sha256",
    )
    method_meta = MethodMetadata(description="阶段7测试源码登记")
    method_ref = EngineeringRef(
        kind="method",
        object_id=f"{repo_id}-method",
        revision="1",
        authority="projects",
        digest=contract_digest(method_meta),
        digest_algorithm="sha256",
    )
    with UnitOfWork(engine) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, actor, resource, "project.manage")
        archive = authorize_current(uow, actor, resource, "fact.archive")
        fact_source = TaskFactSource(
            project_id=project_id,
            source_id=f"{repo_id}-provider",
            producer_domain="projects",
            authority="projects",
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        )
        register_fact_source(uow.connection, fact_source, authorization=manage.envelope)
        register_reference(
            uow.connection,
            RegisteredReference(
                project_id=project_id,
                registration_id=f"{repo_id}-reg-1",
                source_id=f"{repo_id}-provider",
                source_record_id=f"{repo_id}-1",
                reference=source_ref,
                metadata=source_meta,
                observed_at_utc=datetime.now(UTC),
            ),
            source_bytes=source_bytes,
            authorization=archive.envelope,
        )
    return source_ref


def create_draft_task(
    engine,
    tasks_app: TaskApplication,
    actor,
    project_id: str,
    project_revision: int,
    source_ref: EngineeringRef,
    *,
    title: str,
    key: str,
    shared_refs: dict[str, EngineeringRef] | None = None,
):
    if shared_refs is None:
        with UnitOfWork(engine) as uow:
            _, refs = register_project_inputs(
                uow, actor, project_id, key, source_ref, project_checks(None), f"目标-{title}", (), "disabled",
            )
    else:
        refs = shared_refs
    decl = TaskDeclaration(
        title=title,
        goal=f"目标-{title}",
        budget=TaskBudget(amount="1", currency="USD"),
        **refs,
    )
    res = tasks_app.create(
        actor,
        project_id,
        CreateTaskRequest(expected_project_revision=project_revision, declaration=decl),
        idempotency_key=f"draft-{key}",
    )
    assert res.status_code == 201, (res.status_code, res.body)
    return res.body


def create_target_and_env(
    hub,
    delivery_app,
    remote,
    project_id: str,
    env_name: str,
    *,
    host_id: str | None = None,
    capacity: ResourceVector = HOST_CAPACITY,
    send_observation: bool = True,
    emergency_enabled: bool = False,
    register_pool: bool = True,
) -> tuple[str, TargetRegistration, str]:
    target = TargetRegistration(
        physical_host_id=host_id or f"host-{project_id}-{env_name}",
        target_id=f"target-{project_id}-{env_name}",
        installation_id=f"inst-{project_id}-{env_name}-{secrets.token_hex(6)}",
        executor_instance=f"exec-{env_name}",
        generation=1,
        docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=capacity,
        emergency_enabled=emergency_enabled,
    )
    if register_pool:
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
            credential_id=f"cred-{project_id}-{env_name}-{uuid4().hex[:8]}",
            project_id=project_id,
            target_id=target.target_id,
            installation_id=target.installation_id,
            token=SecretStr(token),
            expires_at=datetime.now(UTC) + timedelta(hours=2),
            allow_api_bootstrap=True,
        )
    res = delivery_app.command(
        hub.actor,
        project_id,
        CreateEnvironmentRequest(
            environment_id=env_name,
            target_id=target.target_id,
            installation_id=target.installation_id,
        ),
        idempotency_key=f"env-{project_id}-{env_name}",
    )
    assert res.status_code == 201, (res.status_code, res.body)
    binding_id = res.body.object_id
    if send_observation:
        compose_release._observe_and_send(remote, token, target, binding_id, EnvironmentState(environment_revision=0))
    return binding_id, target, token


def build_queries_app(hub, *, delivery_app, releases_app=None, sync_epoch: str = "phase7-epoch", notifier=None, port: int | None = None):
    app = importlib.import_module("services.hub-api.app").create_app()
    origin = f"http://127.0.0.1:{port}" if port is not None else "http://testserver"
    app.state.runtime = SimpleNamespace(
        pools=hub.api,
        client=hub.client,
        projects=ProjectApplication(hub.api.normal),
        tasks=hub.tasks,
        agents=hub.agents,
        delivery=delivery_app,
        releases=releases_app,
        queries=QueryApplication(hub.api.normal, sync_epoch),
        notifier=notifier,
        sync_epoch=sync_epoch,
        preview_environments=SimpleNamespace(
            installation=SimpleNamespace(management_origin=origin, preview_domain="preview.invalid"),
        ),
    )
    return app


def insert_delivery_record(
    uow,
    actor,
    *,
    delivery_id: str,
    project_id: str,
    origin: str,
    source_id: str,
    source_revision_id: str | None,
    source_commit: str,
    target_branch: str,
    project_revision: int,
    policy: dict,
    binding_ids: list[str],
    task_id: str | None = None,
    release_id: str | None = None,
    incident_id: str | None = None,
    parent_delivery_id: str | None = None,
    tag: str | None = None,
) -> str:
    """落库一条带独立合法 command_id 的 project_deliveries 记录，并返回其 command_id。"""
    from sqlalchemy import insert as sa_insert

    from modules.projects.tables import project_deliveries
    from tests.fixtures.hub import _save_seed_command

    env, _ = _save_seed_command(uow, actor, project_id, "seed-delivery-r1", tag or delivery_id)
    uow.connection.execute(sa_insert(project_deliveries).values(
        delivery_id=delivery_id,
        project_id=project_id,
        origin=origin,
        task_id=task_id,
        command_id=env.command_id,
        source_id=source_id,
        source_revision_id=source_revision_id,
        source_commit=source_commit,
        target_branch=target_branch,
        project_revision=project_revision,
        policy_json=policy,
        binding_ids=binding_ids,
        release_id=release_id,
        incident_id=incident_id,
        parent_delivery_id=parent_delivery_id,
    ))
    return env.command_id
