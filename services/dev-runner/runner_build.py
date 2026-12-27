"""Build-thread execution of one hand-off on an independent Runner host.

The order follows the local Worker path: current gate, earlier attempts, fixed
inputs, storage ownership, durable acceptance, resource start, then the build.
"""

from contextlib import closing

from modules.builds.definition import prepare_build
from modules.builds.toolchain import ProbeFailure
from modules.execution import development_storage
from .engineering_build_observation import check_previous_builds
from .engineering_build_runner import ControlledBuildRunner
from .runner_host_channel import HostDispatcher
from .runner_sessions import failure_code, read_registered


class _Refused(Exception):
    """The fixed inputs themselves cannot be built here; asking again cannot change that."""


def run_session(session) -> None:
    """Thread entry. It records a fixed category and never raises into the daemon."""
    try:
        with session.host.registry.pin() as storage:
            _execute(session, storage)
        session.failure = None
    except _Refused as error:
        session.refused = session.failure = failure_code(error)
        session.source = None
    except Exception as error:
        session.failure = failure_code(error)


def _fixed_inputs(session):
    """按构建记录中锁定的文件清单摘要拉取一次源码，再校验并生成构建定义。"""
    record = session.record
    definition = record.fixed_inputs.definition
    try:
        if session.source is None:
            session.source = session.host.hub.source(
                session.host.binding(), record.operation_id, record.fixed_inputs.source_manifest_digest)
        prepared = prepare_build(
            session.source,
            definition.acceptance_assets_ref,
            platform=definition.platform,
            network_mode=definition.network_mode,
            definition_build_args=definition.build_args,
            build_args=record.fixed_inputs.build_args,
        )
    except OSError:
        raise
    except ValueError as error:
        raise _Refused(failure_code(error)) from None
    if prepared.definition != definition:
        raise _Refused("engineering_build_definition_mismatch")
    return prepared


def _prepare(session, storage, gate):
    if storage.observe().allocatable_bytes < 2 * 1024**3:
        raise development_storage.DevelopmentStorageError("storage_capacity_unavailable")
    gate()
    check_previous_builds(
        storage,
        session.record,
        lambda previous, observation: read_registered(storage, previous.command_id) == observation,
    )
    return _fixed_inputs(session)


def _ensure_owner(session) -> None:
    """The permanent backing charge must be a local physical fact before a group may use it."""
    host, owner = session.host, session.submission.storage_owner
    reservation_id = owner.resources.identity.reservation_id
    dispatcher = HostDispatcher(host.storage_channel, {reservation_id: owner}, host.report_receipt)
    receipt = dispatcher.reconcile(reservation_id)
    if receipt is None:
        receipt = dispatcher.deliver(reservation_id)
    if receipt is not None and receipt.state == "accepted":
        receipt = dispatcher.start(reservation_id, lambda: host.hub.gate(host.binding(host.backing), reservation_id))
    if (receipt is None or receipt.state not in {"running", "stopped"}
            or receipt.identity != owner.resources.identity
            or receipt.request_digest != owner.resources.request_digest):
        raise ProbeFailure("engineering_backing_ownership_unconfirmed")


def _start(session, group, gate) -> None:
    """Accept locally, then start only while the Hub still answers the gate under the ledger lock."""
    host, reservation_id = session.host, session.reservation_id
    gate()
    receipt = group.dispatcher.deliver(reservation_id)
    if receipt is None or receipt.state != "accepted":
        raise ValueError("engineering_resource_start_unconfirmed")
    gate()
    receipt = group.dispatcher.start(reservation_id, lambda: host.hub.gate(host.binding(), reservation_id))
    if receipt is None or receipt.state != "running":
        raise ValueError("engineering_resource_start_unconfirmed")


def _execute(session, storage) -> None:
    host, reference = session.host, session.build_reference()

    def gate():
        storage.observe()
        host.hub.build_gate(reference)

    group = session.group()
    with closing(ControlledBuildRunner(storage, session.record, gate)) as runner:
        if runner.exists():
            return  # The original attempt is only inspected and reported from here on.
        prepared = _prepare(session, storage, gate)
        gate()
        _ensure_owner(session)
        with group.context():
            inspection = runner.submit(
                prepared,
                start_resource=lambda: _start(session, group, gate),
            )
            session.source = None
            session.settle(group, runner, inspection)
