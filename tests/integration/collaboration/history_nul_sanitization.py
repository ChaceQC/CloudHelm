"""验证 Agent 历史归档、工具输出与沙箱截断对 NUL 空字节（\\x00）的清理及安全错误日志。"""

from __future__ import annotations

from contextlib import redirect_stderr
from datetime import UTC, datetime
import hashlib
import importlib
import io
import json

from pydantic_ai import DeferredToolRequests
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from sqlalchemy import select

from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.application import AgentRuntimeApplication, _pack_final_history
from modules.agent_runtime.run_results import _strip_json_nul
from modules.agent_runtime.sdk import TurnOutput
from modules.agent_runtime.tables import agent_histories, agent_runs, agent_sessions
from modules.agent_runtime.tool_summaries import sanitize_tool_arguments, sanitize_tool_output
from modules.agent_runtime.turn_finish import finish_agent_run
from modules.collaboration.application import TaskApplication
from modules.orchestration.deployment_adoption import create_project_task
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.common.references import EngineeringRef
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.task_project import PROJECT, task_project

WORKSPACE_SANDBOX = importlib.import_module("services.dev-runner.workspace_sandbox")
GZIP_LIKE_BODY = "\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff探测正文\x00结尾"


def _sample_messages_with_nul() -> list[ModelRequest | ModelResponse]:
    now = datetime.now(UTC)
    return [
        ModelRequest(parts=[UserPromptPart(content="请探测本地 HTTP 接口\x00并反馈结果", timestamp=now)]),
        ModelResponse(parts=[
            ToolCallPart(
                tool_name="workspace.http_probe",
                args={"service": "web", "path": "/index.html"},
                tool_call_id="call-http-probe-gzip",
            ),
        ]),
        ModelRequest(parts=[
            ToolReturnPart(
                tool_name="workspace.http_probe",
                tool_call_id="call-http-probe-gzip",
                content={
                    "status": "passed",
                    "http_status": 200,
                    "response_body": GZIP_LIKE_BODY,
                    "nested\x00key": ["元素\x00一", 42, 3.5, True, False, None],
                },
                timestamp=now,
            ),
        ]),
        ModelResponse(parts=[TextPart(content="探测完成，接口返回 200。")]),
    ]


def _unit_check_strip_and_pack_history() -> None:
    cleaned = _strip_json_nul({
        "ok\x00key": "中文\x00😊",
        "items": ["a\x00b", 123, 1.25, True, False, None, {"inner\x00": "\x00"}],
    })
    assert cleaned == {
        "okkey": "中文😊",
        "items": ["ab", 123, 1.25, True, False, None, {"inner": ""}],
    }, cleaned

    messages = _sample_messages_with_nul()
    output = TurnOutput(messages=tuple(messages), deferred=None, assistant_text="探测完成，接口返回 200。")
    packed = _pack_final_history([], output, "epoch-nul-1")
    assert packed is not None
    raw, epoch = packed
    assert epoch == "epoch-nul-1"
    assert b"\x00" not in raw and b"\\u0000" not in raw, raw
    restored = ModelMessagesTypeAdapter.validate_json(raw)
    assert len(restored) == len(messages)
    tool_ret = restored[2].parts[0]
    assert isinstance(tool_ret, ToolReturnPart)
    assert isinstance(tool_ret.content, dict)
    assert "\x00" not in tool_ret.content["response_body"]
    assert tool_ret.content["response_body"] == GZIP_LIKE_BODY.replace("\x00", "")
    assert tool_ret.content["nestedkey"] == ["元素一", 42, 3.5, True, False, None]
    assert tool_ret.content["http_status"] == 200

    # deferred 分支同样必须清洗 NUL 空字节
    deferred_req = DeferredToolRequests(calls=[
        ToolCallPart(tool_name="await_operation", args={"operation_id": "op-1"}, tool_call_id="call-wait-1"),
    ])
    deferred_out = TurnOutput(messages=tuple(messages), deferred=deferred_req)
    packed_deferred = _pack_final_history([], deferred_out, "epoch-nul-2")
    assert packed_deferred is not None
    raw_deferred, epoch_deferred = packed_deferred
    assert epoch_deferred == "epoch-nul-2"
    assert b"\x00" not in raw_deferred and b"\\u0000" not in raw_deferred
    assert len(ModelMessagesTypeAdapter.validate_json(raw_deferred)) == len(messages)


