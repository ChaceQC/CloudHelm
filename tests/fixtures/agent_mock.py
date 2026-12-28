"""离线模型响应模拟、轮次状态解析与自动推进等待夹具。"""

from __future__ import annotations

import json
import re
import time

import httpx
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.tasks.tables import tasks as tasks_table

register_all_hooks()
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_tables import merge_queue
from modules.repositories.tables import repositories
from modules.workflow.tables import autopilot_jobs
from modules.common.git_objects import GitObjectStore
from packages.contracts.workspaces.git import RegisteredGitSource

QUEUES = ("orchestration", "control", "engineering", "validation", "models", "autopilot")


def _sse_text_response(
    model: str,
    text: str,
    *,
    thinking: str | None = None,
    prompt_tokens: int = 120,
    completion_tokens: int = 30,
) -> httpx.Response:
    chunk = {
        "id": f"mock-text-{int(time.time() * 1000)}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
    }
    frames: list[dict] = []
    role_sent = False
    if thinking:
        frames.append({
            **chunk,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "reasoning_content": thinking},
                "finish_reason": None,
            }],
        })
        role_sent = True
    text_delta: dict[str, object] = {"content": text}
    if not role_sent:
        text_delta["role"] = "assistant"
    frames.append({
        **chunk,
        "choices": [{"index": 0, "delta": text_delta, "finish_reason": None}],
    })
    frames.append({
        **chunk,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    })
    frames.append({
        **chunk,
        "choices": [],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    })
    data = "".join("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n" for frame in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=data)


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


_JSON_CONTINUATION_KEYS = (
    "work_item",
    "work_item_goal",
    "assignment",
    "writable_globs",
    "dependency_candidates",
    "collaboration",
    "interface_change_notices",
    "human_guidance",
    "human_changes",
    "rework",
    "context",
    "requirement",
)
_TASK_ID_RE = re.compile(r"(?m)^(?:-\s*)?任务\s*ID\s*[:：]\s*(\S+)")
_WORK_ITEM_ID_RE = re.compile(r"(?m)^(?:-\s*)?工作项\s*ID\s*[:：]\s*(\S+)")
_WORKSPACE_ID_RE = re.compile(r"(?m)^(?:-\s*)?工作区\s*ID\s*[:：]\s*(\S+)")
_WRITABLE_GLOBS_RE = re.compile(r"(?m)^(?:-\s*)?可写范围\s*[:：]\s*(.+)$")
_HUMAN_SECTION_RE = re.compile(r"(?ms)^##\s*用户说明\s*\n(.+?)(?:\n##\s|\Z)")


def _user_message_text(msg: dict) -> str | None:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [item.get("text", "") for item in content if isinstance(item, dict) and item.get("text")]
        return "\n".join(parts) if parts else None
    return None


def _parse_text_initial_prompt(text: str) -> tuple[dict, str | None] | None:
    task_match = _TASK_ID_RE.search(text)
    if task_match is None:
        return None
    parsed: dict = {"task_id": task_match.group(1).strip()}
    if wi_match := _WORK_ITEM_ID_RE.search(text):
        parsed["work_item"] = {"id": wi_match.group(1).strip()}
    if ws_match := _WORKSPACE_ID_RE.search(text):
        parsed["workspace"] = {"workspace_id": ws_match.group(1).strip()}
    if glob_match := _WRITABLE_GLOBS_RE.search(text):
        raw_globs = glob_match.group(1).strip()
        if raw_globs == "无" or raw_globs.startswith("只读"):
            parsed["writable_globs"] = []
        else:
            parsed["writable_globs"] = [
                item.strip().strip("`")
                for item in re.split(r"[,，、]+", raw_globs)
                if item.strip().strip("`")
            ]
    human_match = _HUMAN_SECTION_RE.search(text)
    initial_guidance = human_match.group(1).strip() if human_match else None
    return parsed, initial_guidance


def _extract_round_state(messages: list[dict]) -> tuple[dict, list[tuple[str, dict]]]:
    round_start = -1
    round_ctx: dict = {}
    guidance_texts: list[str] = []

    for idx, msg in enumerate(messages):
        if msg.get("role") != "user":
            continue
        text = _user_message_text(msg)
        if not text or not text.strip():
            continue
        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                if "task_id" in parsed:
                    round_start = idx
                    round_ctx = dict(parsed)
                    guidance_texts.clear()
                    if isinstance(parsed.get("human_guidance"), dict) and parsed["human_guidance"].get("message"):
                        guidance_texts.append(str(parsed["human_guidance"]["message"]))
                    continue
                if parsed.get("marker") == "cloudhelm_history_compaction_v1":
                    continue
                if round_start >= 0 and any(key in parsed for key in _JSON_CONTINUATION_KEYS):
                    for key in _JSON_CONTINUATION_KEYS:
                        if key in parsed:
                            round_ctx[key] = parsed[key]
                    if isinstance(parsed.get("human_guidance"), dict) and parsed["human_guidance"].get("message"):
                        guidance_texts.append(str(parsed["human_guidance"]["message"]))
                    continue

        if initial := _parse_text_initial_prompt(text):
            parsed_ctx, initial_guidance = initial
            round_start = idx
            round_ctx = parsed_ctx
            guidance_texts.clear()
            if initial_guidance:
                guidance_texts.append(initial_guidance)
                round_ctx["human_guidance"] = {"message": "\n\n".join(guidance_texts)}
            continue

        # 续跑自然文本用户消息（非首轮、非工具返回）：汇集到 human_guidance。
        cleaned = text.strip()
        if cleaned:
            guidance_texts.append(cleaned)
            round_ctx["human_guidance"] = {"message": "\n\n".join(guidance_texts)}
            # 上一条若是模型文本回复，说明进入新一轮对话（如返工或空闲续聊），推进本轮工具返回起点。
            if idx > 0 and messages[idx - 1].get("role") == "assistant":
                round_start = idx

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

        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if not workspace_id:
            return _sse_text_response(model, "等待工作区就绪。")

        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_text_response(model, "已修改代码并提交候选版本。")
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        writable = ctx.get("writable_globs") or []
        task_id = str(ctx.get("task_id") or "")
        target_path = writable[0] if len(writable) == 1 and writable[0] not in {".", ""} else self._solo_file_for(task_id)
        last_patch = next((c for n, c in reversed(returns) if n == "workspace_apply_patch"), None)
        if last_patch is not None:
            assert last_patch.get("status") == "applied", last_patch
            return _sse_tool_call(model, self._next_id("submit"), "workspace_submit_candidate", {
                "workspace_id": workspace_id,
            })

        last_read = next((c for n, c in reversed(returns) if n == "workspace_read_file"), None)
        if last_read is None:
            return _sse_tool_call(model, self._next_id("read-file"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": target_path,
            })
        first_line = last_read["content"].splitlines()[0]
        prefix = "// " if target_path.endswith((".ts", ".tsx")) else "# "
        return _sse_tool_call(model, self._next_id("patch"), "workspace_apply_patch", {
            "workspace_id": workspace_id,
            "path": target_path,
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
