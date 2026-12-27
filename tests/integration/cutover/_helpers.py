"""阶段 8 验收通用辅助：脱敏结果构造、认证、SSE 解析、数据库核对与离线可控模型流。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import partial
import hashlib, importlib, json, re, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from dbos import DBOS
import httpx
from pydantic import SecretStr
import rfc8785
from sqlalchemy import func, select, text

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime import application as agent_app_mod
from modules.agent_runtime.tables import agent_run_stream_chunks, agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.collaboration.project_inputs import project_checks, register_project_inputs
from modules.collaboration.records import contract_digest, register_fact_source, register_reference
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.sessions import CreateUserRequest, IssueSessionRequest
from packages.contracts.tasks.facts import MethodMetadata, RegisteredReference, SourceMetadata, TaskFactSource
from packages.contracts.tasks.requests import CreateTaskRequest, TaskBudget, TaskDeclaration
from tests.fixtures.agent_mock import FastDevRouter, _extract_round_state, _sse_tool_call

API_SCHEMA = importlib.import_module("services.hub-api.contracts").API_SCHEMA_REVISION
_SECRET_LEAK_RE = re.compile(r"(chra1_|chru1_|Bearer\s+[A-Za-z0-9._-]+|postgresql\+psycopg://)")


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def assert_sanitized(payload: object) -> None:
    """校验返回结果中不包含明文令牌或数据库连接串。"""
    match = _SECRET_LEAK_RE.search(json.dumps(payload, ensure_ascii=False, default=str))
    if match is not None:
        raise AssertionError(f"脱敏检查发现疑似敏感片段前缀：{match.group(0)[:12]}")


def make_result(
    *, group: str, title: str, started_monotonic: float, started_at: str,
    operation_ids: list[str] | set[str], details: dict[str, object],
) -> dict[str, object]:
    """按阶段 8 统一脱敏结构组装验收结果。"""
    result: dict[str, object] = {
        "group": group,
        "title": title,
        "status": "passed",
        "started_at": started_at,
        "finished_at": utc_now_iso(),
        "duration_seconds": round(time.monotonic() - started_monotonic, 3),
        "operation_ids": sorted({item for item in operation_ids if item}),
        "details": details,
    }
    assert_sanitized(result)
    return result


def auth_headers(bearer: SecretStr, *, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": "Bearer " + bearer.get_secret_value(), "X-CloudHelm-Api-Schema": API_SCHEMA}
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def create_user_session(admin_engine, runtime_dir: Path, *, user_id: str, display_name: str) -> tuple[str, SecretStr]:
    maintenance = IdentityMaintenance(admin_engine)
    maintenance.create_user(CreateUserRequest(user_id=user_id, display_name=display_name))
    cred_file = runtime_dir / f"{user_id}-session"
    session = maintenance.issue_session(IssueSessionRequest(user_id=user_id, credential_file=str(cred_file)))
    return session.session_id, SecretStr(cred_file.read_text(encoding="utf-8").strip())


def wait_until(
    predicate: Callable[[], object], *, timeout: float = 60.0, interval: float = 0.1,
    label: str = "condition", on_timeout: Callable[[], str] | None = None,
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(interval)
    raise AssertionError(f"等待 {label} 超时（>{timeout}s）：{on_timeout() if on_timeout else ''}")


def iter_sse_events(response: httpx.Response):
    event_name: str | None = None
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if event_name is not None or data_lines:
                raw = "\n".join(data_lines)
                yield event_name or "message", json.loads(raw) if raw else {}
                event_name, data_lines = None, []
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())


def pg_worker_connection_count(admin_engine) -> int:
    with admin_engine.connect() as conn:
        count = conn.scalar(text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND usename = 'cloudhelm_worker'"
        ))
        return int(count or 0)


def query_dbos_workflows(admin_engine, workflow_ids: list[str] | None = None) -> list[dict[str, object]]:
    with admin_engine.connect() as conn:
        if workflow_ids:
            rows = conn.execute(
                text("SELECT workflow_uuid, name, status, queue_name FROM dbos.workflow_status WHERE workflow_uuid = ANY(:ids)"),
                {"ids": list(workflow_ids)},
            ).mappings().all()
        else:
            rows = conn.execute(text(
                "SELECT workflow_uuid, name, status, queue_name FROM dbos.workflow_status ORDER BY created_at ASC"
            )).mappings().all()
        return [dict(row) for row in rows]


def register_synthetic_source(engine, actor, project_id: str, *, repo_id: str) -> EngineeringRef:
    commit = hashlib.sha1(f"cutover-src-{project_id}-{repo_id}".encode("utf-8")).hexdigest()
    source_meta = SourceMetadata(commit=commit)
    source_bytes = rfc8785.dumps(source_meta.model_dump(mode="json"))
    source_ref = EngineeringRef(
        kind="source", object_id=repo_id, revision=commit, authority="projects",
        digest="sha256:" + hashlib.sha256(source_bytes).hexdigest(), digest_algorithm="sha256",
    )
    method_meta = MethodMetadata(description="阶段8验收源码登记")
    method_ref = EngineeringRef(
        kind="method", object_id=f"{repo_id}-method", revision="1", authority="projects",
        digest=contract_digest(method_meta), digest_algorithm="sha256",
    )
    with UnitOfWork(engine) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, actor, resource, "project.manage")
        archive = authorize_current(uow, actor, resource, "fact.archive")
        fact_source = TaskFactSource(
            project_id=project_id, source_id=f"{repo_id}-provider", producer_domain="projects",
            authority="projects", principal=actor.principal, purpose="product", method_ref=method_ref,
        )
        register_fact_source(uow.connection, fact_source, authorization=manage.envelope)
        register_reference(
            uow.connection,
            RegisteredReference(
                project_id=project_id, registration_id=f"{repo_id}-reg-1", source_id=f"{repo_id}-provider",
                source_record_id=f"{repo_id}-1", reference=source_ref, metadata=source_meta,
                observed_at_utc=datetime.now(UTC),
            ),
            source_bytes=source_bytes, authorization=archive.envelope,
        )
    return source_ref


def create_draft_task_via_api(
    http: httpx.Client, bearer: SecretStr, api_engine, actor,
    project_id: str, project_revision: int, source_ref: EngineeringRef, *, title: str, key: str,
) -> dict:
    """登记最小任务输入并通过真实 Hub API 创建草稿任务。"""
    with UnitOfWork(api_engine) as uow:
        _, refs = register_project_inputs(
            uow, actor, project_id, key, source_ref, project_checks(None), f"目标-{title}", (), "disabled",
        )
    req = CreateTaskRequest(
        expected_project_revision=project_revision,
        declaration=TaskDeclaration(title=title, goal=f"目标-{title}", budget=TaskBudget(amount="1", currency="USD"), **refs),
    )
    resp = http.post(
        f"/api/projects/{project_id}/tasks",
        headers=auth_headers(bearer, idempotency_key=f"create-task-{key}"),
        json=req.model_dump(mode="json"),
    )
    assert resp.status_code == 201, (resp.status_code, resp.text)
    return resp.json()


def _sse_text_frame(model: str, chunk_id: str, content: str, *, include_role: bool = False) -> bytes:
    delta: dict[str, object] = {"content": content, **({"role": "assistant"} if include_role else {})}
    frame = {
        "id": chunk_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
    }
    return ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")


class _MidStreamPauseByteStream(httpx.AsyncByteStream):
    """在真实写出至少 2 条 text_delta chunk 入库后触发任务暂停，再等待流被中止。"""

    def __init__(self, model: str, *, count_text_chunks: Callable[[], int], on_trigger_pause: Callable[[], None]) -> None:
        self._model = model
        self._count_text_chunks = count_text_chunks
        self._on_trigger_pause = on_trigger_pause

    async def _wait_chunks(self, target: int) -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if await asyncio.to_thread(self._count_text_chunks) >= target:
                return
            await asyncio.sleep(0.08)
        raise AssertionError(f"等待流式文本分块达到 {target} 条超时")

    async def __aiter__(self):
        yield _sse_text_frame(self._model, "stream-pause-1", "阶段一：正在核对分支 delivery 页面代码。", include_role=True)
        await self._wait_chunks(1)
        yield _sse_text_frame(self._model, "stream-pause-2", "阶段二：已定位目标位置，准备修改页面。")
        await self._wait_chunks(2)
        await asyncio.to_thread(self._on_trigger_pause)
        for idx in range(3, 60):
            await asyncio.sleep(0.25)
            yield _sse_text_frame(self._model, f"stream-pause-{idx}", "等待暂停生效...")

    async def aclose(self) -> None:
        return None


class StreamingPauseRouter(FastDevRouter):
    """场景 A 专用离线模型：首轮输出 2 条流式文本后中途暂停，恢复后完成页面更新。"""

    def __init__(
        self, *, page_path: str, replacement_h1: str,
        count_text_chunks: Callable[[], int], on_trigger_pause: Callable[[], None],
    ) -> None:
        super().__init__()
        self._page_path = page_path
        self._replacement_h1 = replacement_h1
        self._count_text_chunks = count_text_chunks
        self._on_trigger_pause = on_trigger_pause
        self.paused_once = False

    async def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, returns = _extract_round_state(body["messages"])
        if (ctx.get("workspace") or {}).get("workspace_id") and not self.paused_once:
            self.paused_once = True
            stream = _MidStreamPauseByteStream(
                model, count_text_chunks=self._count_text_chunks, on_trigger_pause=self._on_trigger_pause,
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)
        if returns and returns[-1][0] == "workspace_read_file":
            page, ws_status = returns[-1][1], dict(returns)["workspace_status"]
            b = ws_status["binding"]
            old_h1 = next(line.strip() for line in page["content"].splitlines() if "<h1>" in line)
            return _sse_tool_call(model, self._next_id("edit"), "workspace_apply_patch", {
                "workspace_id": b["workspace_id"], "path": self._page_path,
                "expected_workspace_revision": b["workspace_revision"],
                "expected_write_generation": b["write_generation"],
                "expected_manifest_digest": ws_status["manifest_digest"],
                "expected_file_digest": page["digest"], "old_text": old_h1, "new_text": self._replacement_h1,
            })
        return super().respond(request)


def count_task_active_runs(engine, task_id: str) -> int:
    with engine.connect() as db:
        return int(db.scalar(select(func.count()).select_from(agent_runs).join(agent_sessions).where(
            agent_sessions.c.task_id == task_id, agent_runs.c.state.in_(("queued", "running")),
        )) or 0)


def count_task_text_chunks(engine, task_id: str) -> int:
    with engine.connect() as db:
        return int(db.scalar(
            select(func.count()).select_from(agent_run_stream_chunks)
            .join(agent_runs, agent_run_stream_chunks.c.run_id == agent_runs.c.run_id)
            .join(agent_sessions, agent_runs.c.session_id == agent_sessions.c.session_id)
            .where(agent_sessions.c.task_id == task_id, agent_run_stream_chunks.c.kind == "text_delta")
        ) or 0)


def start_mock_dev_worker(fixture, hub, router: StreamingPauseRouter, stack: ExitStack) -> None:
    """在当前测试栈内拉起绑定离线模型与本地 HTTP 站点的 DBOS 开发 Worker。"""
    from modules.integration import final_verification
    from tests.fixtures.agent_mock import QUEUES
    from tests.fixtures.workspace import engineering
    from tests.integration.collaboration.autopilot_development import _serve_site
    from tests.integration.previews.preview_modes_and_review import _fast_build

    runtime_mod = importlib.import_module("services.hub-worker.runtime")
    executor = stack.enter_context(engineering(hub))
    system = create_engine_from_settings(fixture.settings("worker"), purpose="dbos")
    stack.callback(system.dispose)
    executor.registry.storage.observe = lambda: None
    executor._development.registered_readers = lambda binding: ()
    executor.build = partial(_fast_build, executor)
    executor.resources._configuration = lambda: (SimpleNamespace(executor_instance_id="scen-a-check"), None)
    tasks_app = TaskApplication(hub.worker.normal, hub.worker.control, hub.client, build_control=executor)
    agents = agent_app_mod.AgentRuntimeApplication(
        hub.worker.normal, hub.client, control_engine=hub.worker.control, source_loader=executor.load_source_context,
        code_reader=executor.read_source_code, workspace_reader=executor.read_workspace_code,
        workspace_editor=executor.read_workspace_code, stage_workspace_content=executor.stage_mutation_content,
        development_application=executor.development,
    )
    stack.enter_context(patch.object(agent_app_mod, "run_turn", partial(agent_app_mod.run_turn, transport=httpx.MockTransport(router.respond))))
    stack.enter_context(patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()))
    stack.enter_context(patch.object(final_verification, "_instance", _serve_site))
    stack.enter_context(patch.multiple(runtime_mod, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
    stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
    runtime_mod._start_dbos(tasks_app, system, fixture.baseline.installation_id, executor, agents, experimental_parallel_models=False)
