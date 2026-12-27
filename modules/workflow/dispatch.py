"""Bind and enqueue in the caller's SQLAlchemy transaction through public DBOS."""

from dbos import DBOSClient, EnqueueOptions, WorkflowSerializationFormat
from sqlalchemy import insert
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, queue_for
from packages.contracts.workflow.commands import WorkflowDispatch


def insert_workflow_binding_in_uow(
    connection: Connection,
    *,
    workflow_id: str,
    command_id: str,
    business_kind: str,
    business_id: str,
    process_type: str,
    advance_revision: int,
    workflow_name: str,
    queue_name: str,
    application_name: str = APPLICATION_NAME,
    application_version: str = APPLICATION_VERSION,
    request_digest: str,
) -> None:
    """在调用方事务内写入业务对象与工作流实例的绑定记录。"""
    require_transaction(connection)
    connection.execute(insert(workflow_bindings).values(
        workflow_id=workflow_id,
        command_id=command_id,
        business_kind=business_kind,
        business_id=business_id,
        process_type=process_type,
        advance_revision=advance_revision,
        workflow_name=workflow_name,
        queue_name=queue_name,
        application_name=application_name,
        application_version=application_version,
        request_digest=request_digest,
    ))


def bind_and_enqueue(
    connection: Connection, client: DBOSClient, dispatch: WorkflowDispatch
) -> str:
    """No wait or commit; SDK/SQL failures roll back with every domain write."""
    require_transaction(connection)
    queue_name = queue_for(dispatch.workflow_name)
    insert_workflow_binding_in_uow(
        connection,
        workflow_id=dispatch.workflow_id,
        command_id=dispatch.command_id,
        business_kind="task",
        business_id=dispatch.task_id,
        process_type=dispatch.workflow_name,
        advance_revision=dispatch.advance_revision,
        workflow_name=dispatch.workflow_name,
        queue_name=queue_name,
        request_digest=dispatch.request_digest,
    )
    options: EnqueueOptions = {
        "workflow_name": dispatch.workflow_name,
        "queue_name": queue_name,
        "workflow_id": dispatch.workflow_id,
        "workflow_id_reuse_policy": "return-existing",
        "app_version": APPLICATION_VERSION,
        "application_name": APPLICATION_NAME,
        "serialization_type": WorkflowSerializationFormat.PORTABLE,
    }
    client.enqueue_in_transaction(connection, options, dispatch.command_id)
    return dispatch.workflow_id