def _unit_check_sandbox_and_tool_summaries() -> None:
    cleaned, truncated = WORKSPACE_SANDBOX._truncate_text(GZIP_LIKE_BODY)
    assert not truncated
    assert "\x00" not in cleaned
    assert cleaned == GZIP_LIKE_BODY.replace("\x00", "")

    long_raw = ("头\x00段" * 5000) + "尾\x00段"
    long_cleaned, long_truncated = WORKSPACE_SANDBOX._truncate_text(long_raw)
    assert long_truncated
    assert "\x00" not in long_cleaned

    args_cleaned, _ = sanitize_tool_arguments({"k\x00ey": "val\x00ue", "nested": {"in\x00": ["x\x00y"]}})
    out_cleaned, _ = sanitize_tool_output({"response_body": GZIP_LIKE_BODY, "h\x00k": "v\x00"})
    for payload in (args_cleaned, out_cleaned):
        dumped = json.dumps(payload, ensure_ascii=False)
        assert "\x00" not in dumped and "\\u0000" not in dumped, dumped


def _unit_check_advance_session_safe_logging() -> None:
    app = AgentRuntimeApplication(engine=None, client=None)

    async def _boom(_run_id: str):
        raise ValueError("secret_token=sk-live-secret-999999 raw_body=\\u0000")

    finish_calls: list[tuple[str, object, str | None]] = []

    def _fake_finish(run_id, history, failure, *_args, **_kwargs):
        finish_calls.append((run_id, history, failure))
        return {"state": "failed", "code": failure}

    app._advance = _boom  # type: ignore[method-assign]
    app._finish = _fake_finish  # type: ignore[method-assign]

    stderr_buf = io.StringIO()
    with redirect_stderr(stderr_buf):
        result = app.advance_session("run-nul-err-1")
    assert result == {"state": "failed", "code": "agent_turn_failed"}
    assert finish_calls == [("run-nul-err-1", None, "agent_turn_failed")]

    lines = [line for line in stderr_buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1, lines
    record = json.loads(lines[0])
    assert record["event"] == "agent_advance_failed", record
    assert record["run_id"] == "run-nul-err-1", record
    assert record["error_type"] == "ValueError", record
    assert record["code"] == "agent_turn_failed", record
    assert "sk-live-secret-999999" not in lines[0]
    assert "secret_token" not in lines[0]
    assert "raw_body" not in lines[0]

    # _finish 本身异常时也输出安全日志并抛出 agent_state_commit_unconfirmed
    def _finish_boom(*_args, **_kwargs):
        raise RuntimeError("db_password=super-secret-db-pass")

    app._finish = _finish_boom  # type: ignore[method-assign]
    stderr_buf2 = io.StringIO()
    try:
        with redirect_stderr(stderr_buf2):
            app.advance_session("run-nul-err-2")
    except RuntimeError as exc:
        assert str(exc) == "agent_state_commit_unconfirmed"
    else:
        raise AssertionError("期望在 _finish 异常时抛出 RuntimeError('agent_state_commit_unconfirmed')")

    lines2 = [line for line in stderr_buf2.getvalue().splitlines() if line.strip()]
    assert len(lines2) == 2, lines2
    second = json.loads(lines2[1])
    assert second["event"] == "agent_advance_failed", second
    assert second["run_id"] == "run-nul-err-2", second
    assert second["error_type"] == "RuntimeError", second
    assert second["code"] == "agent_state_commit_unconfirmed", second
    assert "super-secret-db-pass" not in stderr_buf2.getvalue()


def run_unit_checks() -> list[str]:
    passed: list[str] = []
    _unit_check_strip_and_pack_history()
    passed.append("strip_json_nul_and_pack_final_history")
    _unit_check_sandbox_and_tool_summaries()
    passed.append("sandbox_truncate_and_tool_summaries_nul_safety")
    _unit_check_advance_session_safe_logging()
    passed.append("advance_session_safe_error_logging")
    return passed


def run_db_integration_checks() -> list[str]:
    passed: list[str] = []
    with isolated_hub() as source_db, services(*source_db) as hub:
        with task_project(hub) as body:
            created = create_project_task(hub.agents, hub.actor, PROJECT, body, "create-nul-check")
            tasks_worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
            assert tasks_worker.run_initial(created.task.command_id).outcome == "ready"
            task = hub.tasks.query(hub.actor, created.task.task_id)
            (item,) = task.work_items
            code, run = hub.agents.start(
                hub.actor,
                task.task_id,
                StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id),
                idempotency_key="start-nul-check",
            )
            assert code == 202, run.code
            RuntimeAdmission(hub.worker.normal, run.run_id).begin()

            # 直接构造带 \u0000 的原始历史字节传入 finish_agent_run，验证 archive_history 兜底清洗后落 PG JSONB 成功
            dirty_messages = _sample_messages_with_nul()
            dirty_raw = ModelMessagesTypeAdapter.dump_json(dirty_messages)
            assert b"\\u0000" in dirty_raw, "测试前提失败：原始历史字节必须包含 \\u0000"

            result = finish_agent_run(
                hub.worker.normal,
                hub.client,
                run.run_id,
                dirty_raw,
                None,
                handoff={
                    "reason": "agent_waiting_input",
                    "summary": "已完成 HTTP 探测。",
                    "next_action": "请告知下一步操作。",
                    "candidate_operation_id": None,
                },
            )
            assert result["state"] == "succeeded", result
            history_digest = result["turn"]["history_delta"]["digest"]

            with hub.api.control.connect() as db:
                stored_history = db.scalar(select(agent_histories.c.value_json).where(
                    agent_histories.c.history_key == history_digest,
                    agent_histories.c.session_id == run.session_id,
                ))
                session_history_key = db.scalar(select(agent_sessions.c.history_key).where(
                    agent_sessions.c.session_id == run.session_id,
                ))
                start_json = db.scalar(select(agent_runs.c.start_json).where(
                    agent_runs.c.run_id == run.run_id,
                ))

            assert stored_history is not None
            assert session_history_key == history_digest

            canonical = json.dumps(
                stored_history, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
            assert b"\x00" not in canonical and b"\\u0000" not in canonical
            assert "sha256:" + hashlib.sha256(canonical).hexdigest() == history_digest

            # 直接调用 _load_committed_history_in_uow 核对完整读回路径
            req = RuntimeStartRequest.model_validate(start_json)
            updated_req = req.model_copy(update={
                "runtime_input": req.runtime_input.model_copy(update={
                    "committed_history": EngineeringRef(
                        kind="history",
                        object_id=run.session_id,
                        revision="1",
                        digest=history_digest,
                        digest_algorithm="sha256",
                    ),
                }),
            })
            app = AgentRuntimeApplication(hub.worker.normal, hub.client)
            with hub.worker.normal.connect() as db:
                loaded_messages = app._load_committed_history_in_uow(db, updated_req)
            assert len(loaded_messages) == len(dirty_messages)
            loaded_return = loaded_messages[2].parts[0]
            assert isinstance(loaded_return, ToolReturnPart)
            assert isinstance(loaded_return.content, dict)
            assert loaded_return.content["response_body"] == GZIP_LIKE_BODY.replace("\x00", "")
            assert loaded_return.content["nestedkey"] == ["元素一", 42, 3.5, True, False, None]
            passed.append("finish_agent_run_pg_jsonb_nul_sanitization_and_digest_match")

    return passed


def main() -> int:
    unit_passed = run_unit_checks()
    db_passed = run_db_integration_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": unit_passed,
        "db_integration_checks": db_passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
