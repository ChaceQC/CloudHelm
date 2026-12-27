"""Hub side of runner/v1: authenticate, check current eligibility, keep what the Runner reports.

Resource receipts are reconciled into the Hub ledger here, as the local root
controller does. Build facts are only retained; the worker registers them.
"""

from contextlib import ExitStack, contextmanager

from database.uow import UnitOfWork
from modules.common.errors import ArtifactContentError
from modules.common.errors import TaskBoundaryError
from modules.builds.commands import resolve_build_operation_in_uow
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import read_build_execution
from modules.builds.runner_dispatch import (
    append_inspection, dispatch_submission, poll_dispatches, read_dispatch, record_acceptance, require_open_dispatch,
)
from modules.runner_gateway.application import ResourceApplication
from modules.execution.reservations import read_reservation
from modules.execution.dispatch import ResourceDispatcher
from modules.common.errors import ResourceError
from modules.execution.operation_index import read_operation
from modules.runner_gateway.runner_auth import (
    RegisteredRunner,
    RunnerChannelError,
    authenticate_runner,
    read_enrollment,
)
from modules.runner_gateway.runner_check_dispatch import check_authority, poll_check, record_report
from modules.common.errors import IdentityError
from packages.contracts.nodes.runner_channel import (
    RunnerAcceptanceResult,
    RunnerArtifactStatus,
    RunnerEnrollment,
    RunnerGateResult,
    RunnerInspectionResult,
    RunnerPollResult,
    RunnerReceiptResult,
)

_REFUSALS = (ValueError, IdentityError, ResourceError)


def _closed():
    return RunnerChannelError("runner_gate_closed")


def _reservation(uow, reservation_id, registration):
    try:
        row = read_reservation(uow, reservation_id)
    except ValueError:
        raise RunnerChannelError("runner_dispatch_not_found", status_code=404) from None
    if row["executor_instance_id"] != registration.executor_instance_id:
        raise RunnerChannelError("runner_dispatch_identity_conflict")
    return row


def _dispatch(uow, operation_id, binding, *, need_open=False, hub_artifact=False):
    """The hand-off a stream or status request names, bound to the speaking executor."""
    row = read_dispatch(uow.connection, operation_id)
    if row is None:
        raise RunnerChannelError("runner_dispatch_not_found", status_code=404)
    submission = dispatch_submission(row)
    if (row["executor_instance_id"] != binding.executor_instance_id
            or submission.resources.resources.identity.resource_generation != binding.resource_generation):
        raise RunnerChannelError("runner_dispatch_identity_conflict")
    if hub_artifact and submission.artifact_destination != "hub":
        raise RunnerChannelError("runner_artifact_rejected")
    if need_open and row["state"] != "open":
        raise _closed()
    return row, submission


def _current_build(uow, submission):
    """The fixed BuildRun is still the one current authority allows to progress."""
    try:
        current = resolve_build_operation_in_uow(uow, submission.record.operation_id)
    except (IdentityError, TaskBoundaryError):
        raise _closed() from None
    if current != submission.record:
        raise _closed()


