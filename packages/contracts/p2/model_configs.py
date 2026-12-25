"""Versioned custom model provider configurations, models, and pricing contracts."""

from __future__ import annotations

from decimal import Decimal
import ipaddress
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.identity_contracts import canonical_decimal
from packages.contracts.p2.model_usage import SafeIdentifier

MODEL_CONFIG_SCHEMA_REVISION = "p2-model-config-r2"

ScopeKind = Literal["global", "project"]
ApiProtocol = Literal["openai_responses", "openai_chat_completions", "anthropic_messages"]
AuthMode = Literal["secret_store", "none"]
PricingBasis = Literal["custom", "official_snapshot", "free", "unpriced"]
BudgetCurrency = Literal["USD", "CNY"]
ResponseModelMatch = Literal["exact", "prefix", "any"]
MissingCachePolicy = Literal["strict", "flat_input_rate"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]

KNOWN_SERVICE_TIERS = ("auto", "default", "flex", "priority", "fast", "ultrafast", "scale")

RateAmount = Annotated[
    str,
    Field(pattern=r"^(0|[1-9][0-9]{0,12})(\.[0-9]{1,8})?$", max_length=24),
]
TierMultiplier = Annotated[
    str,
    Field(pattern=r"^(0|[1-9][0-9]{0,6})(\.[0-9]{1,8})?$", max_length=16),
]
ConfigId = Annotated[
    str,
    Field(strict=True, min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$"),
]
DisplayName = Annotated[str, Field(strict=True, min_length=1, max_length=160)]
HeaderName = Annotated[str, Field(strict=True, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9-]+$")]
HeaderValue = Annotated[str, Field(strict=True, min_length=1, max_length=512)]
ServiceTier = Annotated[str, Field(strict=True, min_length=1, max_length=48, pattern=r"^[a-z0-9_-]+$")]


def normalize_pricing_service_tier(value: str | None) -> str | None:
    """Normalize wire service_tier values to pricing keys ('default' -> 'standard')."""
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    return "standard" if normalized == "default" else normalized

_FORBIDDEN_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "upgrade",
    "x-api-key",
    "api-key",
})
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_AWS_IPV6_METADATA = ipaddress.ip_address("fd00:ec2::254")


def is_forbidden_endpoint_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for link-local, cloud metadata, multicast, unspecified, or reserved IPs."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return False
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip == _AWS_IPV6_METADATA:
        return True
    return False


def is_private_or_loopback_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for loopback or private LAN addresses (RFC1918 / ULA)."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private


def normalize_base_url(value: str) -> str:
    raw = value.strip()
    if not raw or len(raw) > 512 or _CONTROL_RE.search(raw) or any(ch.isspace() for ch in raw):
        raise ValueError("model_base_url_invalid")
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("model_base_url_invalid")
    if parts.username is not None or parts.password is not None:
        raise ValueError("model_base_url_credentials_forbidden")
    if parts.query or parts.fragment:
        raise ValueError("model_base_url_query_or_fragment_forbidden")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError("model_base_url_invalid") from exc
    host = parts.hostname.strip().rstrip(".")
    if host.casefold() in {"metadata.google.internal", "metadata.goog"}:
        raise ValueError("model_base_url_forbidden")
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and is_forbidden_endpoint_ip(literal_ip):
        raise ValueError("model_base_url_forbidden")
    return raw.rstrip("/")


def canonical_base_url_for_compare(value: str) -> str:
    """Normalize base_url for equality comparison (case-insensitive scheme/host, default port & trailing slash stripped)."""
    normalized = normalize_base_url(value)
    parts = urlsplit(normalized)
    scheme = parts.scheme.casefold()
    host = (parts.hostname or "").strip().rstrip(".").casefold()
    host_part = f"[{host}]" if ":" in host else host
    port = parts.port
    default_port = 443 if scheme == "https" else 80
    netloc = host_part if (port is None or port == default_port) else f"{host_part}:{port}"
    path = parts.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


