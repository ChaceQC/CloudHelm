"""预览环境实例与授权记录；票据与会话凭据只停留在瞬时内存。"""

import re
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp, expect_kind
from packages.contracts.integration.human_tests import HumanTestVersionGuard
from packages.contracts.projects.descriptor import ServiceKey, check_preview_path
from packages.contracts.sandboxes.preview_policy import (
    ClientRouteName,
    PreviewBinding,
    PreviewClientRoute,
    PreviewProxyIdentity,
    PreviewRevocation,
)

_DNS_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


def is_local_dev_host(hostname: str) -> bool:
    lowered = hostname.lower()
    return lowered == "localhost" or lowered.endswith(".localhost") or lowered == "127.0.0.1"


def normalize_preview_origin(value: str) -> tuple[str, str, int | None]:
    """校验预览入口 Origin：支持 HTTPS（可带自定义端口）与本机回环 HTTP（仅 localhost/*.localhost/127.0.0.1）。"""
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("preview_origin_invalid")
    hostname = parsed.hostname.lower()
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("preview_origin_invalid") from None
    expected_netloc = hostname if port is None else f"{hostname}:{port}"
    if value != f"{parsed.scheme}://{expected_netloc}":
        raise ValueError("preview_origin_invalid")
    if parsed.scheme == "http":
        if not is_local_dev_host(hostname):
            raise ValueError("preview_https_origin_required")
        if hostname == "127.0.0.1" or hostname == "localhost":
            return parsed.scheme, hostname, port
        if _DNS_HOST_RE.fullmatch(hostname) is None:
            raise ValueError("preview_dns_name_required")
        return parsed.scheme, hostname, port
    # https 模式
    if _DNS_HOST_RE.fullmatch(hostname) is None:
        raise ValueError("preview_dns_name_required")
    try:
        ip_address(hostname)
    except ValueError:
        return parsed.scheme, hostname, port
    raise ValueError("preview_dns_name_required")


def _origin(value: str) -> str:
    scheme, host, port = normalize_preview_origin(value)
    return f"{scheme}://{host}" if port is None else f"{scheme}://{host}:{port}"


class PreviewUpstream(Contract):
    """Runner 登记的容器上游地址，绝不由用户访问请求提供。"""

    service: ServiceKey
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(strict=True, ge=1, le=65535)
    scheme: Literal["http"] = "http"

    @model_validator(mode="after")
    def check_mapping(self):
        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", self.host) is None:
            raise ValueError("preview_upstream_host_invalid")
        return self


class PreviewEntryEndpoint(Contract):
    """单个可访问的预览入口（支持单环境暴露前端、API 文档等多个入口）。"""

    name: ServiceKey
    service: ServiceKey
    port: int = Field(strict=True, ge=1, le=65535)
    mode: Literal["web_http", "api_http"] = "web_http"
    entry_origin: str = Field(min_length=1, max_length=512)
    health_path: str = Field(default="/", min_length=1, max_length=256)
    docs_path: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator("entry_origin")
    @classmethod
    def check_entry_origin(cls, value: str) -> str:
        return _origin(value)

    @field_validator("health_path", "docs_path")
    @classmethod
    def check_paths(cls, value: str | None) -> str | None:
        return None if value is None else check_preview_path(value)

    @model_validator(mode="after")
    def check_mode(self):
        if self.mode == "web_http" and self.docs_path is not None:
            raise ValueError("preview_docs_path_api_only")
        return self