class RunnerChannelApplication:
    def __init__(self, engine, *, spool=None, autopilot_client=None):
        self.engine, self.spool = engine, spool
        self.autopilot_client = autopilot_client
        self.resources = ResourceApplication(engine, engine)
        self.resources.autopilot_client = autopilot_client

    def _storage(self):
        if self.spool is None:
            raise RunnerChannelError("runner_channel_unavailable", status_code=503)
        return self.spool

    def hello(self, token, binding) -> RunnerEnrollment:
        with UnitOfWork(self.engine) as uow:
            credential, _ = authenticate_runner(uow, token, binding)
            pool, runners = read_enrollment(uow, credential)
            return RunnerEnrollment(pool=pool, runners=runners)

    def poll(self, token, request) -> RunnerPollResult:
        with UnitOfWork(self.engine) as uow:
            _, registration = authenticate_runner(uow, token, request.binding)
            submission, stops, closed = poll_dispatches(
                uow.connection, registration.executor_instance_id, request.known_operation_ids)
            return RunnerPollResult(submission=submission, stops=stops, closed_operation_ids=closed)

    def gate(self, token, reference) -> RunnerGateResult:
        """Resource start gate; a build group additionally needs its open hand-off."""
        with UnitOfWork(self.engine) as uow:
            _, registration = authenticate_runner(uow, token, reference.binding)
            reservation = _reservation(uow, reference.reservation_id, registration)
            dispatch = read_dispatch(uow.connection, reservation["operation_id"])
            if dispatch is not None:
                if (dispatch["state"] != "open" or dispatch["stop_json"] is not None
                        or dispatch["executor_instance_id"] != registration.executor_instance_id):
                    raise _closed()
                _current_build(uow, dispatch_submission(dispatch))
            else:
                operation = read_operation(uow.connection, reservation["operation_id"])
                if operation["kind"] in {"final_check", "release_check"}:
                    check_authority(uow, reference)
                elif operation["kind"] == "build":
                    raise _closed()
        try:
            # Its own short transaction: the caller holds the executor's host lock meanwhile.
            self.resources.check_start(reference.reservation_id, initial_launch=True)
        except _REFUSALS:
            raise _closed() from None
        return RunnerGateResult()

    def next_check(self, token, binding):
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, binding)
            return poll_check(uow.connection, binding)

    def check_gate(self, token, reference):
        try:
            with UnitOfWork(self.engine) as uow:
                _, registration = authenticate_runner(uow, token, reference.binding)
                _reservation(uow, reference.reservation_id, registration)
                check_authority(uow, reference)
            self.resources.check_start(reference.reservation_id)
        except RunnerChannelError:
            raise
        except (*_REFUSALS, TaskBoundaryError):
            raise _closed() from None
        return RunnerGateResult()

    def check_report(self, token, report):
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, report.step.binding)
            record_report(uow.connection, report)
        return RunnerAcceptanceResult()

    def receipt(self, token, report) -> RunnerReceiptResult:
        reservation_id = report.receipt.identity.reservation_id
        with UnitOfWork(self.engine) as uow:
            _, registration = authenticate_runner(uow, token, report.binding)
            _reservation(uow, reservation_id, registration)
        dispatcher = ResourceDispatcher(
            self.resources, RegisteredRunner(registration), autopilot_client=self.autopilot_client,
        )
        try:
            allocation = dispatcher.reconcile(reservation_id, receipt=report.receipt)
        except ValueError:
            raise RunnerChannelError("runner_dispatch_identity_conflict") from None
        return RunnerReceiptResult(allocation=allocation)

    def build_gate(self, token, reference) -> RunnerGateResult:
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, reference.binding)
            _, submission = require_open_dispatch(uow.connection, reference)
            _current_build(uow, submission)
        return RunnerGateResult()

    def accept(self, token, acceptance) -> RunnerAcceptanceResult:
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, acceptance.binding)
            record_acceptance(uow.connection, acceptance)
        return RunnerAcceptanceResult()

    def inspect(self, token, inspection) -> RunnerInspectionResult:
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, inspection.binding)
            refused = None
            try:
                append_inspection(uow.connection, inspection)
            except BuildBoundaryError as error:
                if error.code != "runner_inspection_scope_exceeded":
                    raise
                refused = error  # Identity was checked; a registered fact may still be confirmed.
            record = dispatch_submission(read_dispatch(uow.connection, inspection.operation_id)).record
            head = None if inspection.observation is None else read_build_execution(uow.connection, record)
            if head is not None and head.observation == inspection.observation:
                return RunnerInspectionResult(status="registered")
            if refused is not None:
                raise refused
            return RunnerInspectionResult(status="received")

    def artifact_status(self, token, reference) -> RunnerArtifactStatus:
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, reference.binding)
            _dispatch(uow, reference.operation_id, reference.binding, hub_artifact=True)
        return RunnerArtifactStatus(storage_id=reference.storage_id,
                                    present=self._storage().artifact_present(reference.storage_id))

    @contextmanager
    def open_source(self, token, binding, operation_id):
        """Yield the staged frame of the fixed candidate; the Runner verifies it by manifest digest."""
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, binding)
            row, submission = _dispatch(uow, operation_id, binding, need_open=True)
            if row["stop_json"] is not None:
                raise _closed()
        spool = self._storage()
        with ExitStack() as stack:
            try:
                stream = stack.enter_context(spool.open_source(submission.record.command_id))
            except (OSError, ValueError):
                raise RunnerChannelError("runner_source_unavailable") from None
            yield stream

    def upload_artifact(self, token, binding, operation_id, storage_id, chunks) -> RunnerArtifactStatus:
        """Only an accepted, still open attempt may hand archives to the Hub store."""
        with UnitOfWork(self.engine) as uow:
            authenticate_runner(uow, token, binding)
            row, submission = _dispatch(uow, operation_id, binding, need_open=True, hub_artifact=True)
            if row["acceptance_json"] is None:
                raise _closed()
        spool = self._storage()
        try:
            spool.publish_artifact(submission.record.command_id, storage_id, chunks)
        except ArtifactContentError as error:
            if error.code == "artifact_storage_unavailable":
                raise RunnerChannelError("runner_channel_unavailable", status_code=503) from None
            raise RunnerChannelError("runner_artifact_rejected") from None
        except ValueError:
            raise RunnerChannelError("runner_artifact_rejected") from None
        return RunnerArtifactStatus(storage_id=storage_id, present=True)
