"""任务取消时的托管开发环境物理停止、宿主回执核对与安全收口编排。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import import_module
import os
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.agent_runtime.subagent_ops import best_effort_cancel_workflows
from modules.execution.tables import resource_reservations, resource_runners
from modules.sandboxes.development_cancellation import (
    authorize_development_cancellation_in_uow,
    cancel_unstarted_development_operation_in_uow,
    settle_cancelled_development_environment_in_uow,
    verified_released_reservation,
)
from modules.sandboxes.development_queries import DEVELOPMENT_STOP_ACTION, WorkspaceDevelopmentError
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as operation_table,
)
from modules.workspaces.candidate_writers import process_start_ticks
from packages.contracts.sandboxes.development_requests import DisposeWorkspaceDevelopmentRequest


_QUERY_NOT_FOUND = "workspace_development_operation_not_found"


@dataclass(frozen=True, slots=True)
class _CancellationSnapshot:
    actor: Any
    environment_id: str
    task_id: str
    task_version: int
    task_control_revision: int
    env_state: str
    env_revision: int
    prepare_operation_id: str
    open_operation_id: str | None
    open_operation_action: str | None


def _load_snapshot(runtime, environment_id: str, control_command_id: str) -> _CancellationSnapshot:
    with UnitOfWork(runtime.control_engine) as uow:
        access = authorize_development_cancellation_in_uow(uow, environment_id, control_command_id)
        open_op = uow.connection.execute(select(
            operation_table.c.operation_id,
            operation_table.c.action,
        ).where(
            operation_table.c.environment_id == environment_id,
            operation_table.c.operation_state.in_(("pending", "unknown")),
        ).limit(1)).mappings().one_or_none()
        return _CancellationSnapshot(
            actor=access.actor,
            environment_id=environment_id,
            task_id=access.task["task_id"],
            task_version=access.task["version"],
            task_control_revision=access.task["control_revision"],
            env_state=access.environment["state"],
            env_revision=access.environment["environment_revision"],
            prepare_operation_id=access.prepare_operation_id,
            open_operation_id=None if open_op is None else open_op["operation_id"],
            open_operation_action=None if open_op is None else open_op["action"],
        )


def _runner_identity_for_unstarted(runtime) -> tuple[str, int]:
    registration = runtime.registry.registration
    if registration is not None:
        runner_id = registration.resource_runner_id or (
            "controlled-dev-runner-" + registration.storage.storage_id[-16:]
        )
        return runner_id, process_start_ticks(os.getpid())
    return "hub-worker-dev-cancellation", 1


def _reservation_already_released(runtime, prepare_operation_id: str) -> bool:
    with UnitOfWork(runtime.control_engine) as uow:
        row = uow.connection.execute(select(
            resource_reservations,
            resource_runners.c.registration_json.label("runner_json"),
        ).select_from(resource_reservations.outerjoin(resource_runners)).where(
            resource_reservations.c.operation_id == prepare_operation_id,
        )).mappings().one_or_none()
        if row is None:
            return False
        try:
            verified_released_reservation(uow.connection, row)
            return True
        except WorkspaceDevelopmentError:
            return False


def _ensure_dispose_operation(runtime, snapshot: _CancellationSnapshot) -> str | None:
    if snapshot.open_operation_id is not None:
        return snapshot.open_operation_id if snapshot.open_operation_action == "dispose" else None
    if snapshot.env_state == "disposed":
        return None
    request = DisposeWorkspaceDevelopmentRequest(
        expected_version=snapshot.task_version,
        expected_control_revision=snapshot.task_control_revision,
        expected_environment_revision=snapshot.env_revision,
    )
    key = f"cancel-dispose-{snapshot.environment_id}-r{snapshot.env_revision}"
    accepted = runtime.application.control(
        snapshot.actor,
        snapshot.environment_id,
        request,
        key,
        required_action=DEVELOPMENT_STOP_ACTION,
        enqueue=False,
    )
    if accepted.status_code == 202 and accepted.body.outcome == "accepted":
        return accepted.body.operation_id
    return None


def _try_graceful_dispose(runtime, snapshot: _CancellationSnapshot, binding) -> bool:
    """尝试通过开发环境控制器优雅停容器并删除运行目录，随后通过 ResourceHost 释放预留。"""
    if runtime.registry.registration is None:
        return False
    if snapshot.open_operation_id is not None and snapshot.open_operation_action != "dispose":
        return False
    journal_mod = import_module("services.dev-runner.workspace_development_journal")
    with runtime.resources.admitted() as storage:
        if journal_mod.WorkspaceDevelopmentJournal(storage).read_environment(snapshot.environment_id) is None:
            return False

    dispose_op_id = _ensure_dispose_operation(runtime, snapshot)
    if dispose_op_id is None:
        return False
    access = runtime._access(dispose_op_id, reconciliation=True)
    controller = runtime._controller_for_access(access)
    controller.resource_binding = binding

    final = None
    try:
        with binding.context():
            try:
                final = controller.query(dispose_op_id)
            except Exception as error:
                if getattr(error, "category", None) != _QUERY_NOT_FOUND:
                    return False
                current = runtime.gate(dispose_op_id)
                final = controller.apply(current.intent)
    except Exception:
        return False

    if final is None or getattr(final, "state", None) != "disposed":
        return False

    # 容器和运行目录清理确认后，必须向真实 ResourceHost 停止资源组并确认释放。
    if not binding.stopped:
        binding.stop()
    runtime.application.register_observation(dispose_op_id, actor=snapshot.actor)
    return True


def _release_cached_runtime(runtime, environment_id: str, binding) -> None:
    controller = getattr(runtime, "_controller", None)
    if controller is None:
        return
    runtimes = getattr(controller, "_runtimes", None)
    if not isinstance(runtimes, dict):
        return
    cached = runtimes.pop(environment_id, None)
    if cached is not None:
        try:
            cached.close(stopped_process_binding=binding.binding)
        except Exception:
            pass


def _cleanup_local_artifacts_after_release(runtime, environment_id: str, open_operation_id: str | None) -> None:
    """在 ResourceHost 确认资源释放后，清理本机残留运行目录并同步更新 journal。"""
    if runtime.registry.registration is None:
        return
    lifecycle_mod = import_module("services.dev-runner.workspace_development_lifecycle")
    journal_mod = import_module("services.dev-runner.workspace_development_journal")
    with runtime.resources.admitted() as storage:
        env_dir = storage.workspace_root / "runtime-environments" / environment_id
        if env_dir.exists():
            holder = SimpleNamespace(
                spec=SimpleNamespace(environment_id=environment_id),
                runtime_directory=env_dir,
            )
            lifecycle_mod._remove_environment_data(
                holder, storage, open_operation_id or environment_id, lambda _op: None,
            )
        journal = journal_mod.WorkspaceDevelopmentJournal(storage)
        if journal.read_environment(environment_id) is None:
            return
        now_iso = datetime.now(UTC).isoformat()
        with journal.environment(environment_id) as session:
            env = session.read_environment()
            op_ids = {item for item in (open_operation_id, env.get("pending_operation_id") if env else None) if item}
            if env is not None and env.get("state") != "disposed":
                updated_env = dict(env)
                updated_env.update({
                    "state": "disposed",
                    "physical_state": "removed",
                    "pending_operation_id": None,
                    "updated_at": now_iso,
                })
                session.write_environment(updated_env)
            for op_id in sorted(op_ids):
                op = session.read_operation(op_id)
                if op is not None and op.get("operation_state") in {"pending", "unknown"}:
                    updated_op = dict(op)
                    is_dispose = op.get("action") == "dispose"
                    updated_op.update({
                        "phase": "reconciled",
                        "operation_state": "succeeded" if is_dispose else "failed",
                        "failure_code": None if is_dispose else "task_cancelled",
                        "updated_at": now_iso,
                        "closed_at": now_iso,
                    })
                    session.write_operation(updated_op)


def _cancel_without_reservation(runtime, snapshot: _CancellationSnapshot, control_command_id: str, client) -> None:
    if runtime.registry.registration is not None:
        journal_mod = import_module("services.dev-runner.workspace_development_journal")
        with runtime.resources.admitted() as storage:
            journal = journal_mod.WorkspaceDevelopmentJournal(storage)
            has_journal = (
                journal.operation(snapshot.prepare_operation_id) is not None
                or journal.read_environment(snapshot.environment_id) is not None
            )
        if has_journal:
            dispose_op_id = _ensure_dispose_operation(runtime, snapshot)
            if dispose_op_id is not None:
                result = runtime.execute(dispose_op_id)
                if result.get("state") != "succeeded":
                    raise WorkspaceDevelopmentError("workspace_development_stop_unconfirmed")
                return
            if snapshot.open_operation_id is not None:
                result = runtime.execute(snapshot.open_operation_id)
                if result.get("state") not in {"succeeded", "failed"}:
                    raise WorkspaceDevelopmentError("workspace_development_stop_unconfirmed")
                refreshed = _load_snapshot(runtime, snapshot.environment_id, control_command_id)
                dispose_op_id = _ensure_dispose_operation(runtime, refreshed)
                if dispose_op_id is not None:
                    dispose_res = runtime.execute(dispose_op_id)
                    if dispose_res.get("state") != "succeeded":
                        raise WorkspaceDevelopmentError("workspace_development_stop_unconfirmed")
                return

    runner_id, runner_generation = _runner_identity_for_unstarted(runtime)
    with UnitOfWork(runtime.engine) as uow:
        cancel_unstarted_development_operation_in_uow(
            uow,
            snapshot.environment_id,
            control_command_id=control_command_id,
            runner_id=runner_id,
            runner_generation=runner_generation,
        )
    if snapshot.open_operation_id is not None and client is not None:
        best_effort_cancel_workflows(client, ("engineering-" + snapshot.open_operation_id,))


def _stop_and_verify_reservation(runtime, snapshot: _CancellationSnapshot, binding) -> bool:
    """向真实 ResourceHost 查询并停止预留，返回是否已通过优雅 dispose 完成数据库收口。"""
    if binding.stopped and _reservation_already_released(runtime, snapshot.prepare_operation_id):
        return False

    dispatcher = binding.dispatcher
    reservation_id = binding.request.resources.identity.reservation_id
    try:
        receipt = dispatcher.runner.query(reservation_id)
    except (OSError, TimeoutError):
        dispatcher._hold(reservation_id, "orphaned")
        raise

    if receipt is None:
        if binding.path.exists() or binding.socket.parent.exists():
            raise ValueError("workspace_development_stop_unconfirmed")
        dispatcher.deliver(reservation_id)
        binding.stop()
        return False

    if receipt.state == "accepted":
        binding.stop()
        return False

    if receipt.state in {"stopped", "closed_unstarted"}:
        allocation = dispatcher.reconcile(reservation_id, receipt=receipt)
        if allocation.state != "released":
            binding.stop()
        else:
            binding.stopped = True
        return False

    # receipt.state 处于 running / launching / unknown：优先走优雅 dispose，不适用时向 ResourceHost 强制停止。
    if _try_graceful_dispose(runtime, snapshot, binding):
        return True
    binding.stop()
    return False


def cancel_development_environment(
    runtime,
    environment_id: str,
    *,
    control_command_id: str,
    client=None,
) -> None:
    """在任务取消期间停止并清理单个开发环境；宿主失联或停止未确认时抛出异常保持阻塞。"""
    snapshot = _load_snapshot(runtime, environment_id, control_command_id)
    binding = runtime.resources.development_reservation(snapshot.prepare_operation_id)
    if binding is None:
        _cancel_without_reservation(runtime, snapshot, control_command_id, client)
        return

    gracefully_settled = _stop_and_verify_reservation(runtime, snapshot, binding)
    if gracefully_settled:
        return

    _release_cached_runtime(runtime, environment_id, binding)
    _cleanup_local_artifacts_after_release(runtime, environment_id, snapshot.open_operation_id)
    with UnitOfWork(runtime.engine) as uow:
        settle_cancelled_development_environment_in_uow(
            uow,
            environment_id,
            control_command_id=control_command_id,
        )
    if snapshot.open_operation_id is not None and client is not None:
        best_effort_cancel_workflows(client, ("engineering-" + snapshot.open_operation_id,))
