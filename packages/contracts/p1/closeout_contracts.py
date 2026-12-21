"""Finite pre-runtime closeout facts; these records never claim deployment success."""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.resource_contracts import ResourceVector


ArchiveCloseoutScope = Literal["first_install_before_runtime", "upgrade_before_runtime"]


def archive_closeout_scope(plan) -> ArchiveCloseoutScope | None:
    """Hub 与节点只允许清理同一类归档计划。"""
    from modules.delivery.release_recipe import delivery_digest

    state = plan.expected_state
    archive = plan.step_inputs.get("artifact_prepare", {})
    if (state.unregistered_resources or plan.expected_state_digest != delivery_digest(state)
            or plan.steps[0].step_id != "artifact_prepare" or plan.steps[0].kind != "artifact_prepare"
            or archive.get("delivery_mode") not in ("archive", "ghcr")
            or archive.get("total_writable_disk_limit_bytes") != plan.configuration.resources.disk_bytes):
        return None
    if state.environment_revision == 0:
        if not (state.release_id or state.config_revision_id or state.services or state.database_revision):
            return "first_install_before_runtime"
    elif (state.release_id and state.config_revision_id and state.database_revision
            and set(state.services) == {"postgres", "backend", "frontend"}
            and all(service.state == "running" for service in state.services.values())):
        return "upgrade_before_runtime"
    return None


class RemoteCloseoutReceipt(Contract):
    schema_revision: Literal["p1-archive-closeout-r2"] = "p1-archive-closeout-r2"
    scope: ArchiveCloseoutScope
    operation_id: Identifier
    plan_digest: Digest
    binding_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    executor_instance: Identifier
    generation: Revision
    environment_revision: Revision
    fence_digest: Digest
    ledger_facts_digest: Digest
    physical_evidence_digest: Digest
    retained_state_digest: Digest | None
    stopped_before_migration: StrictBool = False
    closed_grant_ids: tuple[Identifier, ...] = Field(default=(), max_length=64)
    started_step_ids: tuple[Identifier, ...] = Field(default=(), max_length=16)
    retained_resources: ResourceVector
    old_start_paths_closed: Literal[True] = True
    processes_stopped: StrictBool
    runtime_objects_absent: StrictBool
    observed_at: UtcTimestamp

    @model_validator(mode="after")
    def supported_scope(self):
        retained = self.retained_resources
        first_install = self.scope == "first_install_before_runtime"
        if (retained.cpu_millicores or retained.memory_mib or retained.pids or retained.disk_bytes <= 0
                or self.processes_stopped != first_install or self.runtime_objects_absent != first_install
                or (self.retained_state_digest is None) != first_install
                or (not first_install and not self.stopped_before_migration
                    and (self.started_step_ids != ("artifact_prepare",) or not self.closed_grant_ids))
                or self.started_step_ids not in ((), ("artifact_prepare",), ("artifact_prepare", "runtime_input_check"))
                or ("runtime_input_check" in self.started_step_ids and not self.stopped_before_migration)
                or len(set(self.started_step_ids)) != len(self.started_step_ids)
                or len(set(self.closed_grant_ids)) != len(self.closed_grant_ids)):
            raise ValueError("remote_closeout_scope_invalid")
        return self


class DeploymentCloseout(Contract):
    operation_id: Identifier
    plan_id: Identifier
    plan_digest: Digest
    binding_id: Identifier
    target_id: Identifier
    installation_id: Identifier
    receipt_digest: Digest
    retained_resources: ResourceVector
    environment_revision: Revision
    closed_by_user_id: Identifier
    closed_at: UtcTimestamp
    status: Literal["closed_retained"] = "closed_retained"
