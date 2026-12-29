"""Internal, source-bound records consumed by Task; never public write requests."""

import hashlib
from typing import Annotated, Literal

import rfc8785
from pydantic import AfterValidator, Field, StrictBool, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import (
    EngineeringRef,
    EvidenceRecord,
    InputSet,
    UtcTimestamp,
    expect_kind,
)
from packages.contracts.identity.auth import Principal

DEFAULT_PROTECTED_GLOBS: tuple[str, ...] = (
    ".git/**",
    "**/.git/**",
    "**/.env",
    "**/.env.*",
    "*.pem",
    "*.key",
    ".lfsconfig",
)

_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", *(f"{kind}{n}" for kind in ("com", "lpt") for n in range(1, 10))}
_FORBIDDEN_GLOB_SEGMENTS = frozenset({".git", ".gitmodules", ".lfsconfig"})


def _validate_glob_syntax(value: str) -> str:
    """校验相对仓库根目录的 POSIX glob 或精确路径语法。"""
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > 1024
        or value.startswith("/")
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or any(char in value for char in '<>"|:')
    ):
        raise ValueError("writable_glob_invalid")
    parts = value.split("/")
    if len(parts) > 32:
        raise ValueError("writable_glob_invalid")
    for part in parts:
        if (
            part in {"", ".", ".."}
            or (part != "**" and "**" in part)
            or part.endswith((".", " "))
            or len(part.encode("utf-8")) > 255
        ):
            raise ValueError("writable_glob_invalid")
        if not any(ch in part for ch in "*?["):
            if part.split(".", 1)[0].casefold() in _WINDOWS_DEVICES:
                raise ValueError("writable_glob_invalid")
    return value


def validate_writable_glob(value: str) -> str:
    """校验允许写入的相对路径或 POSIX glob，拒绝 .git/.gitmodules/.lfsconfig。"""
    _validate_glob_syntax(value)
    for part in value.split("/"):
        if part.casefold() in _FORBIDDEN_GLOB_SEGMENTS:
            raise ValueError("writable_glob_invalid")
    return value


WritableGlob = Annotated[str, AfterValidator(validate_writable_glob)]
ProtectedGlob = Annotated[str, AfterValidator(_validate_glob_syntax)]


