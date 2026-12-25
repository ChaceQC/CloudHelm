"""Internal durable handoffs for the three P1.2 engineering domains."""

from typing import Literal

from pydantic import model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.task_results import TaskCommandResult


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
