"""Hand an original build Operation to the independent Runner, wait, then register its report.

The Hub reserves and offers; it never delivers, starts or stops a remote group.
Physical facts arrive over the authenticated executor channel and are stored
there unchanged. Only this Worker turns them into build facts.
"""

import time
from datetime import UTC, datetime, timedelta
from importlib import import_module

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.common.errors import ArtifactContentError
from modules.builds.commands import resolve_build_operation_in_uow
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import SETTLED_BUILD_CLOSURES, build_view
from modules.builds.receipts import (
    register_verified_build_content, register_verified_build_observation, verify_build_content,
    verify_build_observation, verify_node_content,
)
from modules.builds.runner_dispatch import (
    close_dispatch, dispatch_submission, latest_inspection, offer_dispatch, read_dispatch, request_dispatch_stop,
)
from modules.builds.toolchain import ProbeFailure
from modules.builds.workflows import build_recovery_dispatch
from modules.tasks.guards import read_task
from modules.delivery.target_build import required_build_runner, resolve_build_runner
from modules.execution.development_storage import DevelopmentStorageError
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.engineering_registry import EngineeringRegistryError
from modules.execution.registry import read_runner
from modules.execution.reservations import engineering_storage_reservation_id
from modules.execution.resource_envelopes import ENVELOPE
from modules.runner_gateway.runner_auth import RegisteredRunner
from modules.runner_gateway.runner_spool import RunnerSpool
from modules.execution.tables import resource_reservations, resource_runners
from modules.operations.priority import build_deadline
from modules.workflow.engineering import engineering_binding_matches
from modules.common.errors import WorkspaceFileError
from modules.workspaces.workspace_views import observe
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    ReserveResourcesRequest,
    RunnerRegistration,
    STORAGE_BACKEND,
)
from packages.contracts.execution.resources import ResourceAllocation
from packages.contracts.nodes.runner_channel import RunnerBuildStop, RunnerBuildSubmission, source_frame
from packages.contracts.releases.build_records import BuildArtifactLocator
from packages.contracts.workspaces.git import content_digest, manifest_bytes

from .engineering_build import _source_bytes, _source_revision_files_and_bytes
from .engineering_resources import _scoped_conflict_key

WAIT_GRACE = timedelta(minutes=5)
POLL_SECONDS, STOP_WAIT_SECONDS = 2, 20
runner_module = "services.dev-runner."


def _reservation(connection, operation_id):
    return connection.execute(select(resource_reservations).where(
        resource_reservations.c.operation_id == operation_id)).mappings().one_or_none()


def handles(runtime, record) -> bool:
    """An existing hand-off or reservation decides; only a new Operation follows the configuration."""
    registration = runtime.registry.registration
    local_runner_id = registration.resource_runner_id if registration else None
    with UnitOfWork(runtime.control_engine) as uow:
        if read_dispatch(uow.connection, record.operation_id) is not None:
            return True
        reserved = _reservation(uow.connection, record.operation_id)
        if reserved is not None:
            # Admission already chose the executor; a later configuration change cannot move the attempt.
            return reserved["executor_instance_id"] != local_runner_id
        resolved = resolve_build_runner(
            record.project_id,
            connection=uow.connection,
            platform=record.fixed_inputs.definition.platform,
        )
    if resolved is None:
        return False
    with runtime.registry.pin() as storage:
        return not (storage.archive_root / "build-operations" / record.command_id / "intent.json").exists()


def _runners(uow, executor_id) -> tuple[RunnerRegistration, RunnerRegistration]:
    """The build Runner and the single storage Runner charging the same backing in its pool."""
    process = read_runner(uow, executor_id)
    rows = uow.connection.execute(select(resource_runners.c.registration_json).where(
        resource_runners.c.host_resource_pool_id == process.host_resource_pool_id)).scalars().all()
    backing = [item for item in map(RunnerRegistration.model_validate, rows)
               if item.backend == STORAGE_BACKEND and item.storage == process.storage]
    if process.backend != DEVELOPMENT_BACKEND or len(backing) != 1:
        raise ValueError("engineering_runner_registration_mismatch")
    return process, backing[0]


