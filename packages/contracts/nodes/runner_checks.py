"""独立 Runner 的验收步骤。通道只传检查输入和执行记录，不传镜像或脚本。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.execution.protocol import ReserveResourcesRequest
from packages.contracts.integration.candidates import FixedCandidateRecord
from packages.contracts.integration.verification import FailureDetail, Phase, VerificationCheckResult
from packages.contracts.nodes.runner_channel import RunnerBinding
from packages.contracts.releases.build_records import BuildView
from packages.contracts.releases.compose import ComposeEnvironmentConfig


class NodeCheckStep(Contract):
    binding: RunnerBinding
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    reservation_id: Identifier
    build_operation_id: Identifier
    build_input_digest: Digest
    action: Literal["open", "prepare", "collect", "close", "runtime"]
    phase: Phase | None = None
    candidate_id: Identifier | None = None
    asset_digest: Digest | None = None
    configuration: ComposeEnvironmentConfig | None = None

    @model_validator(mode="after")
    def check_inputs(self):
        if (self.action in {"prepare", "collect"}) != (self.phase is not None):
            raise ValueError("runner_check_phase_mismatch")
        if self.action == "runtime":
            if self.configuration is None or self.candidate_id or self.asset_digest:
                raise ValueError("runner_check_inputs_invalid")
        elif not self.candidate_id or not self.asset_digest or self.configuration is not None:
            raise ValueError("runner_check_inputs_invalid")
        return self

    @property
    def key(self):
        return self.action if self.phase is None else f"{self.action}-{self.phase}"


class NodeCheckJob(Contract):
    step: NodeCheckStep
    resources: ReserveResourcesRequest | None = None
    build: BuildView | None = None
    candidate: FixedCandidateRecord | None = None


class NodeCheckPoll(Contract):
    job: NodeCheckJob | None = None


class NodeReady(Contract):
    origin: str = Field(pattern=r"^http://127\.0\.0\.1:[0-9]{1,5}$")


class NodeSetup(Contract):
    facts_digest: Digest


class NodePhase(Contract):
    phase: Phase
    asset_bundle_digest: Digest
    passed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    failed_check_ids: tuple[Identifier, ...] = Field(max_length=64)
    checks: tuple[VerificationCheckResult, ...] = Field(default=(), max_length=64)
    failure_detail: FailureDetail | None = None
    integrity_errors: tuple[Identifier, ...] = Field(max_length=16)
    exit_code: int | None
    output_digest: Digest | None
    stdout_tail: str | None = Field(default=None, max_length=4096)
    stderr_tail: str | None = Field(default=None, max_length=4096)
    observed_at: UtcTimestamp


class NodeRuntime(Contract):
    step_input_digests: dict[str, Digest]
    archive_digests: dict[str, Digest]
    configuration_digest: Digest
    database_postchecks: tuple[Identifier, ...]
    state: EnvironmentState
    health_started_at: UtcTimestamp
    health_finished_at: UtcTimestamp
    health_samples: Revision


class NodeClosed(Contract):
    stop_sequence: Revision


class NodeFailure(Contract):
    code: Literal["runner_check_failed", "runner_check_unconfirmed"]


class NodeCheckReport(Contract):
    step: NodeCheckStep
    outcome: NodeReady | NodeSetup | NodePhase | NodeClosed | NodeRuntime | NodeFailure

    @model_validator(mode="after")
    def check_result(self):
        kind = {"open": NodeReady, "prepare": NodeSetup, "collect": NodePhase,
                "close": NodeClosed, "runtime": NodeRuntime}[self.step.action]
        if not isinstance(self.outcome, (kind, NodeFailure)):
            raise ValueError("runner_check_result_mismatch")
        if isinstance(self.outcome, NodePhase) and (
                self.outcome.phase != self.step.phase or self.outcome.asset_bundle_digest != self.step.asset_digest):
            raise ValueError("runner_check_phase_mismatch")
        return self
