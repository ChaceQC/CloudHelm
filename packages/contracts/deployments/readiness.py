"""Read-only checks for a deployment plan awaiting human approval."""

from typing import Literal

from pydantic import Field, StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.releases.build_requests import BuildArtifactRole


class DeploymentCheck(Contract):
    kind: Literal["https", "archive", "resources", "configuration", "callback", "plan"]
    code: Identifier
    passed: StrictBool
    detail: str = Field(min_length=1, max_length=640)
    role: BuildArtifactRole | None = None


class DeploymentReadiness(Contract):
    plan_id: Identifier
    plan_digest: Digest
    checked_at: UtcTimestamp
    ready: StrictBool
    checks: tuple[DeploymentCheck, ...] = Field(min_length=1, max_length=16)
