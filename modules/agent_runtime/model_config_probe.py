"""Read-only, non-persisted streaming connectivity probe for OpenAI-compatible and Anthropic model endpoints."""

from __future__ import annotations

import json
import time

import httpx

from modules.tool_gateway.url_safety import UrlSafetyError, validate_outbound_url
from packages.contracts.agent.model_configs import ModelConfigTestResult, TestModelConfigRequest
from .anthropic_model import DEFAULT_ANTHROPIC_VERSION, anthropic_messages_url, anthropic_v1_base_url
from .sse_parser import MAX_SSE_EVENT_BYTES, SSEUsageAccumulator, is_sse_content_type, safe_identifier

MAX_MODELS_RESPONSE_BYTES = 1024 * 1024


def probe_model_endpoint(
    request: TestModelConfigRequest,
    *,
    transport: httpx.BaseTransport | None = None,
    allow_private_endpoints: bool = True,
) -> ModelConfigTestResult:
    """Test endpoint reachability, authentication and optional streaming inference without logging secrets."""
    try:
        validate_outbound_url(
            request.base_url,
            allow_private=allow_private_endpoints,
            resolve_dns=transport is None,
            fail_on_dns_error=False,
        )
    except UrlSafetyError as exc:
        message = exc.message
        if exc.code == "url_private_network_forbidden":
            message = "项目级探测默认禁止访问本机或内网地址；如需允许请在服务端启用 CLOUDHELM_ALLOW_PRIVATE_MODEL_ENDPOINTS=1。"
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_target_forbidden",
            latency_ms=0,
            api_protocol=request.api_protocol,
            message=message,
        )

    headers: dict[str, str] = {"Accept": "application/json"}
    if request.request_options.extra_headers:
        headers.update(request.request_options.extra_headers)
    is_anthropic = request.api_protocol == "anthropic_messages"
    if is_anthropic and not any(k.lower() == "anthropic-version" for k in headers):
        headers["anthropic-version"] = DEFAULT_ANTHROPIC_VERSION
    if request.auth_mode == "secret_store":
        if not request.api_key:
            return ModelConfigTestResult(
                ok=False,
                code="model_test_api_key_required",
                latency_ms=0,
                api_protocol=request.api_protocol,
                message="需要填写当前 API Key 才能执行在线连通性探测（密钥不会写入命令日志）。",
            )
        if is_anthropic:
            headers["x-api-key"] = request.api_key
        else:
            headers["Authorization"] = f"Bearer {request.api_key}"

    started = time.perf_counter()
    try:
        with httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(request.timeout_seconds, connect=min(5.0, float(request.timeout_seconds))),
            follow_redirects=False,
        ) as client:
            if request.verify_inference and request.model_name:
                return _probe_inference(client, request, headers, started)
            return _probe_models_list(client, request, headers, started)
    except httpx.TimeoutException:
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_timeout",
            latency_ms=_elapsed_ms(started),
            api_protocol=request.api_protocol,
            message=f"在 {request.timeout_seconds} 秒内未收到端点响应，请检查 Base URL、代理或网络连通性。",
        )
    except httpx.HTTPError:
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_connection_failed",
            latency_ms=_elapsed_ms(started),
            api_protocol=request.api_protocol,
            message="无法连接到目标模型端点（DNS、TLS 证书或连接被拒）。",
        )


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _probe_models_list(
    client: httpx.Client,
    request: TestModelConfigRequest,
    headers: dict[str, str],
    started: float,
) -> ModelConfigTestResult:
    base = (
        anthropic_v1_base_url(request.base_url)
        if request.api_protocol == "anthropic_messages"
        else request.base_url.rstrip("/")
    )
    url = base + "/models"
    with client.stream("GET", url, headers=headers) as resp:
        status_code = resp.status_code
        if status_code in (401, 403):
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_auth_failed",
                http_status=status_code,
                latency_ms=_elapsed_ms(started),
                api_protocol=request.api_protocol,
                message=f"端点拒绝认证（HTTP {status_code}），请检查 API Key 或附加请求头。",
            )
        if status_code >= 400:
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_http_error",
                http_status=status_code,
                latency_ms=_elapsed_ms(started),
                api_protocol=request.api_protocol,
                message=f"GET /models 返回 HTTP {status_code}；部分兼容网关不支持 /models，可勾选「发送流式推理探测」。",
            )
        chunks: list[bytes] = []
        total_bytes = 0
        for chunk in resp.iter_bytes():
            total_bytes += len(chunk)
            if total_bytes > MAX_MODELS_RESPONSE_BYTES:
                return ModelConfigTestResult(
                    ok=False,
                    code="model_probe_response_too_large",
                    http_status=status_code,
                    latency_ms=_elapsed_ms(started),
                    api_protocol=request.api_protocol,
                    message="GET /models 响应体超过 1 MiB 安全上限，已中止读取。",
                )
            chunks.append(chunk)
    latency = _elapsed_ms(started)
    discovered: list[str] = []
    try:
        parsed = json.loads(b"".join(chunks).decode("utf-8"))
        data = parsed.get("data") if isinstance(parsed, dict) else None
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    mid = safe_identifier(entry.get("id"))
                    if mid:
                        discovered.append(mid)
    except (ValueError, UnicodeDecodeError):
        pass
    model_found = None
    if request.model_name is not None and discovered:
        model_found = any(
            item == request.model_name or item.startswith(request.model_name + "-") or item.endswith("/" + request.model_name)
            for item in discovered
        )
    msg = (
        f"端点连通且认证通过（发现 {len(discovered)} 个模型"
        + ("" if model_found is None else "，目标模型已匹配" if model_found else "，列表中未直接看到目标模型名")
        + "）。"
    )
    return ModelConfigTestResult(
        ok=True,
        code="model_probe_ok",
        http_status=status_code,
        latency_ms=latency,
        api_protocol=request.api_protocol,
        model_found=model_found,
        discovered_model_count=len(discovered),
        resolved_model=request.model_name if model_found else None,
        message=msg,
    )


