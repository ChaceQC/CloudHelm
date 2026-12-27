"""Durable sessions of an independent Runner: one per original build Operation.

A session persists the Hub's hand-off before anything else, executes at most
once through the existing build journal, and afterwards only inspects and
reports under the original identity.
"""

import re
import threading
from contextlib import closing
from datetime import UTC, datetime

from modules.common.safe_paths import PrivateRoot, exists_at, read_regular
from modules.common.errors import WorkspaceFileError
from packages.contracts.execution.protocol import engineering_reservation_id, match_runner
from packages.contracts.nodes.runner_channel import (
    RunnerBinding,
    RunnerBuildAcceptance,
    RunnerBuildInspection,
    RunnerBuildRef,
    RunnerBuildSubmission,
)
from packages.contracts.releases.build_records import BuildExecutionObservation, build_artifact_record

from .engineering_build_attempt import MAX_JOURNAL_BYTES, confirmed_stop, read_attempt_intent, write_journal
from .engineering_build_runner import ControlledBuildRunner
from .resource_context import BoundGroup
from modules.builds.toolchain import ProbeFailure, private_directory
from .runner_host_channel import HostDispatcher
from .runner_hub_channel import RunnerHubError

CHANNEL = "runner-channel"
SUBMISSION, REGISTERED, CLOSED = "submission.json", "registered.json", "closed.json"
SETTLED = {"closed_unstarted", "ended_reconciled", "safely_stopped"}


def failure_code(error) -> str:
    """A fixed category for maintenance output; never exception text of unknown origin."""
    code = (error.code if isinstance(error, (RunnerHubError, WorkspaceFileError))
            else error.category if isinstance(error, ProbeFailure) else str(error))
    return code if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) else "runner_session_unavailable"


class RunnerHost:
    """This host's process and storage executors, their local channels and the Hub channel."""

    def __init__(self, hub, registry, process, backing, process_channel, storage_channel):
        self.hub, self.registry, self.process, self.backing = hub, registry, process, backing
        self.process_channel, self.storage_channel = process_channel, storage_channel
        self._reported, self._lock = {}, threading.Lock()

    def binding(self, registration=None) -> RunnerBinding:
        registration = registration or self.process
        return RunnerBinding(executor_instance_id=registration.executor_instance_id,
                             resource_generation=registration.resource_generation)

    def report_receipt(self, receipt) -> None:
        """Send a physical receipt once; the local ledger keeps it while the Hub is away."""
        if receipt is None:
            return
        key = receipt.identity.reservation_id
        with self._lock:
            if self._reported.get(key) == receipt:
                return
        owner = (self.backing if receipt.identity.executor_instance_id == self.backing.executor_instance_id
                 else self.process)
        self.hub.receipt(self.binding(owner), receipt)
        with self._lock:
            previous = self._reported.get(key)
            if previous is None or previous.sequence <= receipt.sequence:
                self._reported[key] = receipt


def check_submission(host, submission: RunnerBuildSubmission) -> None:
    """Refuse a hand-off that is not bound to this host's registered executors and generation."""
    record, group, owner = submission.record, submission.resources, submission.storage_owner
    if submission.artifact_destination == "node" and submission.archive_store_id != host.process.archive_store_id:
        raise ValueError("runner_archive_store_binding_mismatch")
    expected = engineering_reservation_id(record.operation_id, host.process.storage)
    try:
        match_runner(host.process, group.resources, group.backend)
        match_runner(host.backing, owner.resources, owner.backend)
    except ValueError:
        raise ValueError("runner_dispatch_identity_conflict") from None
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", record.command_id)
            or group.resources.identity.reservation_id != expected
            or owner.resources.identity.reservation_id != host.process.storage_owner_reservation_id):
        raise ValueError("runner_dispatch_identity_conflict")


def read_registered(storage, command_id) -> BuildExecutionObservation | None:
    """The settled observation the Hub confirmed as a registered build fact, if any."""
    directory = storage.archive_root / CHANNEL / command_id
    if not directory.exists():
        return None
    with closing(PrivateRoot(directory)) as root:
        if not exists_at(root.fd, REGISTERED):
            return None
        return BuildExecutionObservation.model_validate_json(read_regular(root.fd, REGISTERED, MAX_JOURNAL_BYTES))


