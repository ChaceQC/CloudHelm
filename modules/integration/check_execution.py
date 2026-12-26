"""Worker 按原命令查询构建和结果。恢复时只补录已存在的证据。"""

from importlib import import_module
from pathlib import Path
import re

from dbos import DBOS
from sqlalchemy import and_, or_, select

from database.connection import BusinessPools
from database.uow import UnitOfWork
from modules.collaboration.autopilot import enqueue_autopilot
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.tables import tasks as tasks_table
from modules.delivery.commands import accept_build
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_recipe import build_runtime
from modules.delivery.target_build import resolve_build_runner
from modules.execution.node_checks import recover_node_check
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.integration.merge_builds import read_snapshot_bytes
from modules.integration.product_checks import final_inputs, last_check, record_check
from modules.integration.verification import VerificationApplication
from modules.integration.verification_cleanup import latest_final_checks
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.engineering_enqueuers import build_enqueuer
from packages.contracts.deployments.requests import CreateReleaseRequest
from packages.contracts.integration.product_checks import CandidateConfiguration, FinalCheckRequest
from packages.contracts.integration.verification import VERIFICATION_SCHEMA, FinalizeVerificationRequest
from packages.contracts.releases.build_requests import RequestBuildRequest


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
        if isinstance(run.request, FinalCheckRequest):
            # 原请求在资源回收后登记。按它取回或生成报告，不能重跑四阶段。
            request = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.event_id == "report-input-" + run.command_id,
                event_log.c.command_id == run.command_id, event_log.c.project_id == run.project_id))
            if request:
                lock_task_access(uow, actor, run.task_id, "operation.query")
        else:
            project = AuthoritativeResource(run.project_id, "project", run.project_id)
            authorize_current(uow, actor, project, "resource.read")
            authorize_current(uow, actor, project, "project.manage")
            result = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.project_id == run.project_id, event_log.c.event_type == "release.runtime_verified",
                event_log.c.aggregate_id == run.operation_id))
            if result:
                return dict(state="succeeded", release_request=CreateReleaseRequest.model_validate(result["release_request"]))
    if request:
        verifier = VerificationApplication(runtime.engine, runtime.control_engine, Path(__file__).resolve().parents[2])
        report = verifier.finalize(actor, run.task_id, FinalizeVerificationRequest.model_validate(request),
                                   idempotency_key=run.command_id + "-report")
        return _report_result(verifier.query(actor, run.task_id, report.report_id))
    if isinstance(run.request, FinalCheckRequest):
        from modules.integration.final_verification import finish_verification_group

        if not run.reservation_id:
            return dict(state="failed", reason_code="verification_round_interrupted")
        if run.stage != "cleanup":
            progress("cleanup")
        if not recover_node_check(runtime.resources, run, progress):
            finish_verification_group(runtime.resources, dict(
                operation_id=run.operation_id, storage=None, deadline=None), run.reservation_id)
        return dict(state="failed", reason_code="verification_round_interrupted")
    if not recover_node_check(runtime.resources, run, progress):
        from modules.delivery.release_validation import stop_validation_group

        group = runtime.resources.binding(operation_id=run.operation_id, storage=None, deadline=None, start=False)
        if group is not None:
            stop_validation_group(group)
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
            return dict(state="failed", reason_code="final_build_failed"), None
        return dict(state="unknown", reason_code="final_build_unconfirmed"), None
    return None, view


