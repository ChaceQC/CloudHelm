"""独立源码验证 ai_review 模式：只读读取仓库上下文并调用已配置模型生成 Markdown 审查报告。"""

from __future__ import annotations

from collections.abc import Mapping
import json
import re
import time
from typing import Any

import httpx
from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.agent_runtime.anthropic_model import DEFAULT_ANTHROPIC_VERSION, anthropic_messages_url
from modules.agent_runtime.model_config_store import (
    ResolvedModelBinding,
    resolve_selection_in_uow,
    resolve_worker_api_key,
)
from modules.agent_runtime.task_title_generator import allow_private_model_endpoints_for_scope
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_text, secret_context_path
from modules.common.url_safety import UrlSafetyError, validate_outbound_url
from packages.contracts.agent.model_configs import ApiProtocol, AuthMode, ModelRequestOptions

_NO_AUTH_PLACEHOLDER = "cloudhelm-no-auth"
_MAX_TREE_PATHS = 200
_MAX_REVIEW_FILES = 24
_MAX_SINGLE_FILE_BYTES = 8 * 1024
_MAX_TOTAL_CONTEXT_BYTES = 48 * 1024
_MAX_RESPONSE_BYTES = 512 * 1024
_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>[\s\S]*?</think>", re.IGNORECASE)

_LOCK_OR_MINIFIED_NAMES = frozenset({
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock",
    "Cargo.lock", "poetry.lock", "go.sum", "Gemfile.lock", "composer.lock",
})
_PRIORITY_EXACT_NAMES = frozenset({
    "cloudhelm.project.json", "compose.yaml", "compose.yml",
    "docker-compose.yaml", "docker-compose.yml", "dockerfile",
    "readme.md", "readme", "pyproject.toml", "package.json",
    "cargo.toml", "go.mod",
})
_TEXT_EXTENSIONS = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".cpp", ".c", ".h",
    ".sql", ".sh", ".yaml", ".yml", ".json", ".toml", ".md", ".html", ".css",
)

AI_REVIEW_SYSTEM_PROMPT = (
    "你是一名资深软件工程与安全代码审查工程师。你将收到一份只读源码版本的目录树和关键文件内容。\n"
    "请严格基于提供的源码进行只读代码审查与风险分析，使用自然清晰的简体中文 Markdown 输出报告，"
    "不要编造未看到的文件或行号，不要包含任何猜测性凭据。\n"
    "报告建议包含以下章节：\n"
    "1. 总体评价与风险等级\n"
    "2. 关键缺陷与潜在风险（按严重程度列出文件路径与具体原因）\n"
    "3. 安全、配置与交付边界检查\n"
    "4. 测试覆盖与可维护性改进建议"
)


def _file_priority(path: str) -> tuple[int, str]:
    leaf = path.rsplit("/", 1)[-1].casefold()
    if leaf in _PRIORITY_EXACT_NAMES or leaf.startswith("dockerfile"):
        return (0, path)
    if leaf.endswith(_TEXT_EXTENSIONS):
        return (1, path)
    return (2, path)


def _should_skip_review_file(path: str) -> bool:
    if secret_context_path(path):
        return True
    leaf = path.rsplit("/", 1)[-1]
    lower = leaf.casefold()
    if leaf in _LOCK_OR_MINIFIED_NAMES or lower.endswith((".min.js", ".min.css", ".map")):
        return True
    return False


