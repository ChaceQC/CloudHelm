"""Resolve fixed candidate facts inside an authorized, caller-owned transaction."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.integration.merge_builds import read_current_integration_snapshot
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.build_records import BuildFixedInputs
from packages.contracts.p1.workspace_git import CandidateSnapshot, RegisteredGitSource


@dataclass(frozen=True, slots=True)
class IntegrationCandidateReadBinding:
    entry_id: str
    attempt_id: str


@dataclass(frozen=True, slots=True)
class CandidateReadSpec:
    snapshot: CandidateSnapshot
    git_source: RegisteredGitSource
    source_input_set_ref: EngineeringRef
    build_input_set_id: str
    build_input_set_digest: str
    integration: IntegrationCandidateReadBinding | None = None


def read_current_candidate_spec(
    connection: Connection, task: Mapping[str, Any], inputs: BuildFixedInputs,
) -> CandidateReadSpec:
    """Resolve source identity only; the Gateway authorizes and supplies its Run's inputs."""
    require_transaction(connection)
    snapshot = inputs.candidate
    attempt, entry = read_current_integration_snapshot(connection, task, snapshot)
    if entry.source_input_set_ref != inputs.source_input_set_ref:
        raise TaskBoundaryError("candidate_read_binding_mismatch")
    return CandidateReadSpec(
        snapshot=snapshot, git_source=entry.source, source_input_set_ref=inputs.source_input_set_ref,
        build_input_set_id=inputs.input_set.input_set_id, build_input_set_digest=inputs.input_set.set_digest,
        integration=IntegrationCandidateReadBinding(entry.entry_id, attempt.attempt_id),
    )
