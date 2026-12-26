"""Independent development Runner channel (runner/v1), an executor-only protocol.

The messages reuse the original build Operation, its resource reservation and
artifact identities. They are exchanged with an authenticated Runner on another
host, never through the human Hub API, and carry no deployment authority.
"""

from collections.abc import Callable, Mapping
from typing import Literal, Self

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    ExecutorReceipt,
    PoolRegistration,
    ReserveResourcesRequest,
    RunnerRegistration,
    STORAGE_BACKEND,
    engineering_group_id,
    storage_operation_id,
)
from packages.contracts.execution.resources import AllocationIdentity, ResourceAllocation
from packages.contracts.releases.artifacts import ARTIFACT_CONTENT_SCHEMA, ArtifactContent, ArtifactStorageId
from packages.contracts.releases.build_records import (
    BuildArtifactRecord,
    BuildExecutionObservation,
    BuildRunRecord,
    build_artifact_record,
)
from packages.contracts.workspaces.git import WorkspaceFile, WorkspaceManifest, content_digest, manifest_bytes

PROTOCOL = "runner-channel-r3"
MAX_MESSAGE_BYTES = 131072
MAX_SOURCE_HEADER_BYTES = 8 * 1024**2
EXECUTOR_HEADER = "X-CloudHelm-Executor"
GENERATION_HEADER = "X-CloudHelm-Generation"


class RunnerBinding(Contract):
    """Named by every message; the credential alone never selects an executor."""

    protocol_revision: Literal[PROTOCOL] = PROTOCOL
    executor_instance_id: Identifier
    resource_generation: Revision


class RunnerEnrollment(Contract):
    pool: PoolRegistration
    runners: tuple[RunnerRegistration, ...] = Field(min_length=1, max_length=64)


class RunnerBuildSubmission(Contract):
    """The original BuildRun with the two reservations the Hub already admitted."""

    protocol_revision: Literal[PROTOCOL] = PROTOCOL
    record: BuildRunRecord
    artifact_destination: Literal["hub", "node"] = "hub"
    archive_store_id: Identifier | None = None
    resources: ReserveResourcesRequest
    storage_owner: ReserveResourcesRequest

    @model_validator(mode="after")
    def check_binding(self) -> Self:
        if (self.artifact_destination == "node") != (self.archive_store_id is not None):
            raise ValueError("runner_archive_store_binding_mismatch")
        group, owner = self.resources.resources.identity, self.storage_owner.resources.identity
        if (self.resources.backend != DEVELOPMENT_BACKEND or self.storage_owner.backend != STORAGE_BACKEND
                or group.operation_id != self.record.operation_id
                or self.resources.operation_request_digest != self.record.request_digest
                or group.resource_group_id != engineering_group_id(group.operation_id)
                or owner.operation_id != storage_operation_id(owner.reservation_id)
                or owner.resource_group_id != engineering_group_id(owner.operation_id)
                or owner.reservation_id == group.reservation_id
                or (owner.host_resource_pool_id, owner.hub_incarnation, owner.resource_generation)
                != (group.host_resource_pool_id, group.hub_incarnation, group.resource_generation)):
            raise ValueError("runner_submission_binding_mismatch")
        return self


class RunnerBuildStop(Contract):
    operation_id: Identifier
    request_digest: Digest
    executor_generation: Revision
    requested_at: UtcTimestamp


class RunnerPoll(Contract):
    binding: RunnerBinding
    known_operation_ids: tuple[Identifier, ...] = Field(default=(), max_length=64)


class RunnerPollResult(Contract):
    """At most one unseen submission; stops and closures refer to original Operations."""

    submission: RunnerBuildSubmission | None = None
    stops: tuple[RunnerBuildStop, ...] = Field(default=(), max_length=64)
    closed_operation_ids: tuple[Identifier, ...] = Field(default=(), max_length=64)


class RunnerBuildRef(Contract):
    binding: RunnerBinding
    operation_id: Identifier
    request_digest: Digest
    build_input_digest: Digest


class RunnerBuildAcceptance(RunnerBuildRef):
    """The Runner's durable journal entry, reported after it was written locally."""

    identity: AllocationIdentity
    resource_request_digest: Digest
    process_binding: Identifier
    accepted_at: UtcTimestamp | None
    preaccept_stop_at: UtcTimestamp | None = None

    @model_validator(mode="after")
    def check_admission(self) -> Self:
        identity = self.identity
        if ((self.accepted_at is None) == (self.preaccept_stop_at is None)
                or identity.operation_id != self.operation_id
                or identity.executor_instance_id != self.binding.executor_instance_id
                or identity.resource_generation != self.binding.resource_generation):
            raise ValueError("runner_acceptance_binding_mismatch")
        return self