def build_readonly_review_context(
    files: Mapping[str, bytes],
    *,
    commit_sha: str,
    branch: str,
    source_revision_id: str,
    focus_prompt: str | None = None,
) -> tuple[str, int, list[str]]:
    """从只读文件映射中筛选目录树与关键源码片段，全程跳过敏感路径并做脱敏与字节截断。"""
    visible_paths = sorted(path for path in files if not secret_context_path(path))
    tree_lines = visible_paths[:_MAX_TREE_PATHS]
    tree_section = "\n".join(f"- {path}" for path in tree_lines)
    if len(visible_paths) > _MAX_TREE_PATHS:
        tree_section += f"\n- ...（共 {len(visible_paths)} 个非敏感文件，已展示前 {_MAX_TREE_PATHS} 个）"

    candidates = [path for path in visible_paths if not _should_skip_review_file(path)]
    candidates.sort(key=_file_priority)

    snippets: list[str] = []
    included_paths: list[str] = []
    used_bytes = 0
    for path in candidates:
        if len(included_paths) >= _MAX_REVIEW_FILES or used_bytes >= _MAX_TOTAL_CONTEXT_BYTES:
            break
        raw = files.get(path)
        if not isinstance(raw, bytes) or b"\x00" in raw:
            continue
        truncated_file = len(raw) > _MAX_SINGLE_FILE_BYTES
        sample = raw[:_MAX_SINGLE_FILE_BYTES]
        try:
            text = sample.decode("utf-8")
        except UnicodeDecodeError:
            continue
        redacted = safe_context_text(text)
        block = f"### `{path}`\n```\n{redacted}\n```"
        if truncated_file:
            block += "\n（文件已按上限截断展示）"
        block_bytes = len(block.encode("utf-8"))
        if used_bytes + block_bytes > _MAX_TOTAL_CONTEXT_BYTES and included_paths:
            break
        snippets.append(block)
        included_paths.append(path)
        used_bytes += block_bytes

    parts = [
        f"源码版本：`{source_revision_id}`",
        f"分支：`{branch}`",
        f"提交：`{commit_sha}`",
    ]
    if focus_prompt:
        parts.append(f"用户指定审查关注点：\n{safe_context_text(focus_prompt)}")
    parts.append(f"## 仓库目录树（共 {len(visible_paths)} 个非敏感文件）\n{tree_section or '（空仓库）'}")
    parts.append("## 关键文件内容\n" + ("\n\n".join(snippets) if snippets else "（无可读文本源码文件）"))
    return "\n\n".join(parts), len(visible_paths), included_paths


def _build_review_http_request(
    *,
    model_name: str,
    base_url: str,
    api_key: SecretStr | None,
    auth_mode: AuthMode,
    api_protocol: ApiProtocol,
    request_options: ModelRequestOptions | None,
    user_prompt: str,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    headers: dict[str, str] = {}
    if request_options is not None and request_options.extra_headers:
        headers.update(request_options.extra_headers)
    headers["Accept"] = "application/json"
    headers["Content-Type"] = "application/json"

    raw_key = api_key.get_secret_value().strip() if api_key is not None else ""
    if raw_key == _NO_AUTH_PLACEHOLDER:
        raw_key = ""

    if api_protocol == "anthropic_messages":
        if not any(k.lower() == "anthropic-version" for k in headers):
            headers["anthropic-version"] = DEFAULT_ANTHROPIC_VERSION
        if auth_mode == "secret_store" and raw_key:
            headers["x-api-key"] = raw_key
        body: dict[str, Any] = {
            "model": model_name,
            "max_tokens": 4096,
            "system": AI_REVIEW_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
            "stream": False,
        }
        return anthropic_messages_url(base_url), headers, body

    if auth_mode == "secret_store" and raw_key:
        headers["Authorization"] = f"Bearer {raw_key}"

    base = base_url.rstrip("/")
    if api_protocol == "openai_responses":
        body = {
            "model": model_name,
            "instructions": AI_REVIEW_SYSTEM_PROMPT,
            "input": user_prompt,
            "max_output_tokens": 4096,
            "stream": False,
        }
        if request_options is not None and request_options.send_openai_store is not None:
            body["store"] = request_options.send_openai_store
        return base + "/responses", headers, body

    body = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": AI_REVIEW_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 4096,
        "stream": False,
    }
    return base + "/chat/completions", headers, body


def _extract_json_review_text(api_protocol: ApiProtocol, payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    if api_protocol == "anthropic_messages":
        parts = [
            blk.get("text", "")
            for blk in (payload.get("content") or ())
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str)
        ]
        return "".join(parts)
    if api_protocol == "openai_responses":
        if isinstance(payload.get("output_text"), str) and payload["output_text"]:
            return payload["output_text"]
        parts: list[str] = []
        for item in payload.get("output") or ():
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for blk in item.get("content") or ():
                if isinstance(blk, dict) and blk.get("type") in {"output_text", "text"}:
                    text = blk.get("text")
                    if isinstance(text, str) and text:
                        parts.append(text)
        return "".join(parts)

    choices = payload.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            msg = choice.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                return msg["content"]
    return ""


