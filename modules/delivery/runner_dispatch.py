"""Hand-off rows for an independent Runner; callers own the transaction and the authority.

The Hub worker offers, stops and closes a dispatch. Its executor channel records
what the authenticated Runner reports. No function here registers a build fact.
"""

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from database.uow import require_transaction
from modules.delivery.errors import BuildBoundaryError
from modules.delivery.runner_tables import build_runner_dispatches, build_runner_inspections
from packages.contracts.nodes.runner_channel import (
    RunnerBuildAcceptance,
    RunnerBuildInspection,
    RunnerBuildRef,
    RunnerBuildStop,
    RunnerBuildSubmission,
)

MAX_INSPECTIONS = 64
dispatches, inspections = build_runner_dispatches, build_runner_inspections


def read_dispatch(connection, operation_id, *, for_update=False):
    require_transaction(connection)
    statement = select(dispatches).where(dispatches.c.operation_id == operation_id)
    return connection.execute(statement.with_for_update() if for_update else statement).mappings().one_or_none()


def dispatch_submission(row) -> RunnerBuildSubmission:
    return RunnerBuildSubmission.model_validate(row["submission_json"])


def node_executor(connection, build):
    """构建关闭以后也用原派发的制品去向，不能按当前 Worker 配置改选。"""
    row = read_dispatch(connection, build.record.operation_id)
    if row is None:
        if build.content is not None and build.content.archive_store_id is not None:
            raise BuildBoundaryError("runner_dispatch_not_found")
        return None
    submission = dispatch_submission(row)
    executor = submission.resources.resources.identity
    observation = build.execution.observation if build.execution else None
    if (submission.record != build.record or row["executor_instance_id"] != executor.executor_instance_id
            or build.content is None or build.content.archive_store_id != submission.archive_store_id
            or observation is None or observation.executor_instance_id != executor.executor_instance_id
            or observation.executor_generation != executor.resource_generation):
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    return executor if submission.artifact_destination == "node" else None


def offer_dispatch(connection, submission: RunnerBuildSubmission):
    """Persist the hand-off once; the same Operation with other content is refused."""
    require_transaction(connection)
    operation_id = submission.record.operation_id
    connection.execute(insert(dispatches).values(
        operation_id=operation_id, executor_instance_id=submission.resources.resources.identity.executor_instance_id,
        submission_json=submission.model_dump(mode="json")).on_conflict_do_nothing())
    row = read_dispatch(connection, operation_id, for_update=True)
    if dispatch_submission(row) != submission:
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    return row


def _bound(connection, reference: RunnerBuildRef):
    """Lock the dispatch a Runner message refers to and check the original identity."""
    row = read_dispatch(connection, reference.operation_id, for_update=True)
    if row is None:
        raise BuildBoundaryError("runner_dispatch_not_found", status_code=404)
    submission = dispatch_submission(row)
    record, identity = submission.record, submission.resources.resources.identity
    if (row["executor_instance_id"] != reference.binding.executor_instance_id
            or identity.resource_generation != reference.binding.resource_generation
            or (record.request_digest, record.build_input_digest)
            != (reference.request_digest, reference.build_input_digest)):
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    return row, submission


def require_open_dispatch(connection, reference: RunnerBuildRef):
    """Before a new side effect: the hand-off is open and no stop was requested."""
    row, submission = _bound(connection, reference)
    if row["state"] != "open" or row["stop_json"] is not None:
        raise BuildBoundaryError("runner_gate_closed")
    return row, submission


def request_dispatch_stop(connection, stop: RunnerBuildStop) -> RunnerBuildStop:
    """Record the first stop request; later requests read the original back."""
    row = read_dispatch(connection, stop.operation_id, for_update=True)
    if row is None:
        raise BuildBoundaryError("runner_dispatch_not_found", status_code=404)
    submission = dispatch_submission(row)
    if (stop.request_digest != submission.record.request_digest
            or stop.executor_generation != submission.resources.resources.identity.resource_generation):
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    if row["stop_json"] is not None:
        return RunnerBuildStop.model_validate(row["stop_json"])
    connection.execute(update(dispatches).where(dispatches.c.operation_id == stop.operation_id).values(
        stop_json=stop.model_dump(mode="json")))
    return stop