class BuildSession:
    def __init__(self, host: RunnerHost, submission: RunnerBuildSubmission):
        self.host, self.submission, self.record = host, submission, submission.record
        self.reservation_id = submission.resources.resources.identity.reservation_id
        self.reference = {"binding": host.binding(), "operation_id": self.record.operation_id,
                          "request_digest": self.record.request_digest,
                          "build_input_digest": self.record.build_input_digest}
        self.refused = self.failure = self.source = None
        self.attempts = 0
        self._acknowledged, self._posted, self._registered, self._uploaded = False, None, None, set()
        self._node_artifacts = {} if submission.artifact_destination == "node" else None

    def build_reference(self) -> RunnerBuildRef:
        return RunnerBuildRef(**self.reference)

    def group(self) -> BoundGroup:
        dispatcher = HostDispatcher(self.host.process_channel, {self.reservation_id: self.submission.resources},
                                    self.host.report_receipt)
        return BoundGroup(self.submission.resources, self.host.process, dispatcher)

    def original(self, storage):
        """The original attempt's journal for inspection; it never starts anything."""
        return closing(ControlledBuildRunner(storage, self.record, storage.observe,
                                             node_artifacts=self._node_artifacts))

    def _directory(self, storage):
        return storage.archive_root / CHANNEL / self.record.command_id

    def persist(self, storage) -> None:
        """Write the hand-off once. An identical one resumes; a different one is refused."""
        directory = self._directory(storage)
        private_directory(directory.parent)
        private_directory(directory)
        with closing(PrivateRoot(directory)) as root, root.exclusive() as journal:
            if not exists_at(journal, SUBMISSION):
                write_journal(journal, SUBMISSION, self.submission.model_dump(mode="json"))
            elif RunnerBuildSubmission.model_validate_json(
                    read_regular(journal, SUBMISSION, MAX_JOURNAL_BYTES)) != self.submission:
                raise ValueError("runner_dispatch_identity_conflict")
        self._registered = read_registered(storage, self.record.command_id)

    def _mark(self, storage, name, value) -> None:
        with closing(PrivateRoot(self._directory(storage))) as root, root.exclusive() as journal:
            if not exists_at(journal, name):
                write_journal(journal, name, value)

    def close(self, storage) -> None:
        self._mark(storage, CLOSED, {"closed_at": datetime.now(UTC).isoformat()})

    def finish(self, storage) -> None:
        """The Hub closed the hand-off: read its registration back once more, then stop reporting.

        The Worker may register and close between two rounds. Without this read-back the settled
        end would never be marked registered here and every later build would wait for it.
        """
        with self.group().context(), self.original(storage) as runner:
            if runner.exists():
                self._posted = None
                self._post(storage, runner, runner.inspect())
        self.close(storage)

    def startable(self, storage) -> bool:
        """Without an intent nothing physical exists for this Operation, so it may still be accepted."""
        if self.refused is not None:
            return False
        with self.original(storage) as runner:
            return not runner.exists()

    def request_stop(self, storage, stop) -> None:
        """Fence or stop the original attempt; repeated requests read the same journal."""
        if stop.request_digest != self.record.request_digest:
            raise ValueError("runner_dispatch_identity_conflict")
        if self._posted is not None and confirmed_stop(self._posted.resource_receipt) is not None:
            return
        with self.group().context(), self.original(storage) as runner:
            runner.request_stop(stop.operation_id, stop.executor_generation)

    def settle(self, group, runner, inspection):
        """Close the whole process group once the attempt ended by itself; return the latest read-back."""
        observation = inspection.observation
        receipt = runner.recovered_stop_receipt or inspection.resource_receipt
        if (observation is None or observation.closure in {"unknown", "running"}
                or inspection.stop_requested_at is not None
                or (receipt is not None and receipt.state in {"closed_unstarted", "stopped"})):
            return inspection
        group.dispatcher.stop(self.reservation_id)  # Daemon and descendants close before the result is reported.
        return runner.inspect()

    def report(self, storage) -> None:
        """One round from the local ledger and journal; unsent facts stay local for the next round."""
        host, errors = self.host, []

        def send(action):
            if errors and errors[0].action == "reconnect":
                return False
            try:
                action()
                return True
            except RunnerHubError as error:
                errors.append(error)
                return False

        owner = self.submission.storage_owner.resources.identity.reservation_id
        try:
            backing = host.storage_channel.query(owner)
        except (OSError, TimeoutError):
            backing = None  # The controller keeps the receipt; it is read again next round.
        send(lambda: host.report_receipt(backing))
        group = self.group()
        with group.context(), self.original(storage) as runner:
            if runner.exists():
                self.failure = None  # A failed acceptance attempt is superseded by the durable intent.
                inspection = runner.inspect()
                try:
                    inspection = self.settle(group, runner, inspection)
                except (OSError, TimeoutError):
                    pass  # An unconfirmed stop keeps the running receipt; it is asked again next round.
                intent = read_attempt_intent(runner.root.fd)
                send(lambda: host.report_receipt(inspection.resource_receipt))
                send(lambda: self._acknowledge(intent))
                if self._node_artifacts is not None or send(lambda: self._upload(runner, inspection.observation)):
                    send(lambda: self._post(storage, runner, inspection))
        if errors:
            raise errors[0]

    def _acknowledge(self, intent) -> None:
        if self._acknowledged:
            return
        resource = intent.resource
        self.host.hub.acceptance(RunnerBuildAcceptance(
            **self.reference, identity=resource.identity, resource_request_digest=resource.request_digest,
            process_binding=resource.process_binding, accepted_at=intent.accepted_at,
            preaccept_stop_at=intent.preaccept_stop_at))
        self._acknowledged = True

    def _upload(self, runner, observation) -> None:
        """按摘要上传每个服务的归档，再向 Hub 上报执行结果。"""
        if observation is None or not observation.artifacts:
            return
        hub, binding, operation_id = self.host.hub, self.reference["binding"], self.record.operation_id
        for artifact in observation.artifacts:
            if artifact.storage_id in self._uploaded:
                continue
            if not hub.artifact_status(binding, operation_id, artifact.storage_id):
                with runner.store.open_archive(artifact.storage_id) as archive:
                    hub.upload_artifact(binding, operation_id, artifact.storage_id, archive)
            self._uploaded.add(artifact.storage_id)

    def _post(self, storage, runner, inspection) -> None:
        observation = inspection.observation
        node_artifacts = ()
        node_contents = ()
        if self._node_artifacts is not None and observation is not None and observation.artifacts:
            retained = {}
            built = []
            for item in observation.artifacts:
                if item.storage_id not in retained:
                    retained[item.storage_id] = runner.query_retained(item.storage_id)
                built.append(build_artifact_record(item.role, retained[item.storage_id]))
            node_artifacts = tuple(built)
            node_contents = tuple(retained.values())
        value = RunnerBuildInspection(
            **self.reference, accepted_at=inspection.accepted_at, stop_requested_at=inspection.stop_requested_at,
            observation=observation, predecessor=inspection.predecessor,
            archive_store_id=self.host.process.archive_store_id if node_artifacts else None,
            resource_receipt=inspection.resource_receipt, node_artifacts=node_artifacts,
            node_contents=node_contents)
        if value == self._posted and (observation is None or observation == self._registered):
            return
        status = self.host.hub.inspection(value)
        self._posted = value
        if status == "registered" and observation is not None:
            self._registered = observation
            if observation.closure in SETTLED:
                self._mark(storage, REGISTERED, observation.model_dump(mode="json"))


def discover(host: RunnerHost, storage) -> dict[str, BuildSession]:
    """Unfinished sessions after a restart, found from their own durable hand-off."""
    parent, sessions = storage.archive_root / CHANNEL, {}
    if not parent.exists():
        return sessions
    for directory in sorted(parent.iterdir()):
        with closing(PrivateRoot(directory)) as root:
            if exists_at(root.fd, CLOSED) or not exists_at(root.fd, SUBMISSION):
                continue
            submission = RunnerBuildSubmission.model_validate_json(
                read_regular(root.fd, SUBMISSION, MAX_JOURNAL_BYTES))
        if submission.record.command_id != directory.name:
            raise ProbeFailure("runner_session_journal_mismatch")
        check_submission(host, submission)
        session = BuildSession(host, submission)
        session._registered = read_registered(storage, directory.name)
        sessions[submission.record.operation_id] = session
    return sessions
