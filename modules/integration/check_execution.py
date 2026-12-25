"""Worker 按原命令查询构建和结果。恢复时只补录已存在的证据。"""

from importlib import import_module
from pathlib import Path
import re

from sqlalchemy import select

from database.connection import BusinessPools
from database.uow import UnitOfWork
from modules.collaboration.autopilot import enqueue_autopilot
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.tables import tasks as tasks_table
from modules.delivery.commands import accept_build
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.target_build import resolve_build_runner
from modules.execution.node_checks import recover_node_check
from modules.identity.actors import actor_for_command
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.product_checks import final_inputs, last_check, record_check
from modules.integration.verification import VerificationApplication
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import build_enqueuer
from packages.contracts.p1.build_requests import RequestBuildRequest
from packages.contracts.p1.delivery_requests import CreateReleaseRequest
from packages.contracts.p2.product_checks import FinalCheckRequest
from packages.contracts.p2.verification import FinalizeVerificationRequest


def _submit_build(runtime, run, actor):
    with UnitOfWork(runtime.control_engine) as uow:
        task, _ = lock_task_access(uow, actor, run.task_id, "operation.request")
        entry, snapshot = final_inputs(uow.connection, task, run.request)
        declaration = read_declaration(uow.connection, task)
        target = resolve_build_runner(task["project_id"], connection=uow.connection)
        platform = target.platform if target is not None else "linux/amd64"
    definitions = import_module("services.dev-runner.engineering_definition")
    with runtime.registry.admit(0) as storage:
        files = read_snapshot_bytes(runtime, storage, entry, snapshot)
        definition = definitions.definition_for_candidate(
            files,
            declaration.acceptance_assets_ref,
            platform=platform,
        )
    request = RequestBuildRequest(expected_version=run.request.expected_version,
        expected_control_revision=entry.control_revision,
        expected_input_validity_revision=entry.input_validity_revision,
        candidate_id=snapshot.candidate_id, input_set_ref=entry.source_input_set_ref, definition=definition)
    with UnitOfWork(runtime.engine) as uow:
        current, _ = lock_task_access(uow, actor, run.task_id, "operation.request")
        final_inputs(uow.connection, current, run.request)
        result = accept_build(uow, actor, run.task_id, request, idempotency_key="final-" + run.command_id,
                              enqueue_operation=build_enqueuer(runtime.client)).body
        if result.operation_id is None:
            raise TaskBoundaryError(result.code)
        run = run.model_copy(update=dict(stage="building", state="running", sequence=run.sequence + 1,
                                         build_operation_id=result.operation_id))
        record_check(uow, run)
    return run


def _report_result(view):
    if view.usable:
        state, reason = "succeeded", None
    elif view.report.evidence.result in {"unknown", "not_run"}:
        state, reason = "unknown", "verification_result_unknown"
    else:
        state, reason = "failed", view.reason_code
    return dict(state=state, report_id=view.report.report_id, reason_code=reason,
                passed_count=len(view.report.passed_check_ids), failed_count=len(view.report.failed_check_ids))


def _recover(runtime, run, actor, progress):
    request = None
    with UnitOfWork(runtime.control_engine) as uow:
        lock_task_access(uow, actor, run.task_id, "operation.query")
        if isinstance(run.request, FinalCheckRequest):
            # 原请求在资源回收后登记。按它取回或生成报告，不能重跑四阶段。
            request = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.event_id == "report-input-" + run.command_id,
                event_log.c.command_id == run.command_id, event_log.c.project_id == run.project_id))
        else:
            result = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.project_id == run.project_id, event_log.c.event_type == "release.runtime_verified",
                event_log.c.event_id == "artifact-runtime-" + run.command_id))
            if result:
                return dict(state="succeeded", release_request=CreateReleaseRequest.model_validate(result["release_request"]))
    if request:
        verifier = VerificationApplication(runtime.engine, runtime.control_engine, Path(__file__).resolve().parents[2])
        report = verifier.finalize(actor, run.task_id, FinalizeVerificationRequest.model_validate(request),
                                   idempotency_key=run.command_id + "-report")
        return _report_result(verifier.query(actor, run.task_id, report.report_id))
    node = recover_node_check(runtime.resources, run, progress)
    if isinstance(run.request, FinalCheckRequest):
        from modules.integration.final_verification import finish_verification_group

        if not node:
            prefix = import_module("services.dev-runner.candidate_verification").CandidateVerification.operation_prefix
            finish_verification_group(runtime.resources, dict(key=prefix + run.command_id, task_id=run.task_id,
                command_id=run.command_id, storage=None, deadline=None))
        return dict(state="failed", reason_code="verification_round_interrupted")
    return dict(state="unknown", reason_code="validation_interrupted")


