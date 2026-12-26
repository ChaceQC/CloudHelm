"""Local SearXNG JSON search adapter with strict endpoint validation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import ipaddress
import json
import os
from urllib.parse import urlsplit

import httpx

from modules.tool_gateway.url_safety import (
    DEFAULT_MAX_BYTES,
    DEFAULT_TIMEOUT_SECONDS,
    UrlSafetyError,
    domain_matches,
    validate_outbound_url,
)
from packages.contracts.agent.model_configs import is_forbidden_endpoint_ip, is_private_or_loopback_ip
from packages.contracts.agent.web_tools import WebSearchHit, WebSearchRequest

DEFAULT_SEARXNG_BASE_URL = "http://127.0.0.1:18080"
DEFAULT_SEARXNG_ENGINES = "google,bing,duckduckgo"


class WebSearchProviderError(RuntimeError):
    """Structured error from the configured search provider."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class WebSearchConfig:
    enabled: bool
    base_url: str | None
    engines: str


def validate_searxng_base_url(
    base_url: str,
    *,
    resolve_dns: bool = True,
    resolver=None,
) -> str:
    """Ensure the operator-configured SearXNG endpoint points only to loopback or a fixed private address."""
    try:
        validated = validate_outbound_url(
            base_url,
            allow_private=True,
            resolve_dns=resolve_dns,
            fail_on_dns_error=True,
            resolver=resolver,
        )
    except UrlSafetyError as exc:
        raise WebSearchProviderError("web_search_provider_unavailable", f"搜索服务地址无效：{exc.message}") from None

    parts = urlsplit(validated.url)
    if parts.query or parts.fragment:
        raise WebSearchProviderError("web_search_provider_unavailable", "搜索服务基地址不能包含查询参数或片段。")

    if validated.resolved_ips:
        for ip_text in validated.resolved_ips:
            ip = ipaddress.ip_address(ip_text)
            if is_forbidden_endpoint_ip(ip) or not is_private_or_loopback_ip(ip):
                raise WebSearchProviderError(
                    "web_search_provider_unavailable",
                    "SearXNG 地址只能指向本机回环或运维指定的内网地址。",
                )
    elif validated.host != "localhost" and not validated.host.endswith(".localhost"):
        try:
            literal = ipaddress.ip_address(validated.host)
        except ValueError:
            raise WebSearchProviderError(
                "web_search_provider_unavailable",
                "SearXNG 地址只能指向本机回环或运维指定的内网地址。",
            ) from None
        if is_forbidden_endpoint_ip(literal) or not is_private_or_loopback_ip(literal):
            raise WebSearchProviderError(
                "web_search_provider_unavailable",
                "SearXNG 地址只能指向本机回环或运维指定的内网地址。",
            )

    return validated.url.rstrip("/")


def load_web_search_config(environ: Mapping[str, str] | None = None) -> WebSearchConfig:
    env = os.environ if environ is None else environ
    enabled = env.get("CLOUDHELM_SEARXNG_ENABLED", "0").strip() == "1"
    raw_base = (env.get("CLOUDHELM_SEARXNG_BASE_URL") or "").strip()
    base_url = raw_base or (DEFAULT_SEARXNG_BASE_URL if enabled else None)
    engines = (env.get("CLOUDHELM_SEARXNG_ENGINES") or DEFAULT_SEARXNG_ENGINES).strip() or DEFAULT_SEARXNG_ENGINES
    return WebSearchConfig(enabled=enabled and bool(base_url), base_url=base_url, engines=engines)


def is_web_search_configured(environ: Mapping[str, str] | None = None) -> bool:
    cfg = load_web_search_config(environ)
    if not cfg.enabled or not cfg.base_url:
        return False
    try:
        validate_searxng_base_url(cfg.base_url, resolve_dns=False)
    except WebSearchProviderError:
        return False
    return True