class PreviewEnvironmentRecord(Contract):
    environment_id: Identifier
    project_id: Identifier
    task_id: Identifier
    purpose: Literal["development", "candidate", "human_test"]
    revision: Revision
    actual_revision: str | None = Field(default=None, min_length=1, max_length=256)
    environment_ref: EngineeringRef
    policy_ref: EngineeringRef
    expires_at: UtcTimestamp
    state: Literal["preparing", "ready", "stopping", "stopped", "failed"]
    resource_reservation_id: Identifier | None = None
    entry_origin: str | None = Field(default=None, max_length=512)
    management_origin: str | None = Field(default=None, max_length=512)
    client_route: PreviewClientRoute | None = None
    required_proxies: tuple[PreviewProxyIdentity, ...] = Field(default=(), max_length=32)
    upstreams: tuple[PreviewUpstream, ...] = Field(default=(), max_length=16)
    entries: tuple[PreviewEntryEndpoint, ...] = Field(default=(), max_length=8)
    preview_mode: Literal["web_http", "api_http"]
    entry_service: ServiceKey
    health_path: str = Field(default="/", min_length=1, max_length=256)
    docs_path: str | None = Field(default=None, min_length=1, max_length=256)
    workspace_id: Identifier | None = None
    candidate_id: Identifier | None = None
    candidate_ref: EngineeringRef | None = None
    input_set_ref: EngineeringRef | None = None
    artifact_ref: EngineeringRef | None = None
    human_test_session_id: Identifier | None = None
    test_round: Revision | None = None

    @field_validator("health_path", "docs_path")
    @classmethod
    def check_paths(cls, value: str | None) -> str | None:
        return None if value is None else check_preview_path(value)

    def all_entries(self) -> tuple[PreviewEntryEndpoint, ...]:
        if self.entries:
            return self.entries
        if self.entry_origin is None:
            return ()
        port = next((item.port for item in self.upstreams if item.service == self.entry_service), 80)
        return (
            PreviewEntryEndpoint(
                name=self.entry_service,
                service=self.entry_service,
                port=port,
                mode=self.preview_mode,
                entry_origin=self.entry_origin,
                health_path=self.health_path,
                docs_path=self.docs_path,
            ),
        )

    def entry_for_origin(self, origin: str) -> PreviewEntryEndpoint | None:
        for entry in self.all_entries():
            if entry.entry_origin == origin:
                return entry
        return None

    @model_validator(mode="after")
    def check_binding(self):
        expect_kind(self.environment_ref, "environment")
        expect_kind(self.policy_ref, "policy")
        fixed = (self.candidate_id, self.candidate_ref, self.input_set_ref, self.artifact_ref)
        if self.purpose == "development":
            if self.workspace_id is None or any(item is not None for item in fixed):
                raise ValueError("preview_development_binding_invalid")
        elif self.workspace_id is not None or any(item is None for item in fixed):
            raise ValueError("preview_candidate_binding_invalid")
        for ref, kind in ((self.candidate_ref, "candidate"), (self.input_set_ref, "input_set"),
                          (self.artifact_ref, "artifact")):
            if ref is not None:
                expect_kind(ref, kind)
        if self.purpose == "human_test":
            if self.human_test_session_id is None or self.test_round != 1:
                raise ValueError("preview_human_round_invalid")
        elif self.human_test_session_id is not None or self.test_round is not None:
            raise ValueError("preview_human_round_invalid")
        if self.entry_origin is not None and self.management_origin is not None:
            if _origin(self.entry_origin) == _origin(self.management_origin):
                raise ValueError("preview_management_host_must_differ")
        elif self.entry_origin is not None:
            _origin(self.entry_origin)
        elif self.management_origin is not None:
            _origin(self.management_origin)
        if (len(set(self.required_proxies)) != len(self.required_proxies)
                or len({(item.service, item.port) for item in self.upstreams}) != len(self.upstreams)
                or len({item.name for item in self.entries}) != len(self.entries)
                or len({item.entry_origin for item in self.entries}) != len(self.entries)):
            raise ValueError("preview_mapping_invalid")
        if self.state == "ready" and (not self.actual_revision or not self.resource_reservation_id
                                      or not self.entry_origin or not self.management_origin
                                      or self.client_route is None or not self.required_proxies or not self.upstreams):
            raise ValueError("preview_ready_descriptor_incomplete")
        if self.preview_mode == "web_http" and self.docs_path is not None:
            raise ValueError("preview_docs_path_api_only")
        if self.state == "ready":
            upstream_services = {item.service for item in self.upstreams}
            if self.entry_service not in upstream_services:
                raise ValueError("preview_entry_service_missing")
            for entry in self.entries:
                if entry.service not in upstream_services:
                    raise ValueError("preview_entry_service_missing")
                if self.management_origin is not None and entry.entry_origin == _origin(self.management_origin):
                    raise ValueError("preview_management_host_must_differ")
        return self


class PreviewAccessRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    expected_environment_revision: Revision
    expires_at: UtcTimestamp


class PreviewLocalClosure(Contract):
    proxy: PreviewProxyIdentity
    denied_at: UtcTimestamp
    closed_at: UtcTimestamp
    client_connections: int = Field(strict=True, ge=0)
    upstream_connections: int = Field(strict=True, ge=0)
    transport_receipt_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_order(self):
        if self.closed_at < self.denied_at:
            raise ValueError("preview_closure_order_invalid")
        return self


class PreviewAuthorizationRecord(Contract):
    command_id: Identifier
    environment_id: Identifier
    environment_revision: Revision
    binding: PreviewBinding
    control_revision: Revision
    input_validity_revision: Revision
    issued_at: UtcTimestamp
    expires_at: UtcTimestamp
    ticket_expires_at: UtcTimestamp
    required_proxies: tuple[PreviewProxyIdentity, ...] = Field(min_length=1, max_length=32)
    ticket_state: Literal["unused", "consumed"] = "unused"
    redemption_id: Identifier | None = None
    session_id: Identifier | None = None
    state: Literal["active", "revoking", "revoked"] = "active"
    revocation: PreviewRevocation | None = None
    local_closures: tuple[PreviewLocalClosure, ...] = Field(default=(), max_length=64)
    revocation_started_boottime_ns: int | None = Field(default=None, strict=True, ge=0)


@dataclass(frozen=True, slots=True)
class PreviewIssueResult:
    authorization: PreviewAuthorizationRecord
    ticket: SecretStr | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class PreviewRedeemResult:
    authorization: PreviewAuthorizationRecord
    session_id: str
    cookie: SecretStr = field(repr=False)


@dataclass(frozen=True, slots=True)
class PreviewAuthenticated:
    authorization: PreviewAuthorizationRecord
    environment: PreviewEnvironmentRecord


class StartCandidatePreviewRequest(HumanTestVersionGuard):
    candidate_id: Identifier
    binding_id: Identifier | None = None
    parameters: dict[str, str] = Field(default_factory=dict, max_length=64)
    memory_mib: int | None = Field(default=None, strict=True, ge=64, le=4096)


class AttachDevelopmentPreviewRequest(HumanTestVersionGuard):
    prepare_operation_id: Identifier


class PreviewEnvironmentControlRequest(HumanTestVersionGuard):
    expected_environment_revision: Revision


class PreviewEnvironmentView(Contract):
    environment_id: Identifier
    purpose: str
    state: str
    actual_revision: str | None = None
    resource_reservation_id: Identifier | None = None
    expires_at: str
    reason: str | None = None
    revocation_status: str | None = None
    my_authorization_id: Identifier | None = None
    my_access: Literal["pending_redemption", "redeemed", "expired", "revoking"] | None = None
    management_start_url: str | None = None
    entry_origin: str | None = None
    entries: tuple[PreviewEntryEndpoint, ...] = Field(default=(), max_length=8)
    client_route: ClientRouteName | None = None
    preview_mode: Literal["web_http", "api_http"]
    entry_service: ServiceKey
    health_path: str = "/"
    docs_path: str | None = None


class PreviewEnvironmentResult(Contract):
    command_id: Identifier
    environment: PreviewEnvironmentView


class PreviewRevocationResult(Contract):
    command_id: Identifier
    authorization_id: Identifier
    state: Literal["revoking", "revoked"]
