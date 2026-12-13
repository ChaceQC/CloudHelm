"""Delivery-owned build workflow; accepted requests are not successful builds."""

from dbos import DBOS, WorkflowSerializationFormat

from modules.workflow.version import BUILD_WORKFLOW
from packages.contracts.p1.build_records import BuildRunRecord
from packages.contracts.p1.engineering_commands import EngineeringWorkflowDispatch, build_recovery_workflow_id
from packages.contracts.p1.resource_protocol import canonical_digest

_execute = None
_check = None


def build_recovery_dispatch(record: BuildRunRecord, runner_id: str) -> EngineeringWorkflowDispatch:
    return EngineeringWorkflowDispatch(
        command_id=record.command_id, operation_id=record.operation_id,
        workflow_id=build_recovery_workflow_id(record.operation_id), business_kind="build",
        business_id=record.build_run_id, advance_revision=record.accepted_task_version + 1,
        workflow_name=BUILD_WORKFLOW, recovery_runner_id=runner_id,
        request_digest=canonical_digest({
            "schema_revision": "p1-build-recovery-dispatch-r1", "request_digest": record.request_digest,
            "operation_id": record.operation_id, "runner_id": runner_id,
        }),
    )


@DBOS.step(name="delivery.build.apply.v1", retries_allowed=False)
def _build_step(operation_id: str, recovery_runner_id: str | None = None):
    if _execute is None:
        raise RuntimeError("build_workflow_not_configured")
    if recovery_runner_id is not None:
        if DBOS.workflow_id != build_recovery_workflow_id(operation_id):
            raise RuntimeError("build_recovery_workflow_identity_mismatch")
        return _execute(operation_id, recovery_runner_id=recovery_runner_id)
    return _execute(operation_id)


@DBOS.workflow(name=BUILD_WORKFLOW, serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def build(operation_id: str, recovery_runner_id: str | None = None):
    return (_build_step(operation_id) if recovery_runner_id is None
            else _build_step(operation_id, recovery_runner_id))


@DBOS.step(name="delivery.run_release_check.v1", retries_allowed=False)
def _check_step(command_id: str):
    return _check(command_id)


@DBOS.workflow(name="delivery.release_check.v1", serialization_type=WorkflowSerializationFormat.PORTABLE,
               max_recovery_attempts=3)
def release_check(command_id: str):
    return _check_step(command_id)


def register_build_workflows(execute, check):
    global _execute, _check
    if not callable(execute):
        raise TypeError("build_executor_required")
    _execute = execute
    _check = check
