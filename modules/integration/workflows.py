"""Integration owns its durable workflow; checkpoints contain only operation IDs."""

from dbos import DBOS, WorkflowSerializationFormat

_execute = None
_compose = None
_check = None


@DBOS.step(name="integration.merge_queue.stage.v1", retries_allowed=False)
def _merge_step(operation_id: str):
    if _execute is None:
        raise RuntimeError("integration_workflow_not_configured")
    return _execute(operation_id)


@DBOS.workflow(name="integration.merge_queue.v1", serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def merge_queue_stage(operation_id: str):
    return _merge_step(operation_id)


@DBOS.step(name="integration.compose.stage.v1", retries_allowed=False)
def _compose_step(operation_id: str):
    if _compose is None:
        raise RuntimeError("composition_workflow_not_configured")
    return _compose(operation_id)


@DBOS.workflow(name="integration.compose.v1", serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def compose(operation_id: str):
    return _compose_step(operation_id)


@DBOS.step(name="integration.run_final_check.v1", retries_allowed=False)
def _check_step(command_id: str):
    return _check(command_id)


@DBOS.workflow(name="integration.final_check.v1", serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def final_check(command_id: str):
    return _check_step(command_id)


def register_merge_workflows(execute, check, execute_composition):
    global _execute, _check, _compose
    _execute, _check, _compose = execute, check, execute_composition