def _manifest_files(runtime, storage, record):
    """The entries behind the fixed manifest digest, in addition to the verified file bytes."""
    from modules.integration.merge_builds import is_integration_build, verify_integration_snapshot

    candidate = record.fixed_inputs.candidate
    if is_integration_build(record):
        from modules.common.git_objects import GIT_OPERATION_SECONDS, read_commit_files

        with UnitOfWork(runtime.control_engine) as uow:
            _, entry = verify_integration_snapshot(uow.connection, read_task(uow.connection, record.task_id), candidate)
        with (runtime._git(storage, record.project_id, record.task_id) as git,
              git.integration_repository(entry.source) as metadata):
            return read_commit_files(metadata, candidate.candidate_commit, "", time.monotonic() + GIT_OPERATION_SECONDS)[1]
    intent = runtime._intent(candidate.freeze_operation_id)
    with runtime._git(storage, candidate.binding.project_id, candidate.binding.task_id) as git:
        store = runtime._candidate_store(storage, git, intent, reconciliation=True)
        try:
            with store.open_candidate(candidate.freeze_operation_id) as (receipt, files):
                if receipt.snapshot != candidate:
                    raise WorkspaceFileError("build_candidate_receipt_mismatch")
                return observe(files).manifest.files
        finally:
            store.close()


def _stage_source(runtime, record):
    with runtime.registry.pin() as storage:
        if record.source_kind == "source_revision":
            files, contents = _source_revision_files_and_bytes(runtime, storage, record)
        else:
            contents = _source_bytes(runtime, storage, record)
            files = _manifest_files(runtime, storage, record)
        if content_digest(manifest_bytes(files)) != record.fixed_inputs.source_manifest_digest:
            raise WorkspaceFileError("build_candidate_content_mismatch")
        RunnerSpool(runtime.registry).write_source(storage, record, source_frame(files, contents))


def _reserve(runtime, record, process, backing, deadline):
    """在构建节点所属资源池内一起申请工作盘和构建资源。"""
    runtime.resources._reserve(
        process, backing, record.operation_id, ENVELOPE, deadline,
        (_scoped_conflict_key("build-op", record.operation_id),), backing.maximum.disk_bytes)


def _offer_stored(runtime, record, *, stop=None):
    """Offer from the admitted rows only; returns the group request, its Runner and the stop on record."""
    with UnitOfWork(runtime.engine) as uow:
        group = _reservation(uow.connection, record.operation_id)
        if group is None:
            return None
        process, _ = _runners(uow, group["executor_instance_id"])
        owner = uow.connection.scalar(select(resource_reservations.c.request_json).where(
            resource_reservations.c.reservation_id == process.storage_owner_reservation_id))
        request = ReserveResourcesRequest.model_validate(group["request_json"])
        identity = request.resources.identity
        if (owner is None or request.operation_request_digest != record.request_digest
                or identity.operation_id != record.operation_id
                or identity.reservation_id != engineering_storage_reservation_id(record.operation_id, process.storage)):
            raise ValueError("engineering_build_resource_binding_mismatch")
        if stop is not None and identity.resource_generation != stop.executor_generation:
            raise ProbeFailure("engineering_build_resource_binding_mismatch")
        row = read_dispatch(uow.connection, record.operation_id)
        if row is not None:
            original = dispatch_submission(row)
            destination, store_id = original.artifact_destination, original.archive_store_id
        else:
            target = resolve_build_runner(record.project_id, connection=uow.connection,
                                          platform=record.fixed_inputs.definition.platform)
            if target is not None and target.runner_id != process.executor_instance_id:
                raise BuildBoundaryError("target_build_runner_mismatch")
            # 无目标绑定的本机构建可由维护端指定干净的 Runner 恢复，归档回传 Hub。
            destination = target.artifact_destination if target else "hub"
            store_id = target.archive_store_id if target else None
        row = offer_dispatch(uow.connection, RunnerBuildSubmission(
            record=record, resources=request, storage_owner=ReserveResourcesRequest.model_validate(owner),
            artifact_destination=destination, archive_store_id=store_id))
        if stop is not None and row["state"] == "open":
            stop = request_dispatch_stop(uow.connection, stop)
        return request, process, stop


def _gate(runtime, record):
    with UnitOfWork(runtime.control_engine) as uow:
        current = resolve_build_operation_in_uow(uow, record.operation_id)
    if current != record:
        raise WorkspaceFileError("build_operation_binding_changed")


