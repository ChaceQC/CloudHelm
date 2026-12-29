"""Current Hub workflow baseline; independent of release and design versions."""

from typing import Literal

from packages.contracts.workflow.commands import AutopilotWorkflowName, EngineeringWorkflowName, WorkflowName

APPLICATION_NAME = "cloudhelm-hub"
APPLICATION_VERSION = "0.21.0"
DBOS_SDK_VERSION = "3.2.0"
DBOS_SCHEMA = "dbos"
INITIAL_WORKFLOW: WorkflowName = "collaboration.task_initial.v1"
CONTROL_WORKFLOW: WorkflowName = "collaboration.task_control.v1"
AUTOPILOT_WORKFLOW: AutopilotWorkflowName = "workflow.autopilot.v1"
AUTOPILOT_QUEUE = "autopilot"

SOURCE_IMPORT_WORKFLOW: EngineeringWorkflowName = "repositories.sync.v1"
WORKSPACE_WORKFLOW: EngineeringWorkflowName = "workspaces.operation.v1"
DEVELOPMENT_ENVIRONMENT_WORKFLOW: EngineeringWorkflowName = "workspaces.development_environment.v1"
PREVIEW_WORKFLOW: EngineeringWorkflowName = "workspaces.preview.v1"
BUILD_WORKFLOW: EngineeringWorkflowName = "builds.build.v1"
DEPLOYMENT_STAGE_WORKFLOW: EngineeringWorkflowName = "delivery.deployment_stage.v1"
SOURCE_VERIFICATION_WORKFLOW: Literal["releases.source_verification.v1"] = "releases.source_verification.v1"

RegisteredWorkflowName = (
    WorkflowName | EngineeringWorkflowName | AutopilotWorkflowName | Literal["releases.source_verification.v1"]
)

WORKFLOW_QUEUES: dict[RegisteredWorkflowName, str] = {
    INITIAL_WORKFLOW: "orchestration",
    CONTROL_WORKFLOW: "control",
    AUTOPILOT_WORKFLOW: AUTOPILOT_QUEUE,
    SOURCE_IMPORT_WORKFLOW: "engineering",
    WORKSPACE_WORKFLOW: "engineering",
    DEVELOPMENT_ENVIRONMENT_WORKFLOW: "engineering",
    PREVIEW_WORKFLOW: "engineering",
    BUILD_WORKFLOW: "engineering",
    DEPLOYMENT_STAGE_WORKFLOW: "control",
    "integration.merge_queue.v1": "engineering",
    "integration.compose.v1": "engineering",
    "integration.final_check.v1": "validation",
    "releases.validate.v1": "validation",
    SOURCE_VERIFICATION_WORKFLOW: "validation",
}


def queue_for(workflow_name: RegisteredWorkflowName) -> str:
    try:
        return WORKFLOW_QUEUES[workflow_name]
    except KeyError:
        raise ValueError("workflow_not_registered") from None
