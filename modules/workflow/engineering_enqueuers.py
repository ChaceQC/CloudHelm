"""Application adapters for the shared transactional DBOS handoff."""

from dbos import EnqueueOptions, WorkflowSerializationFormat
from sqlalchemy import insert

from database.uow import require_transaction
from modules.workflow.engineering import enqueue_engineering
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import (
    APPLICATION_NAME,
    APPLICATION_VERSION,
    SOURCE_VERIFICATION_WORKFLOW,
    queue_for,
)
from packages.contracts.workflow.commands import EngineeringWorkflowDispatch


def source_verification_enqueuer(client):
    """在调用方事务内绑定并入队独立源码验证工作流，复用既有 validation 队列。"""

    def enqueue(uow, operation_id, command_id, business_id, advance_revision, request_digest):
        require_transaction(uow.connection)
        workflow_id = "engineering-" + operation_id
        queue_name = queue_for(SOURCE_VERIFICATION_WORKFLOW)
        uow.connection.execute(insert(workflow_bindings).values(
            workflow_id=workflow_id,
            command_id=command_id,
            business_kind="project",
            business_id=business_id,
            process_type=SOURCE_VERIFICATION_WORKFLOW,
            advance_revision=advance_revision,
            workflow_name=SOURCE_VERIFICATION_WORKFLOW,
            queue_name=queue_name,
            application_name=APPLICATION_NAME,
            application_version=APPLICATION_VERSION,
            request_digest=request_digest,
        ))
        options: EnqueueOptions = {
            "workflow_name": SOURCE_VERIFICATION_WORKFLOW,
            "queue_name": queue_name,
            "workflow_id": workflow_id,
            "workflow_id_reuse_policy": "return-existing",
            "app_version": APPLICATION_VERSION,
            "application_name": APPLICATION_NAME,
            "serialization_type": WorkflowSerializationFormat.PORTABLE,
            "priority": 9,
            "attributes": {"class": "normal"},
        }
        client.enqueue_in_transaction(uow.connection, options, operation_id)
        return workflow_id

    return enqueue


def engineering_enqueuer(client, business_kind):
    if business_kind == "source_verification":
        return source_verification_enqueuer(client)
    names = {"project": "repositories.sync.v1", "workspace": "workspaces.operation.v1",
             "build": "builds.build.v1", "deployment": "delivery.deployment_stage.v1",
             "integration": "integration.merge_queue.v1", "composition": "integration.compose.v1",
             "final_check": "integration.final_check.v1", "release_check": "releases.validate.v1"}
    if business_kind not in names:
        raise ValueError("engineering_workflow_domain_invalid")
    project_scoped = business_kind in {"integration", "composition", "final_check", "release_check"}

    def enqueue(uow, operation_id, command_id, business_id, advance_revision, request_digest):
        return enqueue_engineering(uow.connection, client, EngineeringWorkflowDispatch(
            command_id=command_id, operation_id=operation_id, workflow_id="engineering-" + operation_id,
            business_kind="project" if project_scoped else business_kind,
            business_id=business_id, advance_revision=advance_revision,
            workflow_name=names[business_kind], request_digest=request_digest,
        ))

    return enqueue


def build_enqueuer(client):
    enqueue = engineering_enqueuer(client, "build")

    def enqueue_build(uow, *, operation_id, command_id, build_id, advance_revision, request_digest):
        return enqueue(uow, operation_id, command_id, build_id, advance_revision, request_digest)

    return enqueue_build


def development_environment_enqueuer(client):
    def enqueue(uow, operation_id, command_id, environment_id, advance_revision, request_digest):
        return enqueue_engineering(uow.connection, client, EngineeringWorkflowDispatch(
            command_id=command_id, operation_id=operation_id, workflow_id="engineering-" + operation_id,
            business_kind="workspace", business_id=environment_id, advance_revision=advance_revision,
            workflow_name="workspaces.development_environment.v1", request_digest=request_digest,
        ))

    return enqueue


def preview_environment_enqueuer(client):
    def enqueue(uow, operation_id, command_id, environment_id, advance_revision, request_digest):
        return enqueue_engineering(uow.connection, client, EngineeringWorkflowDispatch(
            command_id=command_id, operation_id=operation_id, workflow_id="engineering-" + operation_id,
            business_kind="workspace", business_id=environment_id, advance_revision=advance_revision,
            workflow_name="workspaces.preview.v1", request_digest=request_digest,
        ))

    return enqueue