def execute_build(runtime, record, *, recovery_runner_id=None):
    """Offer the original Operation once, then wait for the Runner's settled, registered report."""
    with UnitOfWork(runtime.control_engine) as uow:
        deadline = build_deadline(uow.connection, record)
        offered = read_dispatch(uow.connection, record.operation_id)
        reserved = _reservation(uow.connection, record.operation_id)
        if recovery_runner_id is not None:
            dispatch = build_recovery_dispatch(record, recovery_runner_id)
            if not engineering_binding_matches(uow.connection, dispatch):
                raise BuildBoundaryError("build_recovery_workflow_binding_mismatch")
            if any(row is not None and row["executor_instance_id"] != recovery_runner_id
                   for row in (offered, reserved)):
                raise BuildBoundaryError("build_recovery_executor_binding_mismatch")
            if reserved is None and uow.connection.scalar(select(func.clock_timestamp())) >= deadline:
                raise BuildBoundaryError("build_recovery_window_expired")
    if offered is None:
        if reserved is None:
            platform = record.fixed_inputs.definition.platform
            with UnitOfWork(runtime.control_engine) as uow:
                runner = required_build_runner(
                    record.project_id,
                    connection=uow.connection,
                    platform=platform,
                )
            if runner is not None and recovery_runner_id is not None and runner != recovery_runner_id:
                raise BuildBoundaryError("target_build_runner_mismatch")
            executor_id = recovery_runner_id or runner
            if not executor_id:
                raise BuildBoundaryError("target_build_binding_missing")
        _gate(runtime, record)
        _stage_source(runtime, record)
        _gate(runtime, record)
        if reserved is None:
            with UnitOfWork(runtime.control_engine) as uow:
                process, backing = _runners(uow, executor_id)
            _reserve(runtime, record, process, backing, deadline)
        if _offer_stored(runtime, record) is None:
            raise ValueError("engineering_build_resource_binding_mismatch")
    deadline += WAIT_GRACE
    while True:
        view, settled = register_latest(runtime, record)
        if settled or datetime.now(UTC) >= deadline:
            return view
        time.sleep(POLL_SECONDS)


class _ChannelProducer:
    """Trusted adapter: the read-back the authenticated channel stored for the original dispatch."""

    def __init__(self, row, submission, inspection):
        record = submission.record
        identity = submission.resources.resources.identity
        if (inspection.binding.executor_instance_id != row["executor_instance_id"]
                or inspection.binding.resource_generation != identity.resource_generation
                or (inspection.operation_id, inspection.request_digest, inspection.build_input_digest)
                != (record.operation_id, record.request_digest, record.build_input_digest)):
            raise BuildBoundaryError("runner_dispatch_identity_conflict")
        self._inspection = inspection
        self._destination = submission.artifact_destination

    def read_node_artifacts(self, operation_id):
        if (self._destination != "node" or self._inspection.operation_id != operation_id
                or not self._inspection.node_artifacts):
            raise BuildBoundaryError("runner_artifact_rejected")
        return self._inspection.archive_store_id, self._inspection.node_artifacts

    def read_node_contents(self, operation_id):
        if self._destination != "node" or self._inspection.operation_id != operation_id:
            raise BuildBoundaryError("runner_artifact_rejected")
        return self._inspection.node_contents

    def read_verified_build_observation(self, operation_id, *, predecessor=False):
        value = self._inspection.predecessor if predecessor else self._inspection.observation
        if operation_id != self._inspection.operation_id or value is None:
            raise ValueError("runner_observation_unavailable")
        return value


def _verified_content(runtime, record, observation):
    """逐项重读传回 Hub 的归档，尚未全部到达时继续等待。"""
    with runtime.registry.pin() as storage:
        if not (storage.archive_root / "artifacts").is_dir():
            return None
        store = ArtifactStore(storage.archive_root / "artifacts")
        try:
            content = verify_build_content(
                record,
                store,
                tuple(BuildArtifactLocator(role=item.role, storage_id=item.storage_id) for item in observation.artifacts),
                runner_id=observation.executor_instance_id,
            )
        except ArtifactContentError as error:
            if error.code != "artifact_not_found":
                raise
            return None
        finally:
            store.close()
    reported = {item.role: (item.manifest_digest, item.config_digest) for item in observation.artifacts}
    if any(reported[item.role] != (item.manifest_digest, item.config_digest) for item in content.artifacts):
        raise BuildBoundaryError("runner_artifact_identity_mismatch")
    return content


