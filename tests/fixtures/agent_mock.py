"""离线模型响应模拟、轮次状态解析与自动推进等待夹具。"""

from __future__ import annotations

import json
import time

import httpx
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.tables import tasks as tasks_table
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_tables import merge_queue
from modules.repositories.tables import repositories
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.git_objects import GitObjectStore
from packages.contracts.workspaces.git import RegisteredGitSource

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")


def _sse_tool_call(model: str, call_id: str, name: str, arguments: dict) -> httpx.Response:
    call = {
        "index": 0,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    chunk = {"id": f"mock-{call_id}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
    frames = [
        {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]}, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {**chunk, "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}},
    ]
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


def _tool_returns(messages: list[dict]) -> list[tuple[str, dict]]:
    by_id: dict[str, str] = {}
    out: list[tuple[str, dict]] = []
    for msg in messages:
        for tc in msg.get("tool_calls") or ():
            by_id[tc["id"]] = tc["function"]["name"]
        if msg.get("role") == "tool":
            name = by_id.get(msg.get("tool_call_id", ""), "")
            try:
                content = json.loads(msg["content"])
            except Exception:
                content = {}
            out.append((name, content))
    return out


def _extract_round_state(messages: list[dict]) -> tuple[dict, list[tuple[str, dict]]]:
    round_start = -1
    round_ctx: dict = {}
    for idx, msg in enumerate(messages):
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            text = msg["content"]
            start = text.find("{")
            if start >= 0:
                try:
                    parsed = json.loads(text[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and "task_id" in parsed:
                    round_start = idx
                    round_ctx = parsed
    tail = messages[round_start + 1:] if round_start >= 0 else messages
    by_id: dict[str, str] = {}
    out: list[tuple[str, dict]] = []
    for msg in tail:
        for tc in msg.get("tool_calls") or ():
            by_id[tc["id"]] = tc["function"]["name"]
        if msg.get("role") == "tool":
            name = by_id.get(msg.get("tool_call_id", ""), "")
            try:
                content = json.loads(msg["content"])
            except Exception:
                content = {}
            out.append((name, content))
    return round_ctx, out


class FastDevRouter:
    """Deterministic mock model that makes a small real code edit and submits a valid candidate."""

    _SOLO_FILES = (
        "backend/app/schemas.py",
        "backend/app/readiness.py",
        "backend/app/models.py",
        "backend/app/main.py",
        "backend/app/database.py",
    )

    def __init__(self) -> None:
        self.seq = 0
        self._file_by_task: dict[str, str] = {}

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def _solo_file_for(self, task_id: str) -> str:
        if task_id not in self._file_by_task:
            idx = len(self._file_by_task) % len(self._SOLO_FILES)
            self._file_by_task[task_id] = self._SOLO_FILES[idx]
        return self._file_by_task[task_id]

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        ctx, returns = _extract_round_state(body["messages"])
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            return _sse_tool_call(model, self._next_id("plan"), "final_result", {
                "reason": "plan_ready",
                "summary": "拆分为后端、前端两个并行开发工作项。",
                "next_action": "自动保存分工并同时启动前后端开发。",
                "plan": {
                    "contract": "前后端分离并行开发并自动合入完成。",
                    "developers": [
                        {
                            "key": "backend", "goal": f"后端改动：{goal}", "deliverable": "后端接口",
                            "writable_globs": ["backend/app/routes.py"], "depends_on": [],
                        },
                        {
                            "key": "frontend", "goal": f"前端改动：{goal}", "deliverable": "前端页面",
                            "writable_globs": ["frontend/src/App.tsx"], "depends_on": [],
                        },
                    ],
                },
            })

        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if not workspace_id:
            return _sse_tool_call(model, self._next_id("done-no-ws"), "final_result", {
                "reason": "continue_required", "summary": "等待工作区就绪", "next_action": "继续",
            })

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("cand-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已修改代码并提交候选版本。",
                "next_action": "自动入合并队列并验收合入。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        writable = ctx.get("writable_globs") or []
        task_id = str(ctx.get("task_id") or "")
        target_path = writable[0] if len(writable) == 1 and writable[0] not in {".", ""} else self._solo_file_for(task_id)
        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            op_id = last_patch.get("operation_id")
            if op_id and not any(n == "await_operation" and c.get("operation_id") == op_id for n, c in returns):
                return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {"operation_id": op_id})
            patch_idx = max(i for i, (n, _) in enumerate(returns) if n == "workspace_apply_patch")
            post_statuses = [c for i, (n, c) in enumerate(returns) if n == "workspace_status" and i > patch_idx]
            if post_statuses:
                st = post_statuses[-1]
                b = st["binding"]
                return _sse_tool_call(model, self._next_id("submit"), "workspace_submit_candidate", {
                    "workspace_id": b["workspace_id"],
                    "expected_workspace_revision": b["workspace_revision"],
                    "expected_write_generation": b["write_generation"],
                    "expected_manifest_digest": st["manifest_digest"],
                })
            return _sse_tool_call(model, self._next_id("status-post"), "workspace_status", {"workspace_id": workspace_id})

        last_status = next((c for n, c in reversed(returns) if n == "workspace_status"), None)
        if last_status is None:
            return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {"workspace_id": workspace_id})
        last_read = next((c for n, c in reversed(returns) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("read-file"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": target_path,
            })
        first_line = last_read["content"].splitlines()[0]
        prefix = "// " if target_path.endswith((".ts", ".tsx")) else "# "
        b = last_status["binding"]
        return _sse_tool_call(model, self._next_id("patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": target_path,
            "expected_workspace_revision": b["workspace_revision"],
            "expected_write_generation": b["write_generation"],
            "expected_manifest_digest": last_status["manifest_digest"],
            "expected_file_digest": last_read["digest"],
            "old_text": first_line,
            "new_text": f"{first_line}\n{prefix}mock-edit-{self.seq}",
        })


def _wait_until(predicate, *, timeout: float = 60.0, label: str = "condition", on_timeout=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.04)
    detail = on_timeout() if on_timeout is not None else ""
    raise AssertionError(f"timeout_waiting_for_{label}: {detail}")


def _target_branch_tip(git_root, engine, project_id: str) -> str:
    with UnitOfWork(engine) as uow:
        row = uow.connection.execute(select(repositories).where(
            repositories.c.project_id == project_id,
        ).order_by(repositories.c.registered_at.desc(), repositories.c.repository_id.desc()).limit(1)).mappings().one()
        source = RegisteredGitSource.model_validate(row["source_json"])
    git = GitObjectStore(git_root)
    try:
        git.register_source(source)
        return MergeGitStore(git).current_tip(source)
    finally:
        git.close()


def _task_debug(engine, task_id: str, system_engine=None) -> str:
    with UnitOfWork(engine) as uow:
        task = uow.connection.execute(select(
            tasks_table.c.state, tasks_table.c.version, tasks_table.c.completion_report_id,
        ).where(tasks_table.c.task_id == task_id)).mappings().one_or_none()
        jobs = uow.connection.execute(select(
            autopilot_jobs.c.action, autopilot_jobs.c.state, autopilot_jobs.c.reason_code,
        ).where(autopilot_jobs.c.subject_id == task_id).order_by(autopilot_jobs.c.created_at)).mappings().all()
        merges = uow.connection.execute(select(
            merge_queue.c.entry_id, merge_queue.c.state,
        ).where(merge_queue.c.task_id == task_id)).mappings().all()
    dbos_err = []
    if system_engine is not None:
        with UnitOfWork(system_engine) as suow:
            dbos_err = [
                dict(r) for r in suow.connection.exec_driver_sql(
                    "SELECT name, status, queue_name, left(coalesce(error,''), 240) AS err "
                    "FROM dbos.workflow_status WHERE status IN ('ERROR', 'PENDING', 'ENQUEUED') "
                    "ORDER BY created_at DESC LIMIT 8"
                ).mappings().all()
            ]
    return json.dumps({"task": dict(task) if task else None,
                       "jobs": [dict(j) for j in jobs], "merges": [dict(m) for m in merges],
                       "dbos": dbos_err}, ensure_ascii=False)
