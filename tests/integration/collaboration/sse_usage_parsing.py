"""回归测试：SSE 与 JSON 模型用量解析（防止兼容网关透传字段导致缓存输入重复计费）。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from modules.agent_runtime.sse_parser import SSEUsageAccumulator, extract_usage_from_json

METHOD = "sse-usage-parsing-r1"
REPO_ROOT = Path(__file__).resolve().parents[3]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def test_openai_responses_with_passthrough_cache_creation_field() -> None:
    """OpenAI Responses 透传 cache_creation_input_tokens: 0 时不得重复累加 cached_tokens。"""
    payload = {
        "type": "response.completed",
        "response": {
            "id": "resp_test_001",
            "object": "response",
            "model": "deepseek-flash",
            "usage": {
                "cache_creation_input_tokens": 0,
                "input_tokens": 2493,
                "input_tokens_details": {"cached_tokens": 2304},
                "output_tokens": 2,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 2495,
            },
        },
    }
    acc = SSEUsageAccumulator()
    acc.feed(f"event: response.completed\ndata: {json.dumps(payload)}\n\n".encode("utf-8"))
    acc.finish()
    extracted = acc.extract_payload(httpx.Headers({"x-request-id": "req-001"}))
    _require(extracted["usage"]["input_tokens"] == 2493, f"不应重复加缓存 token: {extracted['usage']}")
    _require(extracted["usage"]["cached_input_tokens"] == 2304, f"缓存命中数异常: {extracted['usage']}")
    _require(extracted["usage"]["cache_write_tokens"] == 0, f"缓存写入数异常: {extracted['usage']}")
    _require(extracted["usage"]["output_tokens"] == 2, f"输出数异常: {extracted['usage']}")

    # 非流式 JSON 接口应保持同一结果
    direct = extract_usage_from_json(httpx.Headers({}), payload["response"])
    _require(direct["usage"]["input_tokens"] == 2493, f"JSON 解析不应重复加缓存 token: {direct['usage']}")


def test_openai_chat_completions_with_passthrough_fields() -> None:
    """OpenAI Chat Completions 含 prompt_tokens_details 且透传 Anthropic 字段时不重复累加。"""
    body = {
        "id": "chatcmpl-001",
        "object": "chat.completion",
        "model": "deepseek-flash",
        "usage": {
            "prompt_tokens": 10000,
            "completion_tokens": 200,
            "total_tokens": 10200,
            "prompt_tokens_details": {"cached_tokens": 8000},
            "cache_creation_input_tokens": 0,
        },
    }
    direct = extract_usage_from_json(httpx.Headers({}), body)
    _require(direct["usage"]["input_tokens"] == 10000, f"Chat Completions 应保持 10000: {direct['usage']}")
    _require(direct["usage"]["cached_input_tokens"] == 8000, f"缓存读取应为 8000: {direct['usage']}")
    _require(direct["usage"]["output_tokens"] == 200, f"输出应为 200: {direct['usage']}")


def test_anthropic_messages_json_and_sse_still_accumulate() -> None:
    """原生 Anthropic Messages 格式仍将未命中 input 与 cache_read/cache_creation 正确相加。"""
    json_body = {
        "id": "msg_001",
        "type": "message",
        "model": "claude-example",
        "usage": {
            "input_tokens": 120,
            "cache_read_input_tokens": 1800,
            "cache_creation_input_tokens": 300,
            "output_tokens": 45,
        },
    }
    direct = extract_usage_from_json(httpx.Headers({}), json_body)
    _require(direct["usage"]["input_tokens"] == 2220, f"Anthropic JSON 应累加为 2220: {direct['usage']}")
    _require(direct["usage"]["cached_input_tokens"] == 1800, f"Anthropic cache_read 异常: {direct['usage']}")
    _require(direct["usage"]["cache_write_tokens"] == 300, f"Anthropic cache_write 异常: {direct['usage']}")

    acc = SSEUsageAccumulator()
    start_ev = {
        "type": "message_start",
        "message": {
            "id": "msg_002",
            "type": "message",
            "model": "claude-example",
            "usage": {
                "input_tokens": 100,
                "cache_read_input_tokens": 900,
                "cache_creation_input_tokens": 200,
            },
        },
    }
    delta_ev = {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn"},
        "usage": {"output_tokens": 60},
    }
    acc.feed(f"event: message_start\ndata: {json.dumps(start_ev)}\n\n".encode("utf-8"))
    acc.feed(f"event: message_delta\ndata: {json.dumps(delta_ev)}\n\n".encode("utf-8"))
    acc.feed(b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n")
    acc.finish()
    sse_usage = acc.extract_payload(httpx.Headers({}))["usage"]
    _require(sse_usage["input_tokens"] == 1200, f"Anthropic SSE 应累加为 1200: {sse_usage}")
    _require(sse_usage["output_tokens"] == 60, f"Anthropic SSE 输出应为 60: {sse_usage}")


def test_real_dataset_prompt_cache_raw_usage_matches_zero_error() -> None:
    """用实验 3 冻结的真实供应商 raw_usage_json 复测解析器，确认与原始输入 0 误差。"""
    dataset_path = REPO_ROOT / "docs/acceptance/datasets/llm-evaluation/prompt_cache_control.json"
    if not dataset_path.is_file():
        return
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    checked = 0
    for arm in data.get("arms", {}).values():
        for turn in arm.get("rounds", ()):
            raw_usage = turn.get("raw_usage_json")
            if not isinstance(raw_usage, dict):
                continue
            acc = SSEUsageAccumulator()
            ev = {
                "type": "response.completed",
                "response": {
                    "id": turn.get("provider_response_id") or "resp_replay",
                    "object": "response",
                    "model": "deepseek-flash",
                    "usage": raw_usage,
                },
            }
            acc.feed(f"event: response.completed\ndata: {json.dumps(ev)}\n\n".encode("utf-8"))
            acc.finish()
            parsed = acc.extract_payload(httpx.Headers({}))["usage"]
            _require(
                parsed["input_tokens"] == raw_usage["input_tokens"],
                f"第 {turn.get('round_index')} 轮解析输入 {parsed['input_tokens']} 与原始 {raw_usage['input_tokens']} 不一致",
            )
            checked += 1
    _require(checked == 20, f"预期校验 20 轮真实样本，实得 {checked}")


def main() -> int:
    test_openai_responses_with_passthrough_cache_creation_field()
    test_openai_chat_completions_with_passthrough_fields()
    test_anthropic_messages_json_and_sse_still_accumulate()
    test_real_dataset_prompt_cache_raw_usage_matches_zero_error()
    print(json.dumps({"method": METHOD, "status": "passed", "checks": 4}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