def is_web_fetch_enabled(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("CLOUDHELM_WEB_FETCH_ENABLED", "1").strip() != "0"


def _build_query_string(query: str, domains: Sequence[str]) -> str:
    if not domains:
        return query
    if len(domains) == 1:
        return f"{query} site:{domains[0]}"
    joined = " OR ".join(f"site:{domain}" for domain in domains)
    return f"{query} ({joined})"


def _hit_allowed_by_domains(url: str, allowed_domains: Sequence[str]) -> bool:
    if not allowed_domains:
        return True
    parts = urlsplit(url)
    host = (parts.hostname or "").strip().rstrip(".").casefold()
    if not host:
        return False
    return any(domain_matches(host, pattern) for pattern in allowed_domains)


class SearxngSearchProvider:
    """Query a local or operator-configured SearXNG JSON search endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        engines: str = DEFAULT_SEARXNG_ENGINES,
        timeout_sec: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        transport: httpx.BaseTransport | None = None,
        resolver=None,
    ) -> None:
        self._base_url = validate_searxng_base_url(
            base_url,
            resolve_dns=(transport is None or resolver is not None),
            resolver=resolver,
        )
        self._engines = engines.strip() or DEFAULT_SEARXNG_ENGINES
        self._timeout_sec = timeout_sec
        self._max_bytes = max_bytes
        self._transport = transport
        self._resolver = resolver

    @property
    def base_url(self) -> str:
        return self._base_url

    def search(
        self,
        request: WebSearchRequest,
        *,
        allowed_domains: Sequence[str] = (),
        timeout_sec: float | None = None,
    ) -> tuple[WebSearchHit, ...]:
        base = validate_searxng_base_url(
            self._base_url,
            resolve_dns=(self._transport is None or self._resolver is not None),
            resolver=self._resolver,
        )
        filter_domains: tuple[str, ...] = request.domains
        if allowed_domains:
            if request.domains:
                for domain in request.domains:
                    if not any(domain_matches(domain, allowed) for allowed in allowed_domains):
                        raise WebSearchProviderError(
                            "url_domain_not_allowed",
                            f"搜索过滤域名 {domain} 不在项目允许访问的域名列表中。",
                        )
            elif len(allowed_domains) <= 5:
                filter_domains = tuple(allowed_domains)

        effective_timeout = self._timeout_sec if timeout_sec is None else timeout_sec
        query_text = _build_query_string(request.query, filter_domains)
        payload = self._fetch_json(
            base,
            {"format": "json", "q": query_text, "engines": self._engines},
            timeout_sec=effective_timeout,
        )
        raw_results = payload.get("results") if isinstance(payload, dict) else None
        unresponsive = payload.get("unresponsive_engines") if isinstance(payload, dict) else None
        if (
            isinstance(raw_results, list)
            and not raw_results
            and isinstance(unresponsive, list)
            and unresponsive
            and self._engines
        ):
            # When every requested engine is suspended/timed out upstream, retry once with instance defaults.
            fallback_payload = self._fetch_json(
                base,
                {"format": "json", "q": query_text},
                timeout_sec=effective_timeout,
            )
            fallback_results = fallback_payload.get("results") if isinstance(fallback_payload, dict) else None
            if isinstance(fallback_results, list):
                raw_results = fallback_results
        if not isinstance(raw_results, list):
            raise WebSearchProviderError("web_search_provider_unavailable", "搜索服务响应缺少 results 列表。")

        hits: list[WebSearchHit] = []
        seen_urls: set[str] = set()
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            raw_url = str(entry.get("url") or "").strip()
            if not raw_url:
                continue
            parts = urlsplit(raw_url)
            if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
                continue
            if parts.username is not None or parts.password is not None:
                continue
            if raw_url in seen_urls:
                continue
            if not _hit_allowed_by_domains(raw_url, allowed_domains):
                continue
            if request.domains and not _hit_allowed_by_domains(raw_url, request.domains):
                continue
            seen_urls.add(raw_url)
            title = str(entry.get("title") or raw_url).strip()
            snippet = str(entry.get("content") or entry.get("snippet") or "").strip()
            hits.append(WebSearchHit(title=title, url=raw_url, snippet=snippet))
            if len(hits) >= request.max_results:
                break
        return tuple(hits)

    def _fetch_json(self, base: str, params: dict[str, str], *, timeout_sec: float) -> dict:
        timeout = httpx.Timeout(timeout_sec, connect=min(5.0, float(timeout_sec)))
        try:
            with httpx.Client(transport=self._transport, timeout=timeout, follow_redirects=False) as client:
                with client.stream(
                    "GET",
                    f"{base}/search",
                    params=params,
                    headers={"Accept": "application/json", "User-Agent": "CloudHelm-WebTool/1.0"},
                ) as resp:
                    if resp.status_code != 200:
                        raise WebSearchProviderError(
                            "web_search_provider_unavailable",
                            f"本机搜索服务返回 HTTP {resp.status_code}，请确认 SearXNG 已开启 JSON 格式并正常运行。",
                        )
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > self._max_bytes:
                            raise WebSearchProviderError(
                                "web_search_provider_unavailable",
                                "搜索服务返回数据超过安全大小上限。",
                            )
                        chunks.append(chunk)
        except WebSearchProviderError:
            raise
        except httpx.TimeoutException:
            raise WebSearchProviderError("web_search_provider_unavailable", "本机搜索服务请求超时。") from None
        except httpx.HTTPError:
            raise WebSearchProviderError("web_search_provider_unavailable", "无法连接到本机搜索服务。") from None

        try:
            parsed = json.loads(b"".join(chunks).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise WebSearchProviderError("web_search_provider_unavailable", "搜索服务返回的不是有效 JSON。") from None
        if not isinstance(parsed, dict):
            raise WebSearchProviderError("web_search_provider_unavailable", "搜索服务响应格式无效。")
        return parsed


def build_default_search_provider(
    environ: Mapping[str, str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver=None,
) -> SearxngSearchProvider | None:
    cfg = load_web_search_config(environ)
    if not cfg.enabled or not cfg.base_url:
        return None
    try:
        return SearxngSearchProvider(
            cfg.base_url,
            engines=cfg.engines,
            transport=transport,
            resolver=resolver,
        )
    except WebSearchProviderError:
        return None