def _extract_sse_review_text(api_protocol: ApiProtocol, raw_text: str) -> str:
    parts: list[str] = []
    for line in raw_text.splitlines():
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            continue
        try:
            event = json.loads(data_str)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        ev_type = event.get("type")
        if api_protocol == "anthropic_messages" and ev_type == "content_block_delta":
            delta = event.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                parts.append(delta["text"])
        elif api_protocol == "openai_responses" and ev_type == "response.output_text.delta":
            if isinstance(event.get("delta"), str):
                parts.append(event["delta"])
        else:
            for choice in event.get("choices") or ():
                if isinstance(choice, dict) and isinstance(choice.get("delta"), dict):
                    content = choice["delta"].get("content")
                    if isinstance(content, str):
                        parts.append(content)
    return "".join(parts)


def resolve_ai_review_binding(
    control_engine,
    project_id: str,
    *,
    model_config_id: str | None = None,
) -> tuple[ResolvedModelBinding, SecretStr]:
    """解析项目/全局默认或指定模型配置，并在 Worker 短事务内解密凭据。"""
    with UnitOfWork(control_engine) as uow:
        try:
            binding = resolve_selection_in_uow(
                uow.connection,
                project_id,
                model_config_id=model_config_id,
            )
        except TaskBoundaryError as error:
            if error.code == "agent_model_configuration_not_configured":
                raise TaskBoundaryError("model_config_required", status_code=422) from None
            raise
        api_key = resolve_worker_api_key(uow.connection, binding)
        return binding, api_key


def run_ai_code_review(
    control_engine,
    *,
    project_id: str,
    source_revision_id: str,
    commit_sha: str,
    branch: str,
    files: Mapping[str, bytes],
    focus_prompt: str | None = None,
    model_config_id: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 120.0,
) -> tuple[str, dict[str, Any]]:
    """执行只读 AI 代码审查，返回脱敏 Markdown 报告与结构化摘要。"""
    started = time.monotonic()
    binding, api_key = resolve_ai_review_binding(
        control_engine, project_id, model_config_id=model_config_id,
    )
    allow_private = allow_private_model_endpoints_for_scope(binding.scope_kind)
    try:
        validate_outbound_url(
            binding.base_url,
            allow_private=allow_private,
            resolve_dns=transport is None,
            fail_on_dns_error=False,
        )
    except UrlSafetyError:
        raise TaskBoundaryError("ai_review_endpoint_blocked", status_code=422) from None

    user_prompt, total_files, included_files = build_readonly_review_context(
        files,
        commit_sha=commit_sha,
        branch=branch,
        source_revision_id=source_revision_id,
        focus_prompt=focus_prompt,
    )
    url, headers, body = _build_review_http_request(
        model_name=binding.model.model_id,
        base_url=binding.base_url,
        api_key=api_key,
        auth_mode=binding.auth_mode,
        api_protocol=binding.api_protocol,
        request_options=binding.request_options,
        user_prompt=user_prompt,
    )

    timeout = httpx.Timeout(timeout_seconds, connect=min(10.0, float(timeout_seconds)))
    try:
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) as client:
            response = client.post(url, headers=headers, json=body)
    except httpx.HTTPError:
        raise TaskBoundaryError("ai_review_model_request_failed") from None

    if response.status_code != 200:
        raise TaskBoundaryError("ai_review_model_request_failed")

    raw_bytes = response.content[:_MAX_RESPONSE_BYTES]
    content_type = (response.headers.get("content-type") or "").lower()
    extracted = ""
    if "text/event-stream" in content_type:
        extracted = _extract_sse_review_text(binding.api_protocol, raw_bytes.decode("utf-8", errors="replace"))
    else:
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if parsed is not None:
            extracted = _extract_json_review_text(binding.api_protocol, parsed)
        if not extracted:
            extracted = _extract_sse_review_text(binding.api_protocol, raw_bytes.decode("utf-8", errors="replace"))

    cleaned = _THINK_BLOCK_RE.sub("", extracted).strip()
    if not cleaned:
        raise TaskBoundaryError("ai_review_empty_response")

    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    safe_report = safe_context_text(cleaned)
    summary: dict[str, Any] = {
        "mode": "ai_review",
        "model_config_id": binding.config_id,
        "model_name": binding.model.model_id,
        "api_protocol": binding.api_protocol,
        "files_scanned": total_files,
        "files_reviewed": len(included_files),
        "reviewed_files": included_files,
        "duration_ms": duration_ms,
    }
    return safe_report, summary
