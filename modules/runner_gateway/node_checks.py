"""Worker 在原构建节点上逐步执行通用候选验收或发布前验证。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from time import sleep

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.execution.operation_index import read_operation
from modules.builds.runner_dispatch import dispatch_submission, node_executor, read_dispatch
from modules.execution.reservations import (
    engineering_storage_reservation_id,
    insert_runner_check_step_in_uow,
    read_reservation,
)
from modules.execution.commands import reserve_in_uow
from modules.execution.resource_envelopes import ENVELOPE
from modules.execution.tables import resource_runners, runner_check_steps as steps
from modules.identity.actors import actor_for_command
from packages.contracts.execution.protocol import ExecutorReceipt, RunnerRegistration
from packages.contracts.nodes.runner_channel import MAX_MESSAGE_BYTES, RunnerBinding
from packages.contracts.nodes.runner_checks import (
    NodeCheckJob,
    NodeCheckPoll,
    NodeCheckReport,
    NodeCheckStep,
    NodeClosed,
    NodeFailure,
    NodePhase,
    NodeRuntime,
)


def node_runner(connection, build) -> RunnerRegistration | None:
    executor = node_executor(connection, build)
    if executor is None:
        return None
    registration = connection.scalar(select(resource_runners.c.registration_json).where(
        resource_runners.c.executor_instance_id == executor.executor_instance_id))
    process = RunnerRegistration.model_validate(registration)
    if (process.resource_generation != executor.resource_generation
            or (build.content.archive_store_id is not None and process.archive_store_id != build.content.archive_store_id)
            or process.hub_incarnation != executor.hub_incarnation
            or process.host_resource_pool_id != executor.host_resource_pool_id
            or process.recipe_digest != executor.resource_group_digest):
        raise TaskBoundaryError("runner_executor_stale")
    return process


def verification_stopped(receipt: ExecutorReceipt) -> bool:
    return (receipt.state == "stopped" and receipt.disk_reclaimed and receipt.disk_remaining_bytes == 0
            and all(receipt.evidence.get(key) is True for key in
                    ("process_group_removed", "runtime_tmpfs_reclaimed", "backing_owner_retained")))


def stop_receipt(row, *, allow_unstarted=False):
    if row["allocation_json"]["state"] != "released" or not row["receipt_json"]:
        raise TaskBoundaryError("runner_check_stop_unconfirmed")
    receipt = ExecutorReceipt.model_validate(row["receipt_json"])
    if receipt.state == "closed_unstarted":
        if allow_unstarted:
            return receipt
        raise TaskBoundaryError("runner_check_start_rejected")
    if not verification_stopped(receipt):
        raise TaskBoundaryError("runner_check_stop_unconfirmed")
    return receipt


def recover_node_check(resources, run, progress, *, wait: bool = True):
    """Worker 中断后只向原节点请求清理。没有派发过第一步就没有节点预留。"""
    application = resources.application
    with UnitOfWork(application.control_engine) as uow:
        dispatch = read_dispatch(uow.connection, run.build_operation_id)
        if dispatch is None or dispatch_submission(dispatch).artifact_destination != "node":
            return False
        data = uow.connection.scalar(select(steps.c.job_json).where(
            steps.c.run_id == run.command_id, steps.c.step_key.in_(("open", "runtime"))))
        if data is None:
            return True
    first = NodeCheckJob.model_validate(data)
    reservation = first.step.reservation_id
    if first.step.build_operation_id != run.build_operation_id or (
            first.step.action == "open" and reservation != run.reservation_id):
        raise TaskBoundaryError("runner_check_stop_unconfirmed")
    if first.step.action == "runtime" and run.stage != "cleanup":
        progress("cleanup")
    while True:
        with UnitOfWork(application.engine) as uow:
            # 先查待办，再查停止记录。节点回报终态之前必须先交回停止记录。
            needs_close = first.step.action == "open" and not uow.connection.scalar(select(steps.c.step_key).where(
                steps.c.reservation_id == reservation, steps.c.report_json.is_(None)))
            row = read_reservation(uow, reservation)
            if row["allocation_json"]["state"] == "released":
                stop_receipt(row, allow_unstarted=True)
                return True
            if needs_close:
                close = NodeCheckJob(step=first.step.model_copy(update={"action": "close", "phase": None}))
                insert_runner_check_step_in_uow(
                    uow.connection,
                    reservation_id=reservation,
                    run_id=run.command_id,
                    step_key="close",
                    job_json=close.model_dump(mode="json"),
                )
        # 验收与发布验证清理由定时维护继续核对，不占用 Worker 等到节点租约到期。
        if not wait or first.step.action == "open" or datetime.now(UTC) >= first.resources.expires_at_utc:
            raise TaskBoundaryError("runner_check_stop_unconfirmed")
        sleep(1)


class NodeChecks:
    def __init__(self, resources, process, build, run_id, *, operation_id,
                 candidate=None, asset_digest=None, configuration=None):
        reservation = engineering_storage_reservation_id(operation_id, process.storage)
        self.application = resources.application
        self.receipt = None
        self.failed = False
        with UnitOfWork(self.application.control_engine) as uow:
            operation = read_operation(uow.connection, operation_id, project_id=build.record.project_id)
            if operation is None or operation["command_id"] != run_id:
                raise TaskBoundaryError("runner_check_operation_mismatch")
            owner = read_reservation(uow, process.storage_owner_reservation_id)
            if owner["allocation_json"]["state"] not in {"active", "releasing"}:
                raise TaskBoundaryError("engineering_backing_ownership_unconfirmed")
        deadline = datetime.now(UTC) + timedelta(hours=2 if candidate else 1)
        self.request = resources.reservation_request(
            process, reservation, operation, ENVELOPE, deadline, (f"node-check-{reservation}",),
        )
        self.first = NodeCheckJob(
            resources=self.request,
            build=build,
            candidate=candidate,
            step=NodeCheckStep(
                binding=RunnerBinding(
                    executor_instance_id=process.executor_instance_id,
                    resource_generation=process.resource_generation,
                ),
                run_id=run_id,
                reservation_id=reservation,
                build_operation_id=build.record.operation_id,
                build_input_digest=build.record.build_input_digest,
                action="open" if candidate else "runtime",
                candidate_id=candidate.candidate_id if candidate else None,
                asset_digest=asset_digest,
                configuration=configuration,
            ),
        )

    def _offer(self, job):
        step = job.step
        with UnitOfWork(self.application.engine) as uow:
            stored = uow.connection.scalar(select(steps.c.job_json).where(
                steps.c.reservation_id == step.reservation_id, steps.c.step_key == step.key))
            if stored is not None:
                original = NodeCheckJob.model_validate(stored)
                if job is self.first:
                    # 重新构造同一轮时不能延长原预留，也不能用变更后的输入取回结果。
                    request = self.request.model_copy(update={"expires_at_utc": original.resources.expires_at_utc})
                    job = job.model_copy(update={"resources": request})
                if job != original:
                    raise TaskBoundaryError("runner_dispatch_identity_conflict")
                if original.resources is not None:
                    self.request, self.first = original.resources, original
                return
            if job is self.first:
                if len(NodeCheckPoll(job=job).model_dump_json().encode("utf-8")) > MAX_MESSAGE_BYTES:
                    raise TaskBoundaryError("runner_message_too_large")
                actor = actor_for_command(uow, step.run_id)
                reserve_in_uow(uow, actor, self.request, idempotency_key=step.reservation_id)
            insert_runner_check_step_in_uow(
                uow.connection,
                reservation_id=step.reservation_id,
                run_id=step.run_id,
                step_key=step.key,
                job_json=job.model_dump(mode="json"),
            )

    def send(self, action, phase=None):
        # 出错时节点自行清理。仍待核对的步骤不能被后续关闭请求覆盖。
        if self.failed and action == "close":
            return
        self.failed = True
        job = self.first if action == self.first.step.action else NodeCheckJob(
            step=self.first.step.model_copy(update={"action": action, "phase": phase}),
        )
        self._offer(job)
        step = job.step
        while True:
            with UnitOfWork(self.application.control_engine) as uow:
                data = uow.connection.scalar(select(steps.c.report_json).where(
                    steps.c.reservation_id == step.reservation_id, steps.c.step_key == step.key))
                if data:
                    report = NodeCheckReport.model_validate(data)
                    result = report.outcome
                    if isinstance(result, (NodeClosed, NodeRuntime, NodeFailure)):
                        self.receipt = stop_receipt(read_reservation(uow, step.reservation_id))
                    if isinstance(result, NodeFailure):
                        raise TaskBoundaryError(result.code)
                    if isinstance(result, NodeClosed) and self.receipt.sequence != result.stop_sequence:
                        raise TaskBoundaryError("runner_check_stop_unconfirmed")
                    if isinstance(result, NodePhase) and result.phase != step.phase:
                        raise TaskBoundaryError("runner_check_phase_mismatch")
                    self.failed = False
                    return result
            if datetime.now(UTC) >= self.request.expires_at_utc:
                raise TaskBoundaryError("runner_check_unconfirmed")
            sleep(1)