def record_acceptance(connection, acceptance: RunnerBuildAcceptance) -> None:
    """The Runner's durable local acceptance, kept once and compared on redelivery."""
    row, submission = _bound(connection, acceptance)
    resources = submission.resources.resources
    if (acceptance.identity != resources.identity
            or acceptance.resource_request_digest != resources.request_digest):
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    if row["acceptance_json"] is not None:
        if RunnerBuildAcceptance.model_validate(row["acceptance_json"]) != acceptance:
            raise BuildBoundaryError("runner_dispatch_identity_conflict")
        return
    connection.execute(update(dispatches).where(dispatches.c.operation_id == acceptance.operation_id).values(
        acceptance_json=acceptance.model_dump(mode="json")))


def read_acceptance(row) -> RunnerBuildAcceptance | None:
    return None if row["acceptance_json"] is None else RunnerBuildAcceptance.model_validate(row["acceptance_json"])


def latest_inspection(connection, operation_id) -> RunnerBuildInspection | None:
    require_transaction(connection)
    value = connection.scalar(select(inspections.c.value_json).where(
        inspections.c.operation_id == operation_id).order_by(inspections.c.position.desc()).limit(1))
    return None if value is None else RunnerBuildInspection.model_validate(value)


def append_inspection(connection, inspection: RunnerBuildInspection) -> bool:
    """Append a changed read-back of the original attempt; an equal one is not repeated."""
    row, submission = _bound(connection, inspection)
    observation = inspection.observation
    has_artifacts = observation is not None and bool(observation.artifacts)
    if has_artifacts and not submission.record.fixed_inputs.definition.matches_services(observation.artifacts):
        raise BuildBoundaryError("runner_artifact_rejected")
    needs_node_records = submission.artifact_destination == "node" and has_artifacts
    if (bool(inspection.node_artifacts) != needs_node_records
            or needs_node_records and inspection.archive_store_id != submission.archive_store_id):
        raise BuildBoundaryError("runner_artifact_rejected")
    if inspection.node_artifacts:
        acceptance = read_acceptance(row)
        if acceptance is None or acceptance.accepted_at is None or acceptance.accepted_at != inspection.accepted_at:
            raise BuildBoundaryError("runner_dispatch_identity_conflict")
    if latest_inspection(connection, inspection.operation_id) == inspection:
        return False
    count = connection.scalar(select(func.count()).select_from(inspections).where(
        inspections.c.operation_id == inspection.operation_id))
    if row["state"] != "open" or count >= MAX_INSPECTIONS:
        raise BuildBoundaryError("runner_inspection_scope_exceeded")
    connection.execute(insert(inspections).values(
        operation_id=inspection.operation_id, value_json=inspection.model_dump(mode="json")))
    return True


def close_dispatch(connection, operation_id) -> None:
    require_transaction(connection)
    connection.execute(update(dispatches).where(dispatches.c.operation_id == operation_id).values(state="closed"))


def poll_dispatches(connection, executor_instance_id, known_operation_ids):
    """Oldest unseen open submission, stop requests, and which known Operations are closed."""
    require_transaction(connection)
    known = tuple(known_operation_ids)
    unseen = select(dispatches.c.submission_json).where(
        dispatches.c.executor_instance_id == executor_instance_id, dispatches.c.state == "open",
        dispatches.c.operation_id.not_in(known),
    ).order_by(dispatches.c.created_at, dispatches.c.operation_id).limit(1)
    submission = connection.scalar(unseen)
    stops = connection.scalars(select(dispatches.c.stop_json).where(
        dispatches.c.executor_instance_id == executor_instance_id, dispatches.c.state == "open",
        dispatches.c.stop_json.is_not(None),
    ).order_by(dispatches.c.created_at, dispatches.c.operation_id).limit(64)).all()
    closed = connection.scalars(select(dispatches.c.operation_id).where(
        dispatches.c.executor_instance_id == executor_instance_id, dispatches.c.state == "closed",
        dispatches.c.operation_id.in_(known),
    ).order_by(dispatches.c.operation_id)).all() if known else []
    return (None if submission is None else RunnerBuildSubmission.model_validate(submission),
            tuple(RunnerBuildStop.model_validate(value) for value in stops), tuple(closed))