def execute_check(runtime, command_id):
    with UnitOfWork(runtime.control_engine) as uow:
        run = last_check(uow.connection, event_log.c.command_id == command_id)
        final = isinstance(run.request, FinalCheckRequest)
        cleaning = final and run.state == "unknown" and run.stage == "cleanup"
        if run.state not in {"queued", "running"} and not cleaning:
            return run.state
        actor = actor_for_command(uow, command_id)
        if final and run.stage in {"queued", "building"}:
            project_actor = actor_for_command(uow, command_id + "-project")

    def progress(stage, *, report_request=None, **changes):
        nonlocal run
        next_run = run.model_copy(update={"sequence": run.sequence + 1, "stage": stage, "state": "running", **changes})
        with UnitOfWork(runtime.engine) as uow:
            if report_request:
                append_event(uow.connection, event_id="report-input-" + command_id,
                    command_id=command_id, project_id=run.project_id, aggregate_kind="verification",
                    aggregate_id=command_id, aggregate_version=1, event_type="verification.ready_for_report",
                    schema_version=VERIFICATION_SCHEMA, payload=report_request)
            record_check(uow, next_run)
            if runtime.client is not None and next_run.state in {"succeeded", "failed", "unknown"} and not (
                    final and next_run.state == "unknown" and next_run.stage == "cleanup"):
                task_row = uow.connection.execute(select(tasks_table).where(
                    tasks_table.c.task_id == run.task_id, tasks_table.c.deleted_at.is_(None),
                ).with_for_update()).mappings().one_or_none()
                if final and task_row is not None:
                    from modules.collaboration.autopilot_completion import enqueue_after_cleanup_in_uow

                    resumed = enqueue_after_cleanup_in_uow(uow, runtime.client, task_row, command_id)
                    if not resumed and task_row["state"] == "active" and not task_row["ordinary_progress_closed"]:
                        enqueue_autopilot(
                            uow, runtime.client, "task.after_final_check",
                            run.task_id, command_id, f"auto-after-final-check-{command_id}",
                        )
                elif (not final and next_run.state == "succeeded" and task_row is not None
                        and task_row["state"] == "completed" and task_row["cancel_requested_at"] is None):
                    enqueue_autopilot(
                        uow, runtime.client, "task.after_release_check",
                        run.task_id, command_id, f"auto-after-release-check-{command_id}",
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
            result, build = _await_build(runtime, run)
            if not result:
                fixed = build.record.fixed_inputs
                spec = build_runtime(fixed.definition, build.content.artifacts)
                configuration = CandidateConfiguration(
                    commit=fixed.candidate.candidate_commit, compose_path=fixed.definition.compose.path,
                    inputs=spec.runtime_inputs(),
                )
                run = run.model_copy(update={"configuration": configuration})
                skip_verification = fixed.definition.acceptance.mode == "none"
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
                        operation_id=run.operation_id, project_actor=project_actor, engineering=runtime, progress=progress)
                    result = _report_result(view)
        else:
            from modules.delivery.release_validation import validate_release

            release = validate_release(runtime, actor=actor,
                operation_id=run.operation_id, build_operation_id=run.build_operation_id, report_id=run.report_id,
                progress=progress)
            result = dict(state="succeeded", release_request=release)
    except Exception as error:
        code = getattr(error, "code", None) or getattr(error, "category", None)
        if type(error) is ValueError and str(error).startswith(("engineering_", "resource_")):
            code = str(error)
        if not isinstance(code, str) or not re.fullmatch("[a-z][a-z0-9_]{0,95}", code):
            code = "validation_execution_error"
        uncertain = code.endswith(("_unconfirmed", "_reconciliation_required", "_requires_reconciliation", "_unknown"))
        if final and run.reservation_id and (run.stage in {"cleaning", "cleanup"} or code in {
            "verification_resource_stop_unconfirmed", "verification_cleanup_unconfirmed",
            "verification_round_reconciliation_required", "runner_check_unconfirmed", "runner_check_stop_unconfirmed",
        }):
            progress("cleanup", state="unknown", reason_code=code)
            return run.state
        result = dict(state="unknown" if uncertain else "failed", reason_code=code)
    progress(run.stage, **result)
    return run.state


def maintain_verification_cleanup(runtime):
    """只核对中断的验收，不重新提交构建、运行测试或生成报告。"""
    checks = latest_final_checks()
    state, stage = checks.c.payload["state"].astext, checks.c.payload["stage"].astext
    with UnitOfWork(runtime.control_engine) as uow:
        commands = uow.connection.execute(select(checks.c.command_id, state).where(or_(
            and_(state == "unknown", stage == "cleanup"),
            and_(state == "running", checks.c.payload["reservation_id"].astext.is_not(None),
                 stage.not_in(("queued", "building", "reporting"))),
        )).order_by(checks.c.created_at, checks.c.command_id).limit(16)).all()
    recovered = 0
    for command_id, current in commands:
        if current == "running":
            # Worker 可能在写入清理结果前退出。原工作流仍在执行或等待 DBOS 恢复时不抢先停止实例。
            workflow = DBOS.get_workflow_status("engineering-" + command_id)
            if workflow is not None and workflow.status in {"ENQUEUED", "PENDING", "DELAYED"}:
                continue
        execute_check(runtime, command_id)
        recovered += 1
    return recovered
