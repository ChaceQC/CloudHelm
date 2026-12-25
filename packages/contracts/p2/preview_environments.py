"""Public preview lifecycle commands carry identities, never secret plaintext or target addresses."""

from typing import Annotated, Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.preview_contracts import ClientRouteName
from packages.contracts.p1.project_descriptor import PreviewMode, ProjectPreviewEntry, ServiceKey
from packages.contracts.p2.human_tests import HumanTestVerificationMode, HumanTestVersionGuard
from packages.contracts.p2.previews import PreviewEntryEndpoint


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


class HumanTestOption(Contract):
    candidate_id: Identifier
    label: str
    test_config_ref: EngineeringRef
    dataset_ref: EngineeringRef
    verification_mode: HumanTestVerificationMode
    preview_mode: PreviewMode
    entry_service: ServiceKey | None = None
    health_path: str = "/"
    docs_path: str | None = None
    entries: tuple[ProjectPreviewEntry, ...] = Field(default=(), max_length=8)
    verification_report_ref: EngineeringRef | None = None
    build_operation_id: Identifier | None = None
    artifact_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=64)


class AvailableTester(Contract):
    user_id: Identifier
    display_name: Annotated[str, Field(min_length=1, max_length=160)]


class HumanTestOptions(Contract):
    candidates: tuple[HumanTestOption, ...] = Field(default=(), max_length=128)
    tester_id: Identifier | None
    available_testers: tuple[AvailableTester, ...] = Field(default=(), max_length=128)
    unavailable_reason: Identifier | None = None
    skip_allowed: bool = False
