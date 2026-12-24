"""Fast single-DB real-PostgreSQL + DBOS verification for Stage 1.2 autopilot development loop."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import time

import httpx

from scripts.p4_sessions_fixture import isolated_hub

QUEUES = ("orchestration", "control", "engineering", "models", "autopilot")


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


def _extract_context(messages: list[dict]) -> dict:
    for msg in messages:
        if msg.get("role") == "user" and isinstance(msg.get("content"), str):
            text = msg["content"]
            start = text.find("{")
            if start >= 0:
                try:
                    return json.loads(text[start:])
                except json.JSONDecodeError:
                    pass
    return {}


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


class ScenarioRouter:
    """Deterministic in-memory scripted responses keyed by task goal marker."""

    def __init__(self) -> None:
        self.seq = 0
        self.seen_turns: dict[str, int] = {}

    def _next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}-{self.seq}"

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        messages = body["messages"]
        ctx = _extract_context(messages)
        goal = str(ctx.get("task_goal") or ctx.get("work_item_goal") or "")
        returns = _tool_returns(messages)
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}
        is_coordinator = "workspace_submit_candidate" not in tool_names

        if is_coordinator:
            if "[AMBIGUOUS]" in goal:
                return _sse_tool_call(model, self._next_id("amb"), "final_result", {
                    "reason": "human_decision_required",
                    "summary": "搜索范围不明确：方案 A 仅按标题匹配；方案 B 同时按标题和正文全文匹配。",
                    "next_action": "请确认采用方案 A 还是方案 B，确认后即可自动分工开发。",
                })
            if "[MULTI_PARALLEL]" in goal:
                return _sse_tool_call(model, self._next_id("plan-par"), "final_result", {
                    "reason": "plan_ready",
                    "summary": "拆分为前后端两个无依赖工作项并行开发。",
                    "next_action": "并行启动前后端开发并提交候选。",
                    "plan": {
                        "contract": "GET /api/notes?q=keyword 返回筛选结果。",
                        "developers": [
                            {
                                "key": "backend",
                                "goal": "[MULTI_PARALLEL] 实现后端搜索参数",
                                "deliverable": "后端接口",
                                "writable_paths": ["backend/app/routes.py"],
                                "depends_on": [],
                            },
                            {
                                "key": "frontend",
                                "goal": "[MULTI_PARALLEL] 实现前端搜索输入",
                                "deliverable": "前端页面",
                                "writable_paths": ["frontend/src/App.tsx"],
                                "depends_on": [],
                            },
                        ],
                    },
                })
            return _sse_tool_call(model, self._next_id("plan-dep"), "final_result", {
                "reason": "plan_ready",
                "summary": "先由后端交付接口候选，再唤醒前端接入。",
                "next_action": "启动后端开发，候选就绪后自动唤醒前端。",
                "plan": {
                    "contract": "GET /api/notes?q=keyword 返回按标题匹配的便签。",
                    "developers": [
                        {
                            "key": "backend",
                            "goal": "[MULTI_DEP] 后端提供搜索接口",
                            "deliverable": "后端接口候选",
                            "writable_paths": ["backend/app/routes.py"],
                            "depends_on": [],
                        },
                        {
                            "key": "frontend",
                            "goal": "[MULTI_DEP] 前端接入后端搜索接口",
                            "deliverable": "前端页面候选",
                            "writable_paths": ["frontend/src/App.tsx"],
                            "depends_on": ["backend"],
                        },
                    ],
                },
            })

        # Developer role scripts
        work_item_id = (ctx.get("work_item") or {}).get("id", "unknown")
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")

        if "[CONTINUE_LIMIT]" in goal:
            return _sse_tool_call(model, self._next_id("cont-only"), "final_result", {
                "reason": "continue_required",
                "summary": "继续梳理实现细节，留待下一轮完成。",
                "next_action": "下一轮继续开发。",
            })

        if "[NO_PROGRESS]" in goal:
            return _sse_tool_call(model, self._next_id("noprog"), "workspace_status", {
                "workspace_id": workspace_id,
            })

        # First round of [SINGLE_AUTO] returns continue_required to exercise cross-round auto-continue.
        if "[SINGLE_AUTO]" in goal and not returns:
            prior_continues = sum(
                1 for msg in messages
                for tc in (msg.get("tool_calls") or ())
                if tc["function"]["name"] == "final_result" and "continue_required" in tc["function"]["arguments"]
            )
            if prior_continues == 0:
                return _sse_tool_call(model, self._next_id("s-cont"), "final_result", {
                    "reason": "continue_required",
                    "summary": "已完成初步分析，下一轮提交候选。",
                    "next_action": "自动续跑并提交候选。",
                })

        # Standard developer completion script: status -> submit_candidate -> await_operation -> candidate_ready
        last_status = next((c for name, c in reversed(returns) if name == "workspace_status"), None)
        last_submit = next((c for name, c in reversed(returns) if name == "workspace_submit_candidate"), None)
        last_await = next((c for name, c in reversed(returns) if name == "await_operation"), None)

        if last_await is not None and last_submit is not None:
            op_id = last_submit["operation_id"]
            return _sse_tool_call(model, self._next_id(f"done-{work_item_id[:6]}"), "final_result", {
                "reason": "candidate_ready",
                "summary": "已冻结并核对有效候选版本。",
                "next_action": "进入下一阶段。",
                "candidate_operation_id": op_id,
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })
        if last_status is not None:
            binding = last_status["binding"]
            return _sse_tool_call(model, self._next_id("submit-cand"), "workspace_submit_candidate", {
                "workspace_id": binding["workspace_id"],
                "expected_workspace_revision": binding["workspace_revision"],
                "expected_write_generation": binding["write_generation"],
                "expected_manifest_digest": last_status["manifest_digest"],
            })
        return _sse_tool_call(model, self._next_id("ws-status"), "workspace_status", {
            "workspace_id": workspace_id,
        })


def _wait_until(predicate, *, timeout: float = 20.0, label: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timeout_waiting_for_{label}")


def _run(fixture, owner_session_id: str) -> dict[str, object]:
    raise RuntimeError(
        "内置参考仓库导入与 /reference-tasks 入口已移除，该旧版阶段验证脚本不再适用。"
    )


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    with isolated_hub() as (fixture, owner_session_id):
        result = _run(fixture, owner_session_id)
    print(json.dumps({
        "method": "p6-autopilot-dev-r1",
        "status": "passed",
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
