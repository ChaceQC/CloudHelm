"""Bounded internal command, event, and workflow handoff contracts for P1.1."""

from __future__ import annotations

from typing import Annotated, Literal

import rfc8785
from pydantic import Field, JsonValue, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope
from packages.contracts.tasks.results import TaskCommandResult

MAX_RESULT_BYTES = 65_536
WorkflowName = Literal[
    "collaboration.task_initial.v1", "collaboration.task_control.v1"
]
AutopilotWorkflowName = Literal["workflow.autopilot.v1"]
HttpResultStatus = Annotated[int, Field(strict=True, ge=200, le=499)]


def validate_public_payload(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Bound UTF-8 JSON; callers still own the public field allowlist."""
    try:
        encoded = rfc8785.dumps(payload)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("public_payload_invalid") from None
    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError("public_payload_too_large")
    return payload


def contract_payload(value: Contract) -> dict[str, JsonValue]:
    """Only a route/domain's fixed, validated public Contract may be persisted."""
    if not isinstance(value, Contract):
        raise TypeError("public_contract_required")
    try:
        payload = value.model_dump(mode="json")
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("public_contract_invalid") from None
    return validate_public_payload(payload)


class PersistedCommand(Contract):
    """Original result, not a new authorization or a new version decision."""

    envelope: CommandEnvelope
    status_code: HttpResultStatus
    result: dict[str, JsonValue]
    audit_session_id: Identifier
    authorization_decision_id: Identifier

    @field_validator("result")
    @classmethod
    def bounded_result(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return validate_public_payload(value)


class WorkflowDispatch(Contract):
    """A Task binding; the actual workflow receives command_id only."""

    command_id: Identifier
    workflow_id: Identifier
    task_id: Identifier
    advance_revision: Revision
    workflow_name: WorkflowName
    request_digest: Digest


class EventEnvelope(Contract):
    event_id: Identifier
    command_id: Identifier
    project_id: Identifier
    aggregate_kind: Identifier
    aggregate_id: Identifier
    aggregate_version: Revision
    event_type: Identifier
    schema_version: Identifier
    payload: dict[str, JsonValue]

    @field_validator("payload")
    @classmethod
    def bounded_payload(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return validate_public_payload(value)


class ProjectTaskResult(Contract):
    task: TaskCommandResult
    input_set_ref: EngineeringRef
    delivery_id: Identifier | None = None

EngineeringWorkflowName = Literal[
    "projects.source_import.v1", "workspaces.operation.v1", "delivery.build.v1",
    "workspaces.development_environment.v1",
    "workspaces.preview.v1",
    "delivery.deployment_stage.v1",
    "integration.merge_queue.v1",
    "integration.compose.v1",
    "integration.final_check.v1",
    "delivery.release_check.v1",
]


def build_recovery_workflow_id(operation_id: str) -> str:
    return "engineering-" + operation_id + "-recovery"


class EngineeringWorkflowDispatch(Contract):
    """DBOS receives identities only; Build recovery also pins the approved executor."""

    command_id: Identifier
    operation_id: Identifier
    workflow_id: Identifier
    business_kind: Literal["project", "workspace", "build", "deployment"]
    business_id: Identifier
    advance_revision: Revision
    workflow_name: EngineeringWorkflowName
    request_digest: Digest
    recovery_runner_id: Identifier | None = None

    @model_validator(mode="after")
    def check_domain(self):
        expected = {
            "projects.source_import.v1": "project",
            "workspaces.operation.v1": "workspace",
            "workspaces.development_environment.v1": "workspace",
            "workspaces.preview.v1": "workspace",
            "delivery.build.v1": "build",
            "delivery.deployment_stage.v1": "deployment",
            "integration.merge_queue.v1": "project",
            "integration.compose.v1": "project",
            "integration.final_check.v1": "project",
            "delivery.release_check.v1": "project",
        }
        if self.business_kind != expected[self.workflow_name]:
            raise ValueError("engineering_workflow_domain_mismatch")
        workflow_id = "engineering-" + self.operation_id
        if self.recovery_runner_id is not None:
            if self.workflow_name != "delivery.build.v1":
                raise ValueError("engineering_workflow_recovery_invalid")
            workflow_id = build_recovery_workflow_id(self.operation_id)
        if self.workflow_id != workflow_id:
            raise ValueError("engineering_workflow_identity_mismatch")
        return self