def register_latest(runtime, record, *, actor=None):
    """Register what the Runner last reported; returns the build view and whether the hand-off is closed."""
    operation_id = record.operation_id
    with UnitOfWork(runtime.control_engine) as uow:
        row = read_dispatch(uow.connection, operation_id)
        view = build_view(uow.connection, record)
        if row is None or row["state"] != "open":
            return view.model_dump(mode="json"), row is not None
        inspection = latest_inspection(uow.connection, operation_id)
        process = read_runner(uow, row["executor_instance_id"])
        allocation = ResourceAllocation.model_validate(_reservation(uow.connection, operation_id)["allocation_json"])
    registered, view = view.execution, view.model_dump(mode="json")
    submission = dispatch_submission(row)
    if submission.record != record:
        raise BuildBoundaryError("runner_dispatch_identity_conflict")
    if inspection is None:
        return view, False
    producer = _ChannelProducer(row, submission, inspection)
    confirmed = import_module(runner_module + "engineering_build_attempt").confirmed_stop(inspection.resource_receipt)
    if confirmed is not None:
        allocation = ResourceDispatcher(runtime.resources.application, RegisteredRunner(process)).reconcile(
            allocation.identity.reservation_id, receipt=confirmed)
    observation = inspection.observation
    settled = observation is not None and observation.closure in SETTLED_BUILD_CLOSURES
    # A settled result is a business fact only after the whole group is physically closed.
    # An unsettled one that is already the registered head needs no second registration.
    if (observation is None or (settled and allocation.state != "released")
            or (not settled and registered is not None and registered.observation == observation)):
        return view, False
    physical = verify_build_observation(operation_id, producer)
    predecessor = (verify_build_observation(operation_id, producer, predecessor=True)
                   if inspection.predecessor is not None else None)
    content = None
    if observation.artifacts:
        content = (
            verify_node_content(record, producer, runner_id=observation.executor_instance_id)
            if submission.artifact_destination == "node"
            else _verified_content(runtime, record, observation)
        )
        if content is None:
            return view, False
    return _register(runtime, record, predecessor, content, physical, settled, actor), settled


def _register(runtime, record, predecessor, content, physical, settled, actor):
    """One short transaction: the facts, the wake-up, and the end of a settled hand-off."""
    operation_id = record.operation_id
    with UnitOfWork(runtime.engine) as uow:
        if predecessor is not None:
            register_verified_build_observation(uow, operation_id, predecessor, actor=actor)
        if content is not None:
            register_verified_build_content(uow, operation_id, content, actor=actor)
        register_verified_build_observation(uow, operation_id, physical, actor=actor)
        if runtime.client is not None and record.task_id is not None:
            from modules.agent_runtime.agent_waits import notify_operation_in_uow

            notify_operation_in_uow(uow, runtime.client, operation_id,
                engineering_registration=runtime.registry.registration,
                preview_installation=runtime.preview_installation)
        if settled:
            close_dispatch(uow.connection, operation_id)
        view_obj = build_view(uow.connection, record)
        if runtime.client is not None and view_obj.state in {"succeeded", "failed"}:
            from modules.builds.commands import settle_build_delivery_in_uow

            settle_build_delivery_in_uow(
                uow,
                record,
                state=view_obj.state,
                autopilot_client=runtime.client,
            )
        view = view_obj.model_dump(mode="json")
    if settled:
        with runtime.registry.pin() as storage:
            RunnerSpool(runtime.registry).discard(storage, record.command_id)
    return view


def _latest(runtime, record):
    with UnitOfWork(runtime.control_engine) as uow:
        return latest_inspection(uow.connection, record.operation_id)


def inspect_build(runtime, record, actor=None):
    """Read back the original attempt; a result that arrived late is registered here."""
    register_latest(runtime, record, actor=actor)
    return _latest(runtime, record)


def request_build_stop(runtime, record, actor, executor_generation):
    """Record the stop request and hold the reservation; only the Runner's receipt releases it."""
    offered = _offer_stored(runtime, record, stop=RunnerBuildStop(
        operation_id=record.operation_id, request_digest=record.request_digest,
        executor_generation=executor_generation, requested_at=datetime.now(UTC)))
    if offered is None:
        return None
    request, process, _ = offered
    reservation_id = request.resources.identity.reservation_id
    with UnitOfWork(runtime.control_engine) as uow:
        state = ResourceAllocation.model_validate(
            _reservation(uow.connection, record.operation_id)["allocation_json"]).state
    if state not in {"releasing", "released"}:
        ResourceDispatcher(runtime.resources.application, RegisteredRunner(process))._hold(reservation_id, "releasing")
    storage_errors = (DevelopmentStorageError, EngineeringRegistryError)
    until = time.monotonic() + STOP_WAIT_SECONDS
    while True:
        try:
            _, closed = register_latest(runtime, record, actor=actor)
        except storage_errors:
            raise OSError("runner_stop_evidence_unavailable") from None
        if closed or time.monotonic() >= until:
            return _latest(runtime, record)
        time.sleep(1)