class ModelRateTier(Contract):
    """Per-token-unit (default per 1M tokens) rates in the pricing currency."""

    input_rate: RateAmount
    output_rate: RateAmount
    cached_input_rate: RateAmount | None = None
    cache_write_rate: RateAmount | None = None

    @field_validator("input_rate", "output_rate", "cached_input_rate", "cache_write_rate")
    @classmethod
    def normalize_rates(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = canonical_decimal(value)
        if Decimal(normalized) < 0:
            raise ValueError("model_rate_negative")
        return normalized


class CustomModelPricing(Contract):
    """Explicit pricing basis and rate rules for one custom model."""

    basis: PricingBasis = "custom"
    currency: BudgetCurrency = "USD"
    token_unit: int = Field(default=1_000_000, strict=True, ge=1, le=1_000_000_000)
    short: ModelRateTier | None = None
    long_context_threshold_tokens: int | None = Field(default=None, strict=True, ge=1, le=100_000_000)
    long: ModelRateTier | None = None
    missing_cache_policy: MissingCachePolicy = "flat_input_rate"
    service_tier_multipliers: dict[ServiceTier, TierMultiplier] = Field(default_factory=dict, max_length=16)

    @field_validator("service_tier_multipliers")
    @classmethod
    def normalize_service_tier_multipliers(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for raw_tier, raw_mult in value.items():
            tier = normalize_pricing_service_tier(raw_tier)
            if tier is None or tier == "auto":
                raise ValueError("model_pricing_service_tier_invalid")
            normalized = canonical_decimal(raw_mult)
            if Decimal(normalized) <= 0:
                raise ValueError("model_pricing_multiplier_non_positive")
            if tier in cleaned and cleaned[tier] != normalized:
                raise ValueError("model_pricing_service_tier_conflict")
            cleaned[tier] = normalized
        return cleaned

    @model_validator(mode="after")
    def check_pricing_consistency(self):
        if self.basis in {"custom", "official_snapshot"}:
            if self.short is None:
                raise ValueError("model_pricing_short_rates_required")
            if (self.long_context_threshold_tokens is None) != (self.long is None):
                raise ValueError("model_pricing_long_context_pair_required")
        else:
            if (self.short is not None or self.long is not None
                    or self.long_context_threshold_tokens is not None
                    or self.service_tier_multipliers):
                raise ValueError("model_pricing_rates_not_allowed_for_basis")
        return self


class CustomModelSpec(Contract):
    """One selectable model entry under a provider configuration."""

    model_id: SafeIdentifier
    display_name: DisplayName | None = None
    context_window_tokens: int = Field(default=128_000, strict=True, ge=1024, le=100_000_000)
    max_output_tokens: int = Field(default=16_384, strict=True, ge=1, le=1_000_000)
    response_model_match: ResponseModelMatch = "prefix"
    default_reasoning_effort: ReasoningEffort | None = None
    default_service_tier: ServiceTier | None = None
    pricing: CustomModelPricing

    @field_validator("display_name")
    @classmethod
    def check_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("model_display_name_empty")
        return stripped

    @model_validator(mode="after")
    def check_limits(self):
        if self.max_output_tokens > self.context_window_tokens:
            raise ValueError("model_output_exceeds_context_window")
        return self


class ModelRequestOptions(Contract):
    """Bounded non-secret request options for provider compatibility."""

    send_openai_store: bool | None = None
    service_tier: ServiceTier | None = None
    reasoning_effort: ReasoningEffort | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    extra_headers: dict[HeaderName, HeaderValue] = Field(default_factory=dict, max_length=16)

    @field_validator("extra_headers")
    @classmethod
    def check_headers(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        seen_lower: set[str] = set()
        for name, header_val in value.items():
            lower = name.lower()
            if lower in _FORBIDDEN_HEADERS or lower in seen_lower:
                raise ValueError("model_extra_header_forbidden")
            if _CONTROL_RE.search(header_val):
                raise ValueError("model_extra_header_invalid")
            seen_lower.add(lower)
            cleaned[name] = header_val.strip()
        return cleaned


class CreateModelSecretRequest(Contract):
    """Dedicated write-only secret submission; never persisted in command journals."""

    config_id: ConfigId
    api_key: str = Field(strict=True, min_length=1, max_length=4096)

    @field_validator("api_key")
    @classmethod
    def check_api_key(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed or _CONTROL_RE.search(trimmed):
            raise ValueError("model_api_key_invalid")
        return trimmed


class ModelSecretReceipt(Contract):
    """Non-secret metadata returned after storing an encrypted API key version."""

    secret_version_id: Identifier
    scope_kind: ScopeKind
    project_id: Identifier | None
    config_id: ConfigId
    key_hint: Annotated[str, Field(min_length=1, max_length=32)]
    status: Literal["active", "revoked"]
    created_at: UtcTimestamp


class UpsertModelConfigRequest(Contract):
    """Create a new model configuration or append an immutable revision."""

    config_id: ConfigId
    expected_revision: Revision | None = None
    display_name: DisplayName
    api_protocol: ApiProtocol = "openai_chat_completions"
    base_url: str = Field(strict=True, min_length=1, max_length=512)
    auth_mode: AuthMode = "secret_store"
    secret_version_id: Identifier | None = None
    request_options: ModelRequestOptions = Field(default_factory=ModelRequestOptions)
    models: tuple[CustomModelSpec, ...] = Field(min_length=1, max_length=64)
    default_model_name: SafeIdentifier
    enabled: bool = True
    set_as_default: bool = False

    @field_validator("display_name")
    @classmethod
    def trim_display_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("model_display_name_empty")
        return stripped

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @model_validator(mode="after")
    def check_models_and_auth(self):
        ids = [item.model_id for item in self.models]
        if len(set(ids)) != len(ids):
            raise ValueError("model_duplicate_id")
        if self.default_model_name not in ids:
            raise ValueError("model_default_not_in_models")
        if self.auth_mode == "none" and self.secret_version_id is not None:
            raise ValueError("model_secret_not_allowed_for_none_auth")
        return self


class SetDefaultModelConfigRequest(Contract):
    """Set or clear the explicit default model configuration in a scope."""

    config_id: ConfigId | None = None


class DeleteModelConfigRequest(Contract):
    """Soft-delete one model configuration when no active Agent Run references it."""

    expected_revision: Revision | None = None


class ModelConfigView(Contract):
    """Non-secret public projection of one versioned model configuration."""

    config_id: SafeIdentifier
    revision: Revision
    scope_kind: ScopeKind
    project_id: Identifier | None
    display_name: DisplayName
    api_protocol: ApiProtocol
    base_url: str = Field(min_length=1, max_length=512)
    auth_mode: AuthMode
    has_secret: bool
    secret_version_id: Identifier | None
    key_hint: str | None = Field(default=None, max_length=32)
    request_options: ModelRequestOptions
    models: tuple[CustomModelSpec, ...] = Field(min_length=1, max_length=64)
    default_model_name: SafeIdentifier
    price_revision: Annotated[str, Field(min_length=1, max_length=80)]
    enabled: bool
    is_scope_default: bool
    is_effective_default: bool = False
    created_at: UtcTimestamp


class EffectiveModelSelection(Contract):
    """Exact configuration and model selected when none is explicitly passed."""

    config_id: SafeIdentifier
    revision: Revision
    scope_kind: ScopeKind
    project_id: Identifier | None
    model_name: SafeIdentifier
    reason: Literal[
        "project_explicit_default",
        "project_latest_enabled",
        "global_explicit_default",
        "global_latest_enabled",
    ]


class ModelConfigCatalogView(Contract):
    """Global or project-effective catalog of model configurations and presets."""

    schema_revision: Literal["p2-model-config-r2"] = MODEL_CONFIG_SCHEMA_REVISION
    project_id: Identifier | None = None
    can_manage_global: bool
    can_manage_project: bool = False
    secret_store_ready: bool
    project_configs: tuple[ModelConfigView, ...] = Field(default=(), max_length=64)
    global_configs: tuple[ModelConfigView, ...] = Field(default=(), max_length=64)
    effective_default: EffectiveModelSelection | None = None
    official_presets: tuple[CustomModelSpec, ...] = Field(default=(), max_length=32)


class ModelConfigCommandResult(Contract):
    """Command receipt for model configuration create/revision/default updates."""

    command_id: Identifier
    scope_kind: ScopeKind
    project_id: Identifier | None = None
    code: Identifier
    state: Literal["committed", "rejected"]
    config: ModelConfigView | None = None
    default_config_id: ConfigId | None = None


class TestModelConfigRequest(Contract):
    """Read-only connectivity probe for a model provider endpoint; never persisted in command journals."""

    api_protocol: ApiProtocol = "openai_chat_completions"
    base_url: str = Field(strict=True, min_length=1, max_length=512)
    auth_mode: AuthMode = "secret_store"
    api_key: str | None = Field(default=None, strict=True, min_length=1, max_length=4096, repr=False)
    config_id: ConfigId | None = None
    secret_version_id: Identifier | None = None
    model_name: SafeIdentifier | None = None
    request_options: ModelRequestOptions = Field(default_factory=ModelRequestOptions)
    verify_inference: bool = False
    timeout_seconds: int = Field(default=30, strict=True, ge=2, le=60)

    @field_validator("base_url")
    @classmethod
    def check_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @field_validator("api_key")
    @classmethod
    def check_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed or _CONTROL_RE.search(trimmed):
            raise ValueError("model_api_key_invalid")
        return trimmed

    @model_validator(mode="after")
    def check_probe_inputs(self):
        if self.auth_mode == "none" and (self.api_key is not None or self.secret_version_id is not None):
            raise ValueError("model_secret_not_allowed_for_none_auth")
        if self.verify_inference and self.model_name is None:
            raise ValueError("model_test_model_name_required")
        return self


class ModelConfigTestResult(Contract):
    """Sanitized result of a connectivity probe; never echoes credentials or raw supplier headers."""

    ok: bool
    code: Identifier
    http_status: int | None = Field(default=None, strict=True, ge=100, le=599)
    latency_ms: int = Field(strict=True, ge=0)
    api_protocol: ApiProtocol
    model_found: bool | None = None
    discovered_model_count: int | None = Field(default=None, strict=True, ge=0)
    resolved_model: SafeIdentifier | None = None
    observed_service_tier: ServiceTier | None = None
    message: str = Field(min_length=1, max_length=256)
