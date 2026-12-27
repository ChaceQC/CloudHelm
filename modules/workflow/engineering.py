"""Atomically hand an engineering intent to DBOS in its application's UoW."""

from dbos import DBOSClient, EnqueueOptions, WorkflowSerializationFormat
from sqlalchemy import insert, select
from sqlalchemy.engine import Connection

from database.uow import require_transaction
from modules.workflow.hooks import call_hook
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, queue_for
from packages.contracts.workflow.commands import EngineeringWorkflowDispatch


def _binding(dispatch: EngineeringWorkflowDispatch) -> dict:
    return dict(
        workflow_id=dispatch.workflow_id, command_id=dispatch.command_id,
        business_kind=dispatch.business_kind, business_id=dispatch.business_id,
        process_type=dispatch.workflow_name, advance_revision=dispatch.advance_revision,
        workflow_name=dispatch.workflow_name, queue_name=queue_for(dispatch.workflow_name),
        application_name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
        request_digest=dispatch.request_digest,
    )


def engineering_binding_matches(connection: Connection, dispatch: EngineeringWorkflowDispatch) -> bool:
    require_transaction(connection)
    row = connection.execute(select(workflow_bindings).where(
        workflow_bindings.c.workflow_id == dispatch.workflow_id,
    )).mappings().one_or_none()
    return row is not None and all(row[key] == value for key, value in _binding(dispatch).items())


def enqueue_engineering(
    connection: Connection, client: DBOSClient, dispatch: EngineeringWorkflowDispatch,
) -> str:
    """No independent commit or executor call; any failure rolls back the intent."""
    require_transaction(connection)
    binding = _binding(dispatch)
    connection.execute(insert(workflow_bindings).values(**binding))
    options: EnqueueOptions = {
        "workflow_name": dispatch.workflow_name, "queue_name": binding["queue_name"],
        "workflow_id": dispatch.workflow_id, "workflow_id_reuse_policy": "return-existing",
        "app_version": APPLICATION_VERSION, "application_name": APPLICATION_NAME,
        "serialization_type": WorkflowSerializationFormat.PORTABLE,
    }
    inputs = (dispatch.operation_id,)
    if binding["queue_name"] in ("engineering", "validation"):
        urgent = dispatch.recovery_runner_id is None and bool(call_hook(
            "operations.prioritize_engineering",
            connection,
            client,
            dispatch,
            binding["queue_name"],
            default=False,
        ))
        options["priority"] = 1 if urgent else 9
        options["attributes"] = {"class": "emergency" if urgent else "normal"}
    if dispatch.recovery_runner_id is not None:
        options["workflow_id_reuse_policy"] = "reject"
        inputs += (dispatch.recovery_runner_id,)
    client.enqueue_in_transaction(connection, options, *inputs)
    return dispatch.workflow_id