def _probe_inference(
    client: httpx.Client,
    request: TestModelConfigRequest,
    headers: dict[str, str],
    started: float,
) -> ModelConfigTestResult:
    base = request.base_url.rstrip("/")
    opts = request.request_options
    if request.api_protocol == "anthropic_messages":
        url = anthropic_messages_url(request.base_url)
        body: dict[str, object] = {
            "model": request.model_name,
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": True,
        }
        if opts.temperature is not None:
            body["temperature"] = opts.temperature
    elif request.api_protocol == "openai_responses":
        url = base + "/responses"
        body = {
            "model": request.model_name,
            "input": "ping",
            "max_output_tokens": 16,
            "stream": True,
        }
        if opts.send_openai_store is not None:
            body["store"] = opts.send_openai_store
        if opts.reasoning_effort is not None:
            reasoning_cfg: dict[str, object] = {"effort": opts.reasoning_effort}
            if opts.reasoning_effort != "none":
                reasoning_cfg["summary"] = "auto"
            body["reasoning"] = reasoning_cfg
        if opts.service_tier is not None:
            body["service_tier"] = opts.service_tier
        if opts.temperature is not None:
            body["temperature"] = opts.temperature
    else:
        url = base + "/chat/completions"
        body = {
            "model": request.model_name,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 16 if opts.reasoning_effort is not None else 8,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if opts.reasoning_effort is not None:
            body["reasoning_effort"] = opts.reasoning_effort
        if opts.service_tier is not None:
            body["service_tier"] = opts.service_tier
        if opts.temperature is not None:
            body["temperature"] = opts.temperature

    req_headers = {**headers, "Accept": "text/event-stream", "Content-Type": "application/json"}
    with client.stream("POST", url, headers=req_headers, json=body) as resp:
        if resp.status_code in (401, 403):
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_auth_failed",
                http_status=resp.status_code,
                latency_ms=_elapsed_ms(started),
                api_protocol=request.api_protocol,
                message=f"流式推理探测认证失败（HTTP {resp.status_code}）。",
            )
        if resp.status_code >= 400:
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_inference_failed",
                http_status=resp.status_code,
                latency_ms=_elapsed_ms(started),
                api_protocol=request.api_protocol,
                message=(
                    f"协议 {request.api_protocol} 流式推理探测返回 HTTP {resp.status_code}，"
                    "请核对模型 ID、协议类型、推理强度或服务档位是否受该端点支持。"
                ),
            )
        if not is_sse_content_type(resp.headers):
            return ModelConfigTestResult(
                ok=False,
                code="model_probe_streaming_unsupported",
                http_status=resp.status_code,
                latency_ms=_elapsed_ms(started),
                api_protocol=request.api_protocol,
                message="端点未返回 text/event-stream 流式响应；当前单 Agent 要求支持 SSE 流式推理。",
            )
        accumulator = SSEUsageAccumulator()
        total_bytes = 0
        for chunk in resp.iter_bytes():
            total_bytes += len(chunk)
            if total_bytes > MAX_SSE_EVENT_BYTES:
                break
            accumulator.feed(chunk)
        accumulator.finish()
        latency = _elapsed_ms(started)
        status_code = resp.status_code

    if accumulator.saw_error:
        code_note = f"（{accumulator.error_code}）" if accumulator.error_code else ""
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_inference_failed",
            http_status=status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message=f"流式响应返回上游错误事件{code_note}，请核对模型 ID、协议类型、额度或参数配置。",
        )
    if not accumulator.saw_event:
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_streaming_unsupported",
            http_status=status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message="未在流式响应中解析到有效的 SSE 事件帧，请检查端点兼容性。",
        )
    resolved_model = accumulator.response_model
    observed_tier = accumulator.service_tier
    tier_note = f"，服务档位：{observed_tier}" if observed_tier else ""
    return ModelConfigTestResult(
        ok=True,
        code="model_probe_inference_ok",
        http_status=status_code,
        latency_ms=latency,
        api_protocol=request.api_protocol,
        model_found=True,
        resolved_model=resolved_model or request.model_name,
        observed_service_tier=observed_tier,
        message=f"流式推理探测成功（HTTP {status_code}，返回模型：{resolved_model or request.model_name}{tier_note}）。",
    )
