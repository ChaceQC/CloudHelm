"""Hub-side web_search and web_fetch gateway with admission, quotas, SSRF checks and text extraction."""

from __future__ import annotations

from collections.abc import Mapping
from html.parser import HTMLParser
import os
import re
import threading
from typing import Any

import httpx
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.common.errors import RunDisqualified
from modules.common.text_safety import safe_context_text
from modules.workflow.hooks import require_hook
from modules.tasks.guards import read_declaration
from modules.tasks.records import read_registered_reference
from modules.projects.tables import projects
from modules.common.url_safety import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_REDIRECTS,
    DEFAULT_TIMEOUT_SECONDS,
    DnsResolver,
    UrlSafetyError,
    safe_http_get,
    sanitize_url_for_display,
)
from modules.tool_gateway.web_search_providers import (
    SearxngSearchProvider,
    WebSearchProviderError,
    build_default_search_provider,
    is_web_fetch_enabled,
    is_web_search_configured,
)
from packages.contracts.agent.tool_protocol import AgentToolProtocolRevision, NAMED_TOOL_PROTOCOLS
from packages.contracts.agent.web_tools import WEB_TOOL_ACTIONS, WebFetchRequest, WebFetchResult, WebSearchRequest
from packages.contracts.tasks.facts import ResourcePolicyMetadata, WEB_READ_CAPABILITY

DEFAULT_MAX_SEARCH_CALLS_PER_RUN = 10
DEFAULT_MAX_FETCH_CALLS_PER_RUN = 15
MAX_EXTRACTED_CHARS = 24_000
MAX_SNIPPET_CHARS = 600
MAX_TITLE_CHARS = 240
UNTRUSTED_WEB_SOURCE_KIND = "untrusted_web_content"

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4",
    "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
    "table", "td", "th", "tr", "ul",
})
_TEXT_MEDIA_TYPES = frozenset({
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-yaml",
    "application/yaml",
})
_CHARSET_RE = re.compile(r"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", re.IGNORECASE)
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        lowered = tag.lower()
        if lowered in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and lowered in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth == 0 and lowered in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(line for line in lines if line)
        return _MULTI_NEWLINE_RE.sub("\n\n", joined).strip()


def extract_readable_text(body: bytes, content_type: str, *, max_chars: int) -> tuple[str, bool]:
    """Decode text/HTML/JSON/Markdown responses and trim to max_chars."""
    media_type = (content_type.split(";", 1)[0] if content_type else "").strip().casefold()
    if media_type and not (
        media_type.startswith("text/")
        or media_type in _TEXT_MEDIA_TYPES
        or media_type.endswith("+json")
        or media_type.endswith("+xml")
    ):
        raise ValueError("web_fetch_unsupported_content_type")

    charset = "utf-8"
    match = _CHARSET_RE.search(content_type or "")
    if match:
        candidate = match.group(1).strip()
        try:
            b"".decode(candidate)
            charset = candidate
        except LookupError:
            charset = "utf-8"

    decoded = body.decode(charset, errors="replace")
    if media_type in {"text/html", "application/xhtml+xml"} or (
        not media_type and "<html" in decoded[:512].casefold()
    ):
        parser = _HtmlTextExtractor()
        parser.feed(decoded)
        parser.close()
        text = parser.text()
    else:
        text = decoded.replace("\r\n", "\n").replace("\r", "\n").strip()

    limit = min(max(1, max_chars), MAX_EXTRACTED_CHARS)
    truncated = len(text) > limit
    return (text[:limit] if truncated else text), truncated


def read_project_web_policy_in_uow(connection, project_id: str) -> tuple[bool, tuple[str, ...]]:
    row = connection.execute(
        select(projects.c.web_access_enabled, projects.c.web_allowed_domains).where(
            projects.c.project_id == project_id,
        )
    ).mappings().one_or_none()
    if row is None:
        return False, ()
    enabled = bool(row["web_access_enabled"])
    domains = tuple(str(item) for item in (row["web_allowed_domains"] or ()))
    return enabled, domains


