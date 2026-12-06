"""Ephemeral PydanticAI turn with admission at each actual HTTP attempt."""

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
import rfc8785
from openai import AsyncOpenAI
from pydantic import SecretStr
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, capture_run_messages
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage, ModelRequest, ModelResponse, RetryPromptPart, ToolCallPart, ToolReturnPart, repair_messages,
)
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from modules.collaboration.errors import TaskBoundaryError
from modules.tool_gateway.gateway import GatewayFailure, ToolGateway
from packages.contracts.p2.model_configs import ApiProtocol, ModelRequestOptions
from packages.contracts.p2.review_agent import ReviewHandoff
from packages.contracts.p2.runtime import DevelopmentHandoff
from packages.contracts.p2.verification_agent import VerificationHandoff

RequestAdmission = Callable[[str, int], Awaitable[str]]
ResponseRecorder = Callable[[str, dict[str, Any]], Awaitable[None]]
MAX_REQUEST_BYTES = 1024 * 1024
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")
_SERVICE_TIER_RE = re.compile(r"^[a-z0-9_-]{1,48}$")


def _safe_identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed if _SAFE_ID_RE.fullmatch(trimmed) else None


def _safe_service_tier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if _SERVICE_TIER_RE.fullmatch(normalized) else None


def _safe_token_count(value: Any) -> int | None:
    if type(value) is int and 0 <= value <= 9007199254740991:
        return value
    return None


