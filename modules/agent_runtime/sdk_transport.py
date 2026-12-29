"""模型请求的 HTTP 传输准入、SSE 流式分片观测与用量落库。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import hashlib
import json
import math
import time
from typing import Any

import httpx
import rfc8785

from modules.common.errors import TaskBoundaryError
from packages.contracts.agent.model_configs import ApiProtocol
from .sdk_protocol import IncompleteSSEStreamError, RuntimeFailure, RuntimeStop
from .sse_parser import (
    SSEFrameNormalizer,
    SSEUsageAccumulator,
    extract_usage_from_json,
    is_sse_content_type,
)

RequestAdmission = Callable[[str, int], Awaitable[str]]
ResponseRecorder = Callable[[str, dict[str, Any]], Awaitable[None]]
MetricsCallback = Callable[[dict[str, Any]], Awaitable[None]]

MAX_REQUEST_BYTES = 4 * 1024 * 1024
_LIVE_METRICS_INTERVAL_SECONDS = 0.5
_RETRY_AFTER_CAP_SECONDS = 30.0
_PRE_DELIVERY_EXCEPTIONS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
)


def _pre_delivery_no_charge_reason(error: BaseException) -> str:
    if isinstance(error, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(error, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(error, httpx.ProxyError):
        return "proxy_error"
    if isinstance(error, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return "request_not_sent"
    return "connect_failed"


def _has_usage_values(usage: Any) -> bool:
    return isinstance(usage, dict) and any(value is not None for value in usage.values())


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    try:
        seconds = float(trimmed)
    except ValueError:
        seconds = None
    else:
        if math.isfinite(seconds):
            return min(_RETRY_AFTER_CAP_SECONDS, max(0.0, seconds))
        return None
    try:
        target = parsedate_to_datetime(trimmed)
    except (TypeError, ValueError, IndexError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - datetime.now(UTC)).total_seconds()
    if not math.isfinite(delta):
        return None
    return min(_RETRY_AFTER_CAP_SECONDS, max(0.0, delta))


async def _record_response_shielded(
    record_response: ResponseRecorder,
    record_id: str,
    payload: dict[str, Any],
    *,
    timeout: float = 5.0,
) -> None:
    """屏蔽取消并在有限超时内尽量落盘响应记录，不掩盖调用方原始异常。"""
    task = asyncio.create_task(record_response(record_id, payload))
    cancelled = False
    try:
        while not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                break
            except asyncio.CancelledError:
                cancelled = True
            except TimeoutError:
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
                break
            except Exception:
                break
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
    if cancelled:
        raise asyncio.CancelledError


def _has_chat_finish_reason(normalized_sse: bytes) -> bool:
    if b"finish_reason" not in normalized_sse:
        return False
    for raw_line in normalized_sse.decode("utf-8", errors="ignore").splitlines():
        if not raw_line.startswith("data:") or "finish_reason" not in raw_line:
            continue
        payload = raw_line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(choices := parsed.get("choices"), list):
            if any(isinstance(c, dict) and bool(c.get("finish_reason")) for c in choices):
                return True
    return False


def _is_allowed_function_tool(tool: Any) -> bool:
    if not isinstance(tool, dict):
        return False
    tool_type = tool.get("type")
    if tool_type == "function":
        return True
    return tool_type in (None, "custom") and isinstance(tool.get("name"), str) and isinstance(tool.get("input_schema"), dict)


class ObservedSSEStream(httpx.AsyncByteStream):
    """在 HTTP 解压后解析 SSE 事件与用量，流结束或关闭时记录本次调用。"""

    def __init__(
        self,
        response: httpx.Response,
        *,
        record_id: str,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
        api_protocol: ApiProtocol,
        started: float | None = None,
        context_window_tokens: int | None = None,
        on_metrics: MetricsCallback | None = None,
    ) -> None:
        self._response = response
        self._headers = response.headers
        self._record_id = record_id
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._api_protocol = api_protocol
        self._started = started
        self._context_window_tokens = (
            context_window_tokens
            if type(context_window_tokens) is int and context_window_tokens >= 1
            else None
        )
        self._on_metrics = on_metrics
        self._accumulator = SSEUsageAccumulator()
        self._normalizer = SSEFrameNormalizer()
        self._saw_chat_finish_reason = False
        self._finalized = False
        self._first_token_at: float | None = None
        self._last_metrics_emit: float = 0.0
        self.last_metrics: dict[str, Any] | None = None

    def diagnostic_summary(self) -> dict[str, Any]:
        return {
            "sse_saw_event": self._accumulator.saw_event,
            "sse_saw_terminal": self._accumulator.saw_terminal,
            "sse_saw_error": self._accumulator.saw_error,
            "sse_error_code": self._accumulator.error_code,
        }

    def _observe_chat_chunk(self, normalized: bytes) -> None:
        if (
            self._api_protocol == "openai_chat_completions"
            and not self._saw_chat_finish_reason
            and _has_chat_finish_reason(normalized)
        ):
            self._saw_chat_finish_reason = True

    async def _emit_metrics_safe(self, metrics: dict[str, Any]) -> None:
        if self._on_metrics is None:
            return
        try:
            await self._on_metrics(metrics)
        except Exception:
            pass

    def _build_live_metrics(self, now: float) -> dict[str, Any]:
        ttft_ms = (
            min(86_400_000, max(0, int((self._first_token_at - self._started) * 1000)))
            if self._first_token_at is not None and self._started is not None
            else None
        )
        generation_ms = (
            min(86_400_000, max(0, int((now - self._first_token_at) * 1000)))
            if self._first_token_at is not None
            else None
        )
        estimated_tokens = max(1, self._accumulator.estimated_output_chars // 4)
        output_tps = (
            round(estimated_tokens / (generation_ms / 1000.0), 2)
            if generation_ms is not None and generation_ms > 0
            else None
        )
        return {
            "live": True,
            "ttft_ms": ttft_ms,
            "generation_ms": generation_ms,
            "context_window_tokens": self._context_window_tokens,
            "output_tps": output_tps,
        }

    def _build_final_metrics(
        self,
        *,
        usage: dict[str, int | None],
        latency_ms: int | None,
        finished: float,
    ) -> dict[str, Any]:
        ttft_ms = (
            min(86_400_000, max(0, int((self._first_token_at - self._started) * 1000)))
            if self._first_token_at is not None and self._started is not None
            else None
        )
        generation_ms = (
            min(86_400_000, max(0, int((finished - self._first_token_at) * 1000)))
            if self._first_token_at is not None
            else None
        )
        input_tokens = usage.get("input_tokens")
        cached_input_tokens = usage.get("cached_input_tokens")
        cache_write_tokens = usage.get("cache_write_tokens")
        output_tokens = usage.get("output_tokens")
        context_tokens = input_tokens + (output_tokens or 0) if input_tokens is not None else None
        context_window_tokens = self._context_window_tokens
        context_usage_ratio = (
            round(context_tokens / context_window_tokens, 6)
            if context_tokens is not None and context_window_tokens is not None and context_window_tokens > 0
            else None
        )
        output_tps: float | None = None
        if output_tokens is not None:
            denom_ms = (
                generation_ms
                if generation_ms is not None and generation_ms > 0
                else (latency_ms if latency_ms is not None and latency_ms > 0 else None)
            )
            if denom_ms is not None:
                output_tps = round(output_tokens / (denom_ms / 1000.0), 2)
        return {
            "live": False,
            "ttft_ms": ttft_ms,
            "generation_ms": generation_ms,
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "cache_write_tokens": cache_write_tokens,
            "output_tokens": output_tokens,
            "context_tokens": context_tokens,
            "context_window_tokens": context_window_tokens,
            "context_usage_ratio": context_usage_ratio,
            "output_tps": output_tps,
        }

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._response.aiter_bytes():
            if self._stop_reason is not None and (reason := self._stop_reason()):
                raise RuntimeStop(reason)
            self._accumulator.feed(chunk)
            if self._accumulator.saw_first_content and self._first_token_at is None:
                self._first_token_at = time.perf_counter()
            if self._accumulator.saw_terminal and not self._finalized:
                await self._finalize(strict=True)
            elif (
                not self._finalized
                and self._first_token_at is not None
                and self._on_metrics is not None
            ):
                now = time.perf_counter()
                if self._last_metrics_emit == 0.0 or (now - self._last_metrics_emit) >= _LIVE_METRICS_INTERVAL_SECONDS:
                    self._last_metrics_emit = now
                    live_metrics = self._build_live_metrics(now)
                    self.last_metrics = live_metrics
                    await self._emit_metrics_safe(live_metrics)
            normalized = self._normalizer.feed(chunk)
            if normalized:
                self._observe_chat_chunk(normalized)
                yield normalized
        tail = self._normalizer.finish()
        if not self._finalized:
            await self._finalize(strict=True)
        if tail:
            self._observe_chat_chunk(tail)
            yield tail
        if not self._accumulator.saw_terminal and not self._accumulator.saw_error:
            if self._api_protocol == "openai_responses":
                reason = "empty_stream" if not self._accumulator.saw_event else "stream_incomplete"
                raise IncompleteSSEStreamError(reason)
            if self._api_protocol == "openai_chat_completions" and not self._saw_chat_finish_reason:
                reason = "empty_stream" if not self._accumulator.saw_event else "stream_incomplete"
                raise IncompleteSSEStreamError(reason)

    async def aclose(self) -> None:
        try:
            await self._response.aclose()
        finally:
            if not self._finalized:
                await self._finalize(strict=False)

    async def _finalize(self, *, strict: bool) -> None:
        if self._finalized:
            return
        self._finalized = True
        self._accumulator.finish()
        finished = time.perf_counter()
        if self._accumulator.saw_first_content and self._first_token_at is None:
            self._first_token_at = finished
        if not strict and not self._accumulator.has_observation(self._headers):
            return
        payload = self._accumulator.extract_payload(self._headers)
        latency_ms: int | None = None
        if self._started is not None:
            latency_ms = min(86_400_000, max(0, int((finished - self._started) * 1000)))
            payload["latency_ms"] = latency_ms
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        metrics = self._build_final_metrics(usage=usage, latency_ms=latency_ms, finished=finished)
        self.last_metrics = metrics
        if strict:
            try:
                await self._record_response(self._record_id, payload)
            except Exception:
                raise RuntimeFailure("response_record_failed") from None
            await self._emit_metrics_safe(metrics)
            return
        await _record_response_shielded(self._record_response, self._record_id, payload, timeout=5.0)
        await self._emit_metrics_safe(metrics)


class AdmittedTransport(httpx.AsyncBaseTransport):
    """每次真正发往模型的 HTTP 请求前先校验准入与配额，并在响应时记录用量与耗时。"""

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        admit_request: RequestAdmission,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
        api_protocol: ApiProtocol = "openai_responses",
        *,
        context_window_tokens: int | None = None,
        on_metrics: MetricsCallback | None = None,
    ):
        self._inner = inner
        self._admit_request = admit_request
        self._record_response = record_response
        self._stop_reason = stop_reason
        self._api_protocol = api_protocol
        self._context_window_tokens = context_window_tokens
        self._on_metrics = on_metrics
        self._last_stream: ObservedSSEStream | None = None
        self._last_metrics_cache: dict[str, Any] | None = None
        self._last_http_status: int | None = None
        self._last_retry_after: float | None = None
        self._turn_state: str | None = None

    def last_diagnostics(self) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "http_status": self._last_http_status,
            "retry_after": self._last_retry_after,
        }
        if self._last_stream is not None:
            summary.update(self._last_stream.diagnostic_summary())
        return summary

    def last_metrics(self) -> dict[str, Any] | None:
        if self._last_stream is not None and self._last_stream.last_metrics is not None:
            return dict(self._last_stream.last_metrics)
        return dict(self._last_metrics_cache) if self._last_metrics_cache is not None else None

    async def _validate_and_admit_request(self, request: httpx.Request) -> str:
        if self._stop_reason is not None and (reason := self._stop_reason()):
            raise RuntimeStop(reason)
        if self._turn_state and "x-codex-turn-state" not in request.headers:
            request.headers["x-codex-turn-state"] = self._turn_state
        raw = await request.aread()
        if len(raw) > MAX_REQUEST_BYTES:
            raise RuntimeFailure("request_body_too_large")
        if request.method != "POST":
            raise RuntimeFailure("unsupported_model_request")
        body = json.loads(raw)
        # 仅允许流式函数调用，禁止托管工具、后台窗口与自定义缓存有效期以保持计费口径一致。
        if (
            body.get("stream") is not True
            or body.get("background")
            or any(body.get(name) is not None for name in ("prompt_cache_options", "prompt_cache_retention"))
            or any(not _is_allowed_function_tool(tool) for tool in body.get("tools", []))
        ):
            raise RuntimeFailure("unsupported_model_request")
        digest = "sha256:" + hashlib.sha256(rfc8785.dumps(body)).hexdigest()
        try:
            return await self._admit_request(digest, len(raw))
        except TaskBoundaryError as error:
            raise RuntimeStop(error.code) from None
        except Exception:
            raise RuntimeStop("request_admission_denied") from None

    async def _handle_non_sse_response(
        self,
        response: httpx.Response,
        *,
        record_id: str,
        started: float,
    ) -> httpx.Response:
        try:
            await response.aread()
        except BaseException:
            await response.aclose()
            raise
        latency_ms = min(86_400_000, max(0, int((time.perf_counter() - started) * 1000)))
        data: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, UnicodeDecodeError):
            pass
        payload = extract_usage_from_json(response.headers, data)
        payload["latency_ms"] = latency_ms
        if response.status_code >= 400 and not _has_usage_values(payload.get("usage")):
            payload["usage"] = None
            payload["no_charge_reason"] = f"http_{response.status_code}"
        try:
            await self._record_response(record_id, payload)
        except Exception:
            raise RuntimeFailure("response_record_failed") from None
        if response.status_code < 400:
            await response.aclose()
            raise RuntimeFailure("unsupported_model_request")
        return response

    def _wrap_sse_response(
        self,
        request: httpx.Request,
        response: httpx.Response,
        *,
        record_id: str,
        started: float,
    ) -> httpx.Response:
        wrapped = ObservedSSEStream(
            response,
            record_id=record_id,
            record_response=self._record_response,
            stop_reason=self._stop_reason,
            api_protocol=self._api_protocol,
            started=started,
            context_window_tokens=self._context_window_tokens,
            on_metrics=self._on_metrics,
        )
        self._last_stream = wrapped
        headers = response.headers.copy()
        headers.pop("content-encoding", None)
        headers.pop("content-length", None)
        return httpx.Response(
            status_code=response.status_code,
            headers=headers,
            stream=wrapped,
            extensions=response.extensions,
            request=request,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._last_stream is not None and self._last_stream.last_metrics is not None:
            self._last_metrics_cache = dict(self._last_stream.last_metrics)
        record_id = await self._validate_and_admit_request(request)
        self._last_http_status = None
        self._last_stream = None
        self._last_retry_after = None
        started = time.perf_counter()
        try:
            response = await self._inner.handle_async_request(request)
        except _PRE_DELIVERY_EXCEPTIONS as error:
            latency_ms = min(86_400_000, max(0, int((time.perf_counter() - started) * 1000)))
            await _record_response_shielded(
                self._record_response,
                record_id,
                {"latency_ms": latency_ms, "no_charge_reason": _pre_delivery_no_charge_reason(error)},
                timeout=5.0,
            )
            raise
        if turn_state := response.headers.get("x-codex-turn-state"):
            trimmed_state = turn_state.strip()
            if trimmed_state and len(trimmed_state) <= 4096 and not any(ch in "\r\n\x00" for ch in trimmed_state):
                self._turn_state = trimmed_state
        self._last_http_status = response.status_code
        self._last_retry_after = _parse_retry_after(response.headers) if response.status_code >= 400 else None
        self._last_stream = None
        if response.status_code >= 400 or not is_sse_content_type(response.headers):
            return await self._handle_non_sse_response(response, record_id=record_id, started=started)
        return self._wrap_sse_response(request, response, record_id=record_id, started=started)

    async def aclose(self) -> None:
        await self._inner.aclose()
