"""Read-only, non-persisted connectivity probe for custom OpenAI-compatible model endpoints."""

from __future__ import annotations

import re
import time

import httpx

from packages.contracts.p2.model_configs import ModelConfigTestResult, TestModelConfigRequest

_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")
_SAFE_TIER_RE = re.compile(r"^[a-z0-9_-]{1,48}$")


def _safe_model_id(value: object) -> str | None:
    if isinstance(value, str) and _SAFE_MODEL_RE.fullmatch(value.strip()):
        return value.strip()
    return None


def _safe_service_tier(value: object) -> str | None:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if _SAFE_TIER_RE.fullmatch(normalized):
            return normalized
    return None


def probe_model_endpoint(
    request: TestModelConfigRequest,
    *,
    transport: httpx.BaseTransport | None = None,
) -> ModelConfigTestResult:
    """Test endpoint reachability, authentication and optional 1-token inference without logging secrets."""
    headers: dict[str, str] = {"Accept": "application/json"}
    if request.request_options.extra_headers:
        headers.update(request.request_options.extra_headers)
    if request.auth_mode == "secret_store":
        if not request.api_key:
            return ModelConfigTestResult(
                ok=False,
                code="model_test_api_key_required",
                latency_ms=0,
                api_protocol=request.api_protocol,
                message="需要填写当前 API Key 才能执行在线连通性探测（密钥不会写入命令日志）。",
            )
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
    url = request.base_url.rstrip("/") + "/models"
    resp = client.get(url, headers=headers)
    latency = _elapsed_ms(started)
    if resp.status_code in (401, 403):
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_auth_failed",
            http_status=resp.status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message=f"端点拒绝认证（HTTP {resp.status_code}），请检查 API Key 或附加请求头。",
        )
    if resp.status_code >= 400:
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_http_error",
            http_status=resp.status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message=f"GET /models 返回 HTTP {resp.status_code}；部分兼容网关不支持 /models，可勾选「发送 1-token 推理探测」。",
        )
    discovered: list[str] = []
    try:
        parsed = resp.json()
        data = parsed.get("data") if isinstance(parsed, dict) else None
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    mid = _safe_model_id(entry.get("id"))
                    if mid:
                        discovered.append(mid)
    except ValueError:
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
        http_status=resp.status_code,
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
    if request.api_protocol == "openai_responses":
        url = base + "/responses"
        body: dict[str, object] = {
            "model": request.model_name,
            "input": "ping",
            "max_output_tokens": 16,
            "store": False if opts.send_openai_store is None else opts.send_openai_store,
        }
        if opts.reasoning_effort is not None:
            body["reasoning"] = {"effort": opts.reasoning_effort}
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
            "stream": False,
        }
        if opts.reasoning_effort is not None:
            body["reasoning_effort"] = opts.reasoning_effort
        if opts.service_tier is not None:
            body["service_tier"] = opts.service_tier
        if opts.temperature is not None:
            body["temperature"] = opts.temperature
    resp = client.post(url, headers={**headers, "Content-Type": "application/json"}, json=body)
    latency = _elapsed_ms(started)
    if resp.status_code in (401, 403):
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_auth_failed",
            http_status=resp.status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message=f"推理探测认证失败（HTTP {resp.status_code}）。",
        )
    if resp.status_code >= 400:
        return ModelConfigTestResult(
            ok=False,
            code="model_probe_inference_failed",
            http_status=resp.status_code,
            latency_ms=latency,
            api_protocol=request.api_protocol,
            message=(
                f"协议 {request.api_protocol} 推理探测返回 HTTP {resp.status_code}，"
                "请核对模型 ID、协议类型、推理强度或服务档位是否受该端点支持。"
            ),
        )
    resolved_model = None
    observed_tier = None
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            resolved_model = _safe_model_id(parsed.get("model"))
            observed_tier = _safe_service_tier(parsed.get("service_tier"))
    except ValueError:
        pass
    tier_note = f"，服务档位：{observed_tier}" if observed_tier else ""
    return ModelConfigTestResult(
        ok=True,
        code="model_probe_inference_ok",
        http_status=resp.status_code,
        latency_ms=latency,
        api_protocol=request.api_protocol,
        model_found=True,
        resolved_model=resolved_model or request.model_name,
        observed_service_tier=observed_tier,
        message=f"推理探测成功（HTTP {resp.status_code}，返回模型：{resolved_model or request.model_name}{tier_note}）。",
    )