def _extract_usage_payload(response: httpx.Response, data: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized usage metadata across OpenAI Responses and Chat Completions."""
    usage = data.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    input_details = usage.get("input_tokens_details")
    input_details = input_details if isinstance(input_details, dict) else {}
    prompt_details = usage.get("prompt_tokens_details")
    prompt_details = prompt_details if isinstance(prompt_details, dict) else {}

    input_tokens = _safe_token_count(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _safe_token_count(usage.get("prompt_tokens"))

    output_tokens = _safe_token_count(usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _safe_token_count(usage.get("completion_tokens"))

    cached_input = _safe_token_count(input_details.get("cached_tokens"))
    if cached_input is None:
        cached_input = _safe_token_count(prompt_details.get("cached_tokens"))
    if cached_input is None:
        cached_input = _safe_token_count(usage.get("prompt_cache_hit_tokens"))

    cache_write = _safe_token_count(input_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = _safe_token_count(prompt_details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = _safe_token_count(usage.get("cache_creation_input_tokens"))

    request_id = next(iter(response.headers.get_list("x-request-id", split_commas=True)), None)
    return {
        "provider_response_id": _safe_identifier(data.get("id")),
        "provider_request_id": _safe_identifier(request_id),
        "response_model": _safe_identifier(data.get("model")),
        "service_tier": _safe_service_tier(data.get("service_tier")),
        "usage": {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input,
            "cache_write_tokens": cache_write,
            "output_tokens": output_tokens,
        },
    }


@dataclass(frozen=True)
class TurnOutput:
    messages: tuple[ModelMessage, ...]
    deferred: DeferredToolRequests | None
    handoff: DevelopmentHandoff | None = None
    stop_reason: str | None = None
    verification: VerificationHandoff | None = None
    review: ReviewHandoff | None = None


class RuntimeFailure(Exception):
    def __init__(self, code: str, messages: Sequence[ModelMessage] = ()):
        super().__init__(code)
        self.code = code
        self.messages = tuple(messages)


class _RuntimeStop(Exception):
    pass


class _AdmittedTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        admit_request: RequestAdmission,
        record_response: ResponseRecorder,
        stop_reason: Callable[[], str | None] | None,
    ):
        self._inner = inner
        self._admit_request = admit_request
        self._record_response = record_response
        self._stop_reason = stop_reason

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._stop_reason is not None and (reason := self._stop_reason()):
            raise _RuntimeStop(reason)
        raw = await request.aread()
        if len(raw) > MAX_REQUEST_BYTES:
            raise RuntimeFailure("request_body_too_large")
        if request.method != "POST":
            raise RuntimeFailure("unsupported_model_request")
        body = json.loads(raw)
        # Streaming, hosted tools, background windows and a selected cache lifetime
        # are outside the versioned price basis used for reservation and cost.
        if (body.get("stream") or body.get("background")
                or any(body.get(name) is not None for name in ("prompt_cache_options", "prompt_cache_retention"))
                or any(tool.get("type") != "function" for tool in body.get("tools", []))):
            raise RuntimeFailure("unsupported_model_request")
        digest = "sha256:" + hashlib.sha256(rfc8785.dumps(body)).hexdigest()
        try:
            record_id = await self._admit_request(digest, len(raw))
        except TaskBoundaryError as error:
            raise _RuntimeStop(error.code) from None
        except Exception:
            raise _RuntimeStop("request_admission_denied") from None
        response = await self._inner.handle_async_request(request)
        try:
            await response.aread()
        except BaseException:
            await response.aclose()
            raise

        data: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, UnicodeDecodeError):
            pass
        payload = _extract_usage_payload(response, data)
        try:
            await self._record_response(record_id, payload)
        except Exception:
            raise RuntimeFailure("response_record_failed") from None
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def tool_call_frontier(message_history: Sequence[ModelMessage]) -> tuple[list[ToolCallPart], set[str]]:
    returned_ids: set[str] = set()
    for message in reversed(message_history):
        if isinstance(message, ModelResponse):
            return message.tool_calls, returned_ids
        if isinstance(message, ModelRequest):
            returned_ids.update(part.tool_call_id for part in message.parts
                if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_call_id)
    return [], returned_ids


async def run_turn(
    *,
    model_name: str,
    base_url: str,
    api_key: SecretStr,
    api_protocol: ApiProtocol = "openai_responses",
    request_options: ModelRequestOptions | None = None,
    prompt: str | None,
    message_history: Sequence[ModelMessage],
    max_seconds: float,
    max_output_tokens: int,
    admit_request: RequestAdmission,
    record_response: ResponseRecorder,
    deferred_results: DeferredToolResults | None = None,
    gateway: ToolGateway | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    instructions: str | None = None,
    developer: bool = False,
    stop_reason: Callable[[], str | None] | None = None,
    verifier: bool = False,
    reviewer: bool = False,
) -> TurnOutput:
    """Inputs and history live only in memory; persistence belongs to the caller."""
    captured: list[ModelMessage] = []
    history_length = len(message_history)
    try:
        calls, returned_ids = tool_call_frontier(message_history)
        call_ids = {call.tool_call_id for call in calls}
        if len(call_ids) != len(calls):
            raise RuntimeFailure("deferred_results_incomplete")
        pending_ids = call_ids - returned_ids
        if deferred_results is not None:
            result_ids = set(deferred_results.calls) | set(deferred_results.approvals)
            if (not pending_ids or pending_ids != result_ids
                    or set(deferred_results.calls) & set(deferred_results.approvals)):
                raise RuntimeFailure("deferred_results_incomplete")
        elif pending_ids:
            raise RuntimeFailure("deferred_results_required")
        # Agent.run cleans the history before capture, which can merge adjacent requests.
        # Use the same public cleanup only to locate the new-message boundary.
        history_length = len(repair_messages(message_history, repair_last_response=False))
        async with asyncio.timeout(max_seconds):
            admitted = _AdmittedTransport(transport or httpx.AsyncHTTPTransport(), admit_request,
                                           record_response, stop_reason)
            async with httpx.AsyncClient(transport=admitted, follow_redirects=False) as http_client:
                options = request_options or ModelRequestOptions()
                client_kwargs: dict[str, Any] = {
                    "api_key": api_key.get_secret_value(),
                    "base_url": base_url,
                    "http_client": http_client,
                    "max_retries": 2,
                    "timeout": None,
                }
                if options.extra_headers:
                    client_kwargs["default_headers"] = dict(options.extra_headers)
                client = AsyncOpenAI(**client_kwargs)
                provider = OpenAIProvider(openai_client=client)
                allow_parallel = bool(
                    gateway is not None and gateway.protocol_revision != "dispatch-r1"
                )
                model_settings: dict[str, Any] = {
                    "max_tokens": max_output_tokens,
                    "parallel_tool_calls": allow_parallel,
                }
                if options.temperature is not None:
                    model_settings["temperature"] = options.temperature
                if options.reasoning_effort is not None:
                    model_settings["openai_reasoning_effort"] = options.reasoning_effort
                if options.service_tier is not None:
                    model_settings["openai_service_tier"] = options.service_tier
                if api_protocol == "openai_chat_completions":
                    model = OpenAIChatModel(model_name, provider=provider)
                else:
                    model = OpenAIResponsesModel(model_name, provider=provider)
                    if options.send_openai_store is not None:
                        model_settings["openai_store"] = options.send_openai_store
                agent = Agent(model, tools=gateway.tools() if gateway else (), instructions=instructions,
                              output_type=[ReviewHandoff if reviewer else VerificationHandoff if verifier
                                           else DevelopmentHandoff if developer else str,
                                           DeferredToolRequests])
                with capture_run_messages() as captured:
                    result = await agent.run(
                        prompt,
                        message_history=message_history,
                        deferred_tool_results=deferred_results,
                        model_settings=model_settings,
                        usage_limits=UsageLimits(request_limit=None, output_tokens_limit=max_output_tokens),
                    )
                return TurnOutput(tuple(result.new_messages()),
                                  result.output if isinstance(result.output, DeferredToolRequests) else None,
                                  handoff=result.output if isinstance(result.output, DevelopmentHandoff) else None,
                                  verification=result.output if isinstance(result.output, VerificationHandoff) else None,
                                  review=result.output if isinstance(result.output, ReviewHandoff) else None)
    except TimeoutError:
        return TurnOutput(tuple(captured[history_length:]), None, stop_reason="turn_timeout")
    except _RuntimeStop as error:
        return TurnOutput(tuple(captured[history_length:]), None, stop_reason=str(error))
    except GatewayFailure as error:
        code = str(error)
        if code == "tool_admission_denied":
            return TurnOutput(tuple(captured[history_length:]), None, stop_reason=code)
    except UsageLimitExceeded:
        reason = stop_reason() if stop_reason is not None else None
        return TurnOutput(tuple(captured[history_length:]), None, stop_reason=reason or "turn_limit_reached")
    except RuntimeFailure as error:
        code = error.code
    except Exception:
        code = "model_request_failed"
    # Raise outside the handler so provider, callback, and history exceptions are not chained.
    raise RuntimeFailure(code, captured[history_length:])