def task_has_web_read_capability_in_uow(connection, task: Mapping[str, Any], declaration=None) -> bool:
    decl = declaration if declaration is not None else read_declaration(connection, task)
    record = read_registered_reference(connection, task["project_id"], decl.resource_scope_ref)
    if not isinstance(record.metadata, ResourcePolicyMetadata):
        return False
    return WEB_READ_CAPABILITY in record.metadata.allowed_capabilities


def filter_protocol_tools_in_uow(
    connection,
    task: Mapping[str, Any],
    protocol: AgentToolProtocolRevision,
    *,
    declaration=None,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Keep web.search / web.fetch only when project web access, task web.read policy and server config allow them."""
    declarations = NAMED_TOOL_PROTOCOLS[protocol]
    if not any(tool.action in WEB_TOOL_ACTIONS for tool in declarations):
        return tuple(tool.action for tool in declarations)
    web_enabled, _ = read_project_web_policy_in_uow(connection, task["project_id"])
    has_cap = web_enabled and task_has_web_read_capability_in_uow(connection, task, declaration=declaration)
    allow_search = has_cap and is_web_search_configured(environ)
    allow_fetch = has_cap and is_web_fetch_enabled(environ)
    result: list[str] = []
    for tool in declarations:
        if tool.action == "web.search" and not allow_search:
            continue
        if tool.action == "web.fetch" and not allow_fetch:
            continue
        result.append(tool.action)
    return tuple(result)


class WebToolGateway:
    """Per-Run stateful gateway for web.search and web.fetch."""

    def __init__(
        self,
        engine,
        *,
        search_provider: SearxngSearchProvider | None = None,
        use_default_search_provider: bool = True,
        fetch_transport: httpx.BaseTransport | None = None,
        resolver: DnsResolver | None = None,
        max_search_calls: int = DEFAULT_MAX_SEARCH_CALLS_PER_RUN,
        max_fetch_calls: int = DEFAULT_MAX_FETCH_CALLS_PER_RUN,
        timeout_sec: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._engine = engine
        self._environ = environ
        if search_provider is not None:
            self._search_provider = search_provider
        elif use_default_search_provider:
            self._search_provider = build_default_search_provider(environ)
        else:
            self._search_provider = None
        self._fetch_transport = fetch_transport
        self._resolver = resolver
        self._max_search_calls = max_search_calls
        self._max_fetch_calls = max_fetch_calls
        self._timeout_sec = timeout_sec
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._quota_lock = threading.Lock()
        self._search_counts: dict[str, int] = {}
        self._fetch_counts: dict[str, int] = {}

    def _admit_web_access(self, run_id: str) -> tuple[str | None, tuple[str, ...]]:
        """Check live Run state, deadline, project web toggle and task web.read policy in one short UoW."""
        with UnitOfWork(self._engine) as uow:
            task, _, run, _, now = require_hook("agent_runtime.current_run")(uow, run_id)
            if run["deadline_at"] is not None and now >= run["deadline_at"]:
                raise RunDisqualified("agent_run_deadline_exceeded")
            web_enabled, allowed_domains = read_project_web_policy_in_uow(uow.connection, task["project_id"])
            if not web_enabled:
                return "web_access_disabled", ()
            if not task_has_web_read_capability_in_uow(uow.connection, task):
                return "web_capability_not_allowed", ()
            return None, allowed_domains

    def _reject(self, code: str, message: str, **extra: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": "rejected",
            "code": code,
            "message": safe_context_text(message)[:512],
            "source_kind": UNTRUSTED_WEB_SOURCE_KIND,
        }
        payload.update(extra)
        return payload

    def search(self, run_id: str, request: WebSearchRequest) -> dict[str, Any]:
        safe_query = safe_context_text(request.query)[:256]
        rejection, allowed_domains = self._admit_web_access(run_id)
        if rejection is not None:
            return self._reject(rejection, "当前项目或任务未开启联网权限。", query=safe_query)

        with self._quota_lock:
            used = self._search_counts.get(run_id, 0)
            if used >= self._max_search_calls:
                return self._reject(
                    "web_tool_quota_exceeded",
                    f"本轮运行搜索次数已达上限（{self._max_search_calls} 次）。",
                    query=safe_query,
                )
            if self._search_provider is None:
                return self._reject(
                    "web_search_provider_unavailable",
                    "服务端未启用本机 SearXNG 搜索服务。",
                    query=safe_query,
                )
            self._search_counts[run_id] = used + 1

        try:
            hits = self._search_provider.search(
                request,
                allowed_domains=allowed_domains,
                timeout_sec=self._timeout_sec,
            )
        except WebSearchProviderError as exc:
            return self._reject(exc.code, exc.message, query=safe_query)

        # Re-check after outbound network call so mid-flight revocation/cancellation is respected.
        post_rejection, _ = self._admit_web_access(run_id)
        if post_rejection is not None:
            return self._reject(post_rejection, "联网权限已关闭，已丢弃本次搜索结果。", query=safe_query)

        sanitized_hits = [
            {
                "title": safe_context_text(hit.title)[:MAX_TITLE_CHARS],
                "url": hit.url,
                "snippet": safe_context_text(hit.snippet)[:MAX_SNIPPET_CHARS],
            }
            for hit in hits
        ]
        return {
            "status": "ok",
            "source_kind": UNTRUSTED_WEB_SOURCE_KIND,
            "query": safe_query,
            "result_count": len(sanitized_hits),
            "results": sanitized_hits,
        }

    def fetch(self, run_id: str, request: WebFetchRequest) -> dict[str, Any]:
        display_url = sanitize_url_for_display(request.url)
        rejection, allowed_domains = self._admit_web_access(run_id)
        if rejection is not None:
            return self._reject(rejection, "当前项目或任务未开启联网权限。", url=display_url)
        if not is_web_fetch_enabled(self._environ):
            return self._reject("web_fetch_disabled", "服务端未开启网页抓取功能。", url=display_url)

        with self._quota_lock:
            used = self._fetch_counts.get(run_id, 0)
            if used >= self._max_fetch_calls:
                return self._reject(
                    "web_tool_quota_exceeded",
                    f"本轮运行网页抓取次数已达上限（{self._max_fetch_calls} 次）。",
                    url=display_url,
                )
            self._fetch_counts[run_id] = used + 1

        env = os.environ if self._environ is None else self._environ
        allow_fake_ip_dns = env.get("CLOUDHELM_WEB_ALLOW_FAKE_IP_DNS", "0").strip() == "1"
        try:
            resp = safe_http_get(
                request.url,
                timeout_sec=self._timeout_sec,
                max_bytes=self._max_bytes,
                max_redirects=self._max_redirects,
                allow_private=False,
                allow_fake_ip_dns=allow_fake_ip_dns,
                allowed_domains=allowed_domains,
                transport=self._fetch_transport,
                resolver=self._resolver,
            )
        except UrlSafetyError as exc:
            return self._reject(exc.code, exc.message, url=display_url)
        except httpx.TimeoutException:
            return self._reject("web_fetch_timeout", f"抓取网页超时（>{self._timeout_sec:g} 秒）。", url=display_url)
        except httpx.HTTPError:
            return self._reject("web_fetch_failed", "无法连接到目标网页（DNS、TLS 或网络错误）。", url=display_url)

        post_rejection, _ = self._admit_web_access(run_id)
        if post_rejection is not None:
            return self._reject(post_rejection, "联网权限已关闭，已丢弃本次抓取结果。", url=display_url)

        try:
            extracted, text_truncated = extract_readable_text(
                resp.body,
                resp.content_type,
                max_chars=request.max_chars,
            )
        except ValueError as exc:
            return self._reject(
                str(exc),
                "目标响应不是受支持的文本、HTML、Markdown 或 JSON 内容。",
                url=display_url,
                status_code=resp.status_code,
                content_type=safe_context_text(resp.content_type)[:128],
            )

        safe_text = safe_context_text(extracted)
        result = WebFetchResult(
            url=request.url,
            final_url=resp.final_url,
            status_code=resp.status_code,
            content_type=safe_context_text(resp.content_type)[:128],
            truncated=resp.truncated or text_truncated,
            text=safe_text,
        )
        return {
            "status": "ok",
            "source_kind": UNTRUSTED_WEB_SOURCE_KIND,
            **result.model_dump(mode="json"),
        }
