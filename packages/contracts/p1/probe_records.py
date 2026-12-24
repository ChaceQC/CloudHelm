"""按环境与探针键登记的多探针策略、试跑与只读观测契约。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.drift import DriftRecord
from packages.contracts.p1.probes import ProbeResult, ProbeSettings, ProbeSource

TRIAL_SECONDS = 120


class ProbePolicyRevision(Contract):
    command_id: Identifier
    policy_id: Identifier
    probe_key: Identifier = "default"
    revision: Revision
    settings: ProbeSettings
    created_at: UtcTimestamp


class ProbeTrial(Contract):
    command_id: Identifier
    trial_id: Identifier
    probe_key: Identifier = "default"
    settings: ProbeSettings
    created_at: UtcTimestamp
    result: ProbeResult | None = None
    expired: bool = False


class ProbeJob(Contract):
    binding_id: Identifier
    probe_key: Identifier = "default"
    plan_id: Identifier | None = None
    policy_id: Identifier | None = None
    trial_id: Identifier | None = None
    sequence: Revision = Field(ge=1)
    settings: ProbeSettings

    @model_validator(mode="after")
    def one_source(self):
        if (self.policy_id is None) == (self.trial_id is None):
            raise ValueError("probe_job_identity_invalid")
        if self.probe_key != self.settings.probe_key:
            raise ValueError("probe_job_key_mismatch")
        return self


class ProbeReport(Contract):
    job: ProbeJob
    observed_at: UtcTimestamp
    result: ProbeResult


class ObservedState(Contract):
    policy_id: Identifier
    sequence: Revision
    executor_instance: Identifier | None
    generation: Revision | None
    observed_at: UtcTimestamp
    received_at: UtcTimestamp
    result: ProbeResult


class ProbeEntry(Contract):
    probe_key: Identifier = "default"
    source: ProbeSource
    available: bool
    policy: ProbePolicyRevision | None
    trial: ProbeTrial | None
    latest: ObservedState | None
    last_success_at: UtcTimestamp | None
    coverage: Literal["current", "stale", "missing"]


class ProbeOverview(Contract):
    can_manage: bool
    entries: tuple[ProbeEntry, ...]
    drift: DriftRecord | None