class TaskFactSource(Contract):
    project_id: Identifier
    source_id: Identifier
    producer_domain: Literal["projects", "identity", "integration", "execution", "agent-runtime", "collaboration"]
    authority: Identifier
    principal: Principal
    purpose: Literal["product", "protocol_validation"]
    method_ref: EngineeringRef
    executor_ids: tuple[Identifier, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def check_method(self):
        expect_kind(self.method_ref, "method", "acceptance_assets")
        if self.producer_domain == "execution" and not self.executor_ids:
            raise ValueError("execution_source_scope_required")
        return self


class RequirementMetadata(Contract):
    record_kind: Literal["requirement"] = "requirement"
    statement: str = Field(min_length=1, max_length=4096)


BUILD_VERIFIED_CHECK_ID = "build.verified"
CODE_MERGED_CHECK_ID = "code.merged"
CANDIDATE_FROZEN_CHECK_ID = "candidate.frozen"


class AcceptanceMetadata(Contract):
    record_kind: Literal["acceptance_assets"] = "acceptance_assets"
    required_check_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    method_ref: EngineeringRef
    acceptance_mode: Literal["none", "commands", "http_checks"] = "none"

    @model_validator(mode="after")
    def check_checks(self):
        expect_kind(self.method_ref, "method", "acceptance_assets")
        if len(set(self.required_check_ids)) != len(self.required_check_ids):
            raise ValueError("duplicate_required_check")
        return self


class SourceMetadata(Contract):
    record_kind: Literal["source"] = "source"
    commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class MethodMetadata(Contract):
    record_kind: Literal["method"] = "method"
    description: str = Field(min_length=1, max_length=512)


class EnvironmentMetadata(Contract):
    record_kind: Literal["environment"] = "environment"
    description: str = Field(min_length=1, max_length=512)
    support_scope: tuple[Identifier, ...] = Field(min_length=1, max_length=32)


WEB_READ_CAPABILITY = "web.read"


class ResourcePolicyMetadata(Contract):
    record_kind: Literal["resource_policy"] = "resource_policy"
    resource_scope_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    allowed_capabilities: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    task_mode: Literal["read_only", "develop"] = "develop"
    writable_globs: tuple[WritableGlob, ...] = Field(default=("**/*",), max_length=128)
    protected_globs: tuple[ProtectedGlob, ...] = Field(default=DEFAULT_PROTECTED_GLOBS, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def default_read_only_globs(cls, data):
        if isinstance(data, dict) and data.get("task_mode") == "read_only" and "writable_globs" not in data:
            return {**data, "writable_globs": ()}
        return data

    @model_validator(mode="after")
    def check_task_mode(self):
        if self.task_mode == "read_only" and self.writable_globs:
            raise ValueError("read_only_task_forbids_writable_globs")
        return self

    @property
    def project_paths(self) -> tuple[str, ...]:
        """Return the explicitly declared writable globs for this task."""
        return self.writable_globs


class HumanPolicyMetadata(Contract):
    record_kind: Literal["human_policy"] = "human_policy"
    is_completion_gate: StrictBool
    skip_allowed: StrictBool


class InputSetMetadata(Contract):
    record_kind: Literal["input_set"] = "input_set"
    input_set: InputSet


class CandidateMetadata(Contract):
    record_kind: Literal["candidate"] = "candidate"
    source_ref: EngineeringRef
    input_set_ref: EngineeringRef

    @model_validator(mode="after")
    def check_refs(self):
        expect_kind(self.source_ref, "source")
        expect_kind(self.input_set_ref, "input_set")
        return self


class OperationIntentMetadata(Contract):
    record_kind: Literal["operation"] = "operation"
    owner_kind: Literal["task", "shared", "independent"]
    owner_id: Identifier
    request_digest: Digest
    attempt_id: Identifier
    step_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    executor_id: Identifier
    executor_generation: Revision
    input_set_ref: EngineeringRef

    @model_validator(mode="after")
    def check_input(self):
        expect_kind(self.input_set_ref, "input_set")
        if len(set(self.step_ids)) != len(self.step_ids):
            raise ValueError("duplicate_operation_step")
        return self


class EvidenceMetadata(Contract):
    record_kind: Literal["evidence"] = "evidence"
    evidence: EvidenceRecord
    role: Literal["verification", "work_item_acceptance", "operation_closure", "human_test", "work_item_dependency"]
    check_ids: tuple[Identifier, ...] = Field(default=(), max_length=64)
    acceptance_assets_ref: EngineeringRef | None = None
    work_item_id: Identifier | None = None
    work_item_revision: Revision | None = None
    fact_digest: Digest | None = None

    @model_validator(mode="after")
    def check_scope(self):
        if len(set(self.check_ids)) != len(self.check_ids):
            raise ValueError("duplicate_evidence_check")
        if self.role in {"verification", "work_item_acceptance"}:
            if self.acceptance_assets_ref is None or not self.check_ids:
                raise ValueError("acceptance_evidence_scope_required")
            expect_kind(self.acceptance_assets_ref, "acceptance_assets")
            expect_kind(self.evidence.subject_ref, "candidate")
        elif self.role == "work_item_dependency":
            expect_kind(self.evidence.subject_ref, "contract", "candidate", "artifact", "input_set", "environment")
            if self.check_ids or self.acceptance_assets_ref is not None or self.fact_digest is not None:
                raise ValueError("work_item_dependency_evidence_scope_forbidden")
        work_item_fields = self.work_item_id is not None and self.work_item_revision is not None
        if (self.role == "work_item_acceptance") != work_item_fields:
            raise ValueError("work_item_evidence_binding_required")
        if self.role != "work_item_acceptance" and (self.work_item_id is not None or self.work_item_revision is not None):
            raise ValueError("work_item_evidence_binding_forbidden")
        if self.role == "operation_closure" and self.fact_digest is None:
            raise ValueError("operation_fact_digest_required")
        return self


class HumanConclusionMetadata(Contract):
    record_kind: Literal["human_conclusion"] = "human_conclusion"
    session_id: Identifier
    policy_ref: EngineeringRef
    input_set_ref: EngineeringRef
    conclusion: Literal["passed", "changes_requested", "skipped"]
    concluded_by: Principal
    concluded_at_utc: UtcTimestamp
    evidence_ref: EngineeringRef
    authorization_decision_id: Identifier
    skip_reason: Identifier | None = None

    @model_validator(mode="after")
    def check_human(self):
        expect_kind(self.policy_ref, "policy")
        expect_kind(self.input_set_ref, "input_set")
        expect_kind(self.evidence_ref, "evidence")
        if self.concluded_by.kind != "human":
            raise ValueError("human_conclusion_requires_human")
        if (self.conclusion == "skipped") != (self.skip_reason is not None):
            raise ValueError("human_skip_reason_required_only_for_skip")
        return self


class RunHistoryMetadata(Contract):
    record_kind: Literal["run_history"] = "run_history"
    run_id: Identifier
    run_revision: Revision
    request_boundary_id: Identifier


ReferenceMetadata = Annotated[
    RequirementMetadata | AcceptanceMetadata | SourceMetadata | MethodMetadata | EnvironmentMetadata | ResourcePolicyMetadata
    | HumanPolicyMetadata | InputSetMetadata | CandidateMetadata | OperationIntentMetadata | EvidenceMetadata
    | HumanConclusionMetadata | RunHistoryMetadata,
    Field(discriminator="record_kind"),
]


def operation_scope_digest(
    operation_ref: EngineeringRef, attempt_id: str, step_ids: tuple[str, ...],
    executor_id: str, executor_generation: int, input_set_ref: EngineeringRef,
) -> str:
    value = {
        "profile": "task-operation-scope-r1", "operation_ref": operation_ref.model_dump(mode="json"),
        "attempt_id": attempt_id, "step_ids": step_ids, "executor_id": executor_id,
        "executor_generation": executor_generation, "input_set_ref": input_set_ref.model_dump(mode="json"),
    }
    return "sha256:" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()


class RegisteredReference(Contract):
    project_id: Identifier
    registration_id: Identifier
    source_id: Identifier
    source_record_id: Identifier
    reference: EngineeringRef
    metadata: ReferenceMetadata
    observed_at_utc: UtcTimestamp

    @model_validator(mode="after")
    def check_binding(self):
        kind = self.metadata.record_kind
        expected = {
            "resource_policy": "policy", "human_policy": "policy",
            "human_conclusion": "evidence", "run_history": "history",
        }.get(kind, kind)
        expect_kind(self.reference, expected)
        if self.reference.digest is None:
            raise ValueError("registered_content_digest_required")
        if kind == "source" and self.reference.revision != self.metadata.commit:
            raise ValueError("registered_source_commit_mismatch")
        if kind == "input_set" and self.reference.object_id != self.metadata.input_set.input_set_id:
            raise ValueError("registered_input_set_mismatch")
        if kind == "evidence" and self.reference.object_id != self.metadata.evidence.evidence_id:
            raise ValueError("registered_evidence_identity_mismatch")
        return self


class OperationObservation(Contract):
    """An immutable producer receipt, not the lifecycle of the physical operation."""

    observation_id: Identifier
    project_id: Identifier
    task_id: Identifier
    source_id: Identifier
    source_record_id: Identifier
    operation_ref: EngineeringRef
    attempt_id: Identifier
    step_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    executor_id: Identifier
    executor_generation: Revision
    control_revision: Revision
    input_set_ref: EngineeringRef
    resulting_input_set_ref: EngineeringRef
    effect_scope_digest: Digest
    closure: Literal["closed_unstarted", "ended_reconciled", "safely_stopped", "running", "stop_requested", "unknown"]
    evidence_ref: EngineeringRef
    effects_recorded: StrictBool = False
    supersedes_observation_ids: tuple[Identifier, ...] = Field(default=(), max_length=128)
    reconciliation_evidence_ref: EngineeringRef | None = None
    observed_at_utc: UtcTimestamp

    @model_validator(mode="after")
    def check_references(self):
        expect_kind(self.operation_ref, "operation")
        expect_kind(self.input_set_ref, "input_set")
        expect_kind(self.resulting_input_set_ref, "input_set")
        expect_kind(self.evidence_ref, "evidence")
        if len(set(self.step_ids)) != len(self.step_ids):
            raise ValueError("duplicate_operation_step")
        if len(set(self.supersedes_observation_ids)) != len(self.supersedes_observation_ids):
            raise ValueError("duplicate_observation_supersession")
        if self.observation_id in self.supersedes_observation_ids:
            raise ValueError("self_supersession_forbidden")
        if bool(self.supersedes_observation_ids) != (self.reconciliation_evidence_ref is not None):
            raise ValueError("explicit_reconciliation_evidence_required")
        if self.reconciliation_evidence_ref is not None:
            expect_kind(self.reconciliation_evidence_ref, "evidence")
        expected = operation_scope_digest(self.operation_ref, self.attempt_id, self.step_ids,
                                          self.executor_id, self.executor_generation, self.input_set_ref)
        if self.effect_scope_digest != expected:
            raise ValueError("operation_scope_digest_mismatch")
        return self


def operation_assertion_digest(receipt: OperationObservation) -> str:
    """Bind the physical assertion without a circular digest through its proof refs."""
    value = receipt.model_dump(mode="json", exclude={"evidence_ref", "reconciliation_evidence_ref"})
    return "sha256:" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()