class RunnerBuildInspection(RunnerBuildRef):
    """Read-back of the original attempt; an absent observation is not a stop proof."""

    accepted_at: UtcTimestamp | None
    stop_requested_at: UtcTimestamp | None = None
    observation: BuildExecutionObservation | None = None
    predecessor: BuildExecutionObservation | None = None
    resource_receipt: ExecutorReceipt | None = None
    archive_store_id: Identifier | None = None
    node_artifacts: tuple[BuildArtifactRecord, ...] = Field(default=(), max_length=16)
    node_contents: tuple[ArtifactContent, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def check_observations(self) -> Self:
        for value in (self.observation, self.predecessor):
            if value is not None and (
                    (value.operation_id, value.request_digest, value.build_input_digest)
                    != (self.operation_id, self.request_digest, self.build_input_digest)
                    or value.executor_instance_id != self.binding.executor_instance_id
                    or value.executor_generation != self.binding.resource_generation):
                raise ValueError("runner_inspection_binding_mismatch")
        receipt = self.resource_receipt
        if receipt is not None and (receipt.identity.operation_id != self.operation_id
                                    or receipt.identity.executor_instance_id != self.binding.executor_instance_id):
            raise ValueError("runner_inspection_binding_mismatch")
        if self.predecessor is not None and self.observation is None:
            raise ValueError("runner_inspection_binding_mismatch")
        if bool(self.node_artifacts) != (self.archive_store_id is not None):
            raise ValueError("runner_archive_store_binding_mismatch")
        if self.node_artifacts and (
                self.observation is None or not self.observation.matches_artifacts(self.node_artifacts)
                or any(item.content_ref.revision != ARTIFACT_CONTENT_SCHEMA for item in self.node_artifacts)):
            raise ValueError("runner_artifact_identity_mismatch")
        if self.node_contents:
            if not self.node_artifacts or self.archive_store_id is None:
                raise ValueError("runner_archive_store_binding_mismatch")
            by_storage = {item.storage_id: item for item in self.node_contents}
            if len(by_storage) != len(self.node_contents):
                raise ValueError("runner_artifact_identity_mismatch")
            if set(by_storage) != {item.storage_id for item in self.node_artifacts}:
                raise ValueError("runner_artifact_identity_mismatch")
            if any(
                build_artifact_record(item.role, by_storage[item.storage_id]) != item
                for item in self.node_artifacts
            ):
                raise ValueError("runner_artifact_identity_mismatch")
        return self


class RunnerReservationRef(Contract):
    binding: RunnerBinding
    reservation_id: Identifier


class RunnerReceiptReport(Contract):
    binding: RunnerBinding
    receipt: ExecutorReceipt

    @model_validator(mode="after")
    def check_executor(self) -> Self:
        if self.receipt.identity.executor_instance_id != self.binding.executor_instance_id:
            raise ValueError("runner_receipt_binding_mismatch")
        return self


class RunnerReceiptResult(Contract):
    allocation: ResourceAllocation


class RunnerGateResult(Contract):
    status: Literal["open"] = "open"


class RunnerAcceptanceResult(Contract):
    status: Literal["recorded"] = "recorded"


class RunnerInspectionResult(Contract):
    status: Literal["received", "registered"]


class RunnerArtifactRef(Contract):
    binding: RunnerBinding
    operation_id: Identifier
    storage_id: ArtifactStorageId


class RunnerArtifactStatus(Contract):
    storage_id: ArtifactStorageId
    present: bool


def source_frame(files: tuple[WorkspaceFile, ...], contents: Mapping[str, bytes]) -> bytes:
    """Hub side: the canonical manifest, then every file in manifest order."""
    header = manifest_bytes(files)
    ordered = WorkspaceManifest.model_validate_json(header).files
    if len(header) > MAX_SOURCE_HEADER_BYTES or set(contents) != {item.path for item in ordered}:
        raise ValueError("runner_source_manifest_mismatch")
    for item in ordered:
        data = contents[item.path]
        if type(data) is not bytes or len(data) != item.size_bytes or content_digest(data) != item.content_digest:
            raise ValueError("runner_source_content_mismatch")
    return len(header).to_bytes(8, "big") + header + b"".join(contents[item.path] for item in ordered)


def read_source_frame(read: Callable[[int], bytes], manifest_digest: str) -> dict[str, bytes]:
    """Runner side: accept only bytes matching the manifest fixed in the BuildRun."""

    def exactly(count: int) -> bytes:
        data = bytearray()
        while len(data) < count:
            block = read(count - len(data))
            if not block:
                raise ValueError("runner_source_incomplete")
            data.extend(block)
        return bytes(data)

    size = int.from_bytes(exactly(8), "big")
    if not 0 < size <= MAX_SOURCE_HEADER_BYTES:
        raise ValueError("runner_source_header_invalid")
    header = exactly(size)
    if content_digest(header) != manifest_digest:
        raise ValueError("runner_source_manifest_mismatch")
    manifest = WorkspaceManifest.model_validate_json(header)
    if manifest_bytes(manifest.files) != header:
        raise ValueError("runner_source_manifest_mismatch")
    contents = {}
    for item in manifest.files:
        data = exactly(item.size_bytes)
        if content_digest(data) != item.content_digest:
            raise ValueError("runner_source_content_mismatch")
        contents[item.path] = data
    if read(1):
        raise ValueError("runner_source_trailing_bytes")
    return contents
