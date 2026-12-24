"""Contracts for Hub-side read-only web search and page fetch tools."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def validate_public_domain(raw: str) -> str:
    """Validate and normalize a public domain name for web filtering."""
    value = raw.strip().casefold()
    if value.startswith("*."):
        value = value[2:]
    value = value.strip(".")
    if not value or len(value) > 253 or not _DOMAIN_RE.fullmatch(value):
        raise ValueError("web_domain_invalid")
    if value == "localhost" or value.endswith(".localhost") or value.endswith(".local"):
        raise ValueError("web_domain_invalid")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("web_domain_invalid")


class WebSearchRequest(Contract):
    """Search public technical documentation and web pages via the Hub's SearXNG instance."""

    query: str = Field(strict=True, min_length=1, max_length=256)
    max_results: int = Field(default=5, strict=True, ge=1, le=8)
    domains: tuple[str, ...] = Field(default=(), max_length=5)

    @field_validator("query")
    @classmethod
    def check_query(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed or _CONTROL_RE.search(trimmed):
            raise ValueError("web_search_query_invalid")
        return trimmed

    @field_validator("domains")
    @classmethod
    def check_domains(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for item in value:
            domain = validate_public_domain(item)
            if domain not in normalized:
                normalized.append(domain)
        return tuple(normalized)


class WebFetchRequest(Contract):
    """Fetch a public HTTP/HTTPS page and extract readable text."""

    url: str = Field(strict=True, min_length=1, max_length=2048)
    max_chars: int = Field(default=12000, strict=True, ge=500, le=24000)

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed or len(trimmed) > 2048 or _CONTROL_RE.search(trimmed) or any(ch.isspace() for ch in trimmed):
            raise ValueError("web_fetch_url_invalid")
        parts = urlsplit(trimmed)
        if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
            raise ValueError("web_fetch_url_invalid")
        if parts.username is not None or parts.password is not None:
            raise ValueError("web_fetch_url_credentials_forbidden")
        try:
            port = parts.port
        except ValueError:
            raise ValueError("web_fetch_url_invalid") from None
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("web_fetch_url_invalid")
        return trimmed


class WebSearchHit(Contract):
    title: str
    url: str
    snippet: str


class WebFetchResult(Contract):
    url: str
    final_url: str
    status_code: int = Field(strict=True, ge=100, le=599)
    content_type: str
    truncated: bool
    text: str


WEB_TOOL_SCHEMAS = {
    "web.search": WebSearchRequest,
    "web.fetch": WebFetchRequest,
}
WEB_TOOL_ACTIONS = frozenset(WEB_TOOL_SCHEMAS)