def _await_build(runtime, run):
    # 构建在 engineering 队列执行。等待期间不持有业务事务和连接。
    try:
        runtime.client.retrieve_workflow("engineering-" + run.build_operation_id).get_result(polling_interval_sec=2)
    except Exception:
        # 以已登记的原操作回执为准，不按 DBOS 返回值推断构建成功。
        pass
    with UnitOfWork(runtime.control_engine) as uow:
        _, record = read_build_intent(uow.connection, run.build_operation_id)
        view = build_view(uow.connection, record)
    if view.state != "succeeded":
        if view.state == "failed":
            return dict(state="failed", reason_code="final_build_failed"), record
        return dict(state="unknown", reason_code="final_build_unconfirmed"), record
    return None, record


def execute_check(runtime, command_id):
    with UnitOfWork(runtime.control_engine) as uow:
        run = last_check(uow.connection, event_log.c.command_id == command_id)
        if run.state not in {"queued", "running"}:
            return run.state
        actor = actor_for_command(uow, command_id)
        project_actor = actor_for_command(uow, command_id + "-project")
        final = isinstance(run.request, FinalCheckRequest)
        if not final:
            resource_actor = actor_for_command(uow, command_id + "-resources")

    def progress(stage, *, report_request=None, **changes):
        nonlocal run
        next_run = run.model_copy(update={"sequence": run.sequence + 1, "stage": stage, "state": "running", **changes})
        with UnitOfWork(runtime.engine) as uow:
            if report_request:
                append_event(uow.connection, event_id="report-input-" + command_id,
                    command_id=command_id, project_id=run.project_id, aggregate_kind="verification",
                    aggregate_id=command_id, aggregate_version=1, event_type="verification.ready_for_report",
                    schema_version="p2-verification-r1", payload=report_request)
            record_check(uow, next_run)
            if runtime.client is not None and next_run.state in {"succeeded", "failed", "unknown"}:
                task_row = uow.connection.execute(select(
                    tasks_table.c.state, tasks_table.c.is_internal,
                    tasks_table.c.deleted_at, tasks_table.c.cancel_requested_at,
                    tasks_table.c.ordinary_progress_closed,
                ).where(tasks_table.c.task_id == run.task_id)).mappings().one_or_none()
                if (final and task_row is not None and task_row["deleted_at"] is None
                        and not task_row["is_internal"] and task_row["state"] == "active"
                        and task_row["cancel_requested_at"] is None
                        and not task_row["ordinary_progress_closed"]):
                    enqueue_autopilot(
                        uow, runtime.client, "task.after_final_check",
                        run.task_id, command_id, f"auto-after-final-check-{command_id}",
                    )
                elif (not final and next_run.state == "succeeded" and task_row is not None
                        and task_row["deleted_at"] is None and not task_row["is_internal"]
                        and task_row["state"] == "completed"
                        and task_row["cancel_requested_at"] is None):
                    enqueue_autopilot(
                        uow, runtime.client, "task.after_release_check",
                        run.task_id, command_id + "-project", f"auto-after-release-check-{command_id}",
                    )
        run = next_run

    try:
        if run.stage not in {"queued", "building"}:
            result = _recover(runtime, run, actor, progress)
        elif final:
            from modules.integration.final_verification import run_final_verification
            from modules.integration.merge_validity import task_acceptance_mode

            if not run.build_operation_id:
                run = _submit_build(runtime, run, actor)
            result, build_record = _await_build(runtime, run)
            if not result:
                skip_verification = build_record.fixed_inputs.definition.acceptance.mode == "none"
                if not skip_verification:
                    with UnitOfWork(runtime.control_engine) as uow:
                        task_row = uow.connection.execute(select(tasks_table).where(
                            tasks_table.c.task_id == run.task_id,
                        )).mappings().one()
                        skip_verification = task_acceptance_mode(uow.connection, task_row) == "none"
                if skip_verification:
                    # acceptance.mode == "none" 时完成最终构建即结束检查，不启动独立验收容器也不伪造报告。
                    result = dict(state="succeeded", report_id=None, reason_code=None, passed_count=1, failed_count=0)
                else:
                    view = run_final_verification(BusinessPools(runtime.engine, runtime.control_engine), actor,
                        run.task_id, run.build_operation_id, run.request.entry_id, command_id,
                        project_actor=project_actor, engineering=runtime, progress=progress)
                    result = _report_result(view)
        else:
            from modules.delivery.release_validation import validate_release

            release = validate_release(runtime, actor=actor, project_actor=project_actor, resource_actor=resource_actor,
                operation_id=command_id, build_operation_id=run.build_operation_id, report_id=run.report_id,
                progress=progress)
            result = dict(state="succeeded", release_request=release)
    except Exception as error:
        code = getattr(error, "code", None) or getattr(error, "category", None)
        if type(error) is ValueError and str(error).startswith(("engineering_", "resource_")):
            code = str(error)
        if not isinstance(code, str) or not re.fullmatch("[a-z][a-z0-9_]{0,95}", code):
            code = "validation_execution_error"
        uncertain = code.endswith(("_unconfirmed", "_reconciliation_required", "_requires_reconciliation", "_unknown"))
        result = dict(state="unknown" if uncertain else "failed", reason_code=code)
    progress(run.stage, **result)
    return run.state
