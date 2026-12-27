"""登记集成返工，按项目次数和工作项依赖派发下一轮开发。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from sqlalchemy import func, select

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.agent_runtime.registration import active_work_item_run
from modules.common.text_safety import safe_context_text
from modules.agent_runtime.tables import agent_sessions
from modules.collaboration.task_entry import agent_starter
from modules.agent_runtime.agent_start import start_work_item_run
from modules.agent_runtime.agent_waits import has_open_agent_wait
from modules.workspaces.handoff_gates import has_active_handoff
from modules.tasks.autopilot import task_is_current
from modules.tasks.command_support import TaskCommandContext, lock_task_access
from modules.collaboration.rework import record_feedback_in_uow
from modules.tasks.tables import work_items
from modules.orchestration.integration_rework import (
    integration_failure_sources,
    short_hash,
    withdraw_failed_entry,
)
from modules.projects.tables import project_deliveries, projects
from modules.workflow.autopilot import AutopilotContext
from modules.common.outcomes import AutopilotOutcome
from modules.workflow.tables import autopilot_jobs
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import IntegrationAttempt, MergeQueueEntry
from packages.contracts.integration.product_checks import ProductCheck
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.projects.settings import CollaborationMode
from packages.contracts.tasks.requests import TaskBudget
from packages.contracts.workflow.commands import ProjectTaskResult

AUTO_REWORK_QUEUED_CODE = "auto_rework_queued"


def auto_rework_attempts_used(connection, task: Mapping[str, Any]) -> int:
    count = connection.scalar(select(func.count()).select_from(autopilot_jobs).where(
        autopilot_jobs.c.subject_kind == "task",
        autopilot_jobs.c.subject_id == task["task_id"],
        autopilot_jobs.c.expected_control_revision == task["control_revision"],
        autopilot_jobs.c.expected_input_validity_revision == task["input_validity_revision"],
        autopilot_jobs.c.state == "waiting_external",
        autopilot_jobs.c.reason_code == AUTO_REWORK_QUEUED_CODE,
    ))
    return int(count or 0)


def project_rework_limit(connection, project_id: str) -> int:
    limit = connection.scalar(select(projects.c.max_auto_rework_attempts).where(
        projects.c.project_id == project_id,
    ))
    return int(limit) if limit is not None else 0


def _resolve_rework_budget(
    connection,
    task: Mapping[str, Any],
) -> tuple[str | None, int, int, bool]:
    """解析任务的返工次数与上限；关联故障的修复任务继承并共享事故级返工限额。"""
    from modules.operations.repair_tables import incident_repairs
    from modules.operations.response_tables import incident_remediation_states

    task_id = task["task_id"]
    task_used = auto_rework_attempts_used(connection, task)
    delivery = connection.execute(
        select(project_deliveries.c.incident_id, project_deliveries.c.rework_limit).where(
            project_deliveries.c.task_id == task_id,
        )
    ).mappings().one_or_none()
    incident_id = delivery["incident_id"] if delivery is not None else None
    delivery_limit = (
        int(delivery["rework_limit"])
        if delivery is not None and delivery["rework_limit"] is not None
        else None
    )
    if incident_id is None:
        incident_id = connection.scalar(
            select(incident_repairs.c.incident_id).where(incident_repairs.c.task_id == task_id)
        )
    if incident_id is None:
        limit = delivery_limit if delivery_limit is not None else project_rework_limit(connection, task["project_id"])
        return None, task_used, limit, task_used >= limit

    state = connection.execute(
        select(
            incident_remediation_states.c.rework_attempts_used,
            incident_remediation_states.c.rework_attempts_limit,
        )
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if state is not None:
        used = max(int(state["rework_attempts_used"]), task_used)
        limit = int(state["rework_attempts_limit"])
        exhausted = used >= limit or (delivery_limit is not None and task_used >= delivery_limit)
        return str(incident_id), used, limit, exhausted

    limit = delivery_limit if delivery_limit is not None else project_rework_limit(connection, task["project_id"])
    return str(incident_id), task_used, limit, task_used >= limit


def _ready_targets(connection, task, work_item_ids):
    targets = []
    rows = connection.execute(select(
        work_items.c.work_item_id, work_items.c.owner_session_id, work_items.c.state, work_items.c.blocked_reason,
        agent_sessions.c.state.label("session_state"), agent_sessions.c.version, agent_sessions.c.deleted_at,
    ).outerjoin(agent_sessions, agent_sessions.c.session_id == work_items.c.owner_session_id).where(
        work_items.c.task_id == task["task_id"], work_items.c.declaration_id == task["declaration_id"],
        work_items.c.work_item_id.in_(work_item_ids),
    ).order_by(work_items.c.work_item_id))
    for row in rows:
        if row.blocked_reason == "rework_needs_decision":
            return AutopilotOutcome("waiting_user", "auto_rework_limit_reached")
        if row.state != "ready" or row.deleted_at is not None or row.session_state not in {"idle", "paused"}:
            continue
        if active_work_item_run(connection, task["task_id"], row.work_item_id, row.owner_session_id):
            continue
        if not has_open_agent_wait(connection, task["task_id"], row.work_item_id):
            targets.append((row.work_item_id, row.owner_session_id, row.version))
    return targets


def _format_rework_message(
    reason_title: str, details: Sequence[str], *, attempt_no: int, max_attempts: int,
) -> str:
    lines = [f"【自动返工 第 {attempt_no}/{max_attempts} 次】{reason_title}"]
    lines.extend(safe_context_text(line.strip()) for line in details if line and line.strip())
    lines.append(
        "请根据上述失败检查项、日志片段和变更范围修改代码，仅修改当前工作项允许的 writable_globs，"
        "完成必要自检后重新提交有效候选版本。"
    )
    message = "\n".join(lines).replace("\x00", "")
    return message if len(message) <= 3800 else message[:3799] + "…"


def trigger_auto_rework(
    ctx: AutopilotContext,
    *,
    trigger_id: str,
    reason_title: str,
    details: Sequence[str],
    target_work_item_ids: Sequence[str],
    failure: CompositionView | IntegrationAttempt | ProductCheck | None = None,
    merge_entry: MergeQueueEntry | None = None,
    report: VerificationReport | None = None,
    delivery_config: bool = False,
) -> AutopilotOutcome:
    guidance = list(details)
    incident_id: str | None = None
    project_id = ctx.project_id
    with UnitOfWork(ctx.runtime.engine) as uow:
        task, auth = lock_task_access(uow, ctx.actor, ctx.subject_id, "task.command")
        project_id = task["project_id"]
        if auth.envelope.permission_revision != ctx.expected_permission_revision:
            return AutopilotOutcome("waiting_user", "permission_revision_changed")
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_user", "workspace_handoff_active")
        incident_id, used, limit, exhausted = _resolve_rework_budget(uow.connection, task)
        # 人工测试已在提交结论时登记返工。集成失败则先保留证据，即使次数用完也能交给用户处理。
        if failure is not None:
            envelope = get_by_id(uow.connection, ctx.source_command_id).envelope
            context = TaskCommandContext(uow, ctx.actor, task, auth, envelope)
            sources = integration_failure_sources(
                context, failure, merge_entry, report, target_work_item_ids, reason_title, guidance,
                delivery_config=delivery_config and not exhausted,
            )
            if not sources:
                return AutopilotOutcome("completed", "integration_attempt_not_current")
            for source in sources:
                record_feedback_in_uow(context, source)
            if merge_entry is not None:
                withdraw_failed_entry(context, merge_entry, ctx.runtime.client)
            target_work_item_ids = tuple(source["work_item_id"] for source in sources)

        if exhausted:
            if incident_id is not None:
                from modules.operations.remediation import on_repair_rework_limit_reached_in_uow

                on_repair_rework_limit_reached_in_uow(
                    uow.connection,
                    client=ctx.runtime.client,
                    project_id=project_id,
                    incident_id=incident_id,
                    task_id=task["task_id"],
                    used=used,
                    limit=limit,
                    command_id=ctx.source_command_id,
                    trigger_kind="repair_rework_limit",
                )
            return AutopilotOutcome("waiting_user", "auto_rework_limit_reached")
        targets = _ready_targets(uow.connection, task, target_work_item_ids)
        if isinstance(targets, AutopilotOutcome):
            if incident_id is not None and targets.reason_code == "auto_rework_limit_reached":
                from modules.operations.remediation import on_repair_rework_limit_reached_in_uow

                on_repair_rework_limit_reached_in_uow(
                    uow.connection,
                    client=ctx.runtime.client,
                    project_id=project_id,
                    incident_id=incident_id,
                    task_id=task["task_id"],
                    used=used,
                    limit=limit,
                    command_id=ctx.source_command_id,
                    trigger_kind="repair_rework_limit",
                )
            return targets
        if not targets:
            return AutopilotOutcome("waiting_user", "auto_rework_target_unavailable")

    message = _format_rework_message(reason_title, guidance, attempt_no=used + 1, max_attempts=limit)
    starter = agent_starter(ctx)
    queued_any = False
    for item_id, session_id, session_version in targets:
        outcome = start_work_item_run(
            ctx, starter, item_id, role="developer",
            session_id=session_id, expected_session_version=session_version,
            idempotency_key=f"auto-rework-{short_hash(trigger_id + ':' + item_id)}",
            human_message=message, queued_code=AUTO_REWORK_QUEUED_CODE,
        )
        if outcome.reason_code != AUTO_REWORK_QUEUED_CODE:
            if incident_id is not None and outcome.state == "waiting_user":
                from modules.operations.remediation import on_repair_rework_limit_reached_in_uow

                with UnitOfWork(ctx.runtime.engine) as uow:
                    on_repair_rework_limit_reached_in_uow(
                        uow.connection,
                        client=ctx.runtime.client,
                        project_id=project_id,
                        incident_id=incident_id,
                        task_id=ctx.subject_id,
                        used=used,
                        limit=limit,
                        command_id=ctx.source_command_id,
                        trigger_kind="repair_blocked",
                        detail=outcome.reason_code,
                    )
            return outcome
        queued_any = True
    if queued_any and incident_id is not None:
        from modules.operations.remediation import record_rework_attempt_in_uow

        with UnitOfWork(ctx.runtime.engine) as uow:
            record_rework_attempt_in_uow(
                uow.connection,
                incident_id=incident_id,
                workflow_id=ctx.workflow_id,
                used=used + 1,
            )
    return AutopilotOutcome("waiting_external", AUTO_REWORK_QUEUED_CODE)


def accept_deployment_code_rework_in_uow(
    uow: UnitOfWork,
    actor,
    *,
    project_id: str,
    command_id: str,
    authorization,
    source_id: str,
    commit: str,
    target_branch: str,
    binding_id: str,
    title: str,
    goal: str,
    budget: TaskBudget,
    writable_globs: tuple[str, ...],
    protected_globs: tuple[str, ...],
    checks,
    human_mode: Literal["required", "disabled"],
    skip_allowed: bool,
    collaboration_mode: CollaborationMode,
    client=None,
) -> ProjectTaskResult:
    """在调用方事务内受理部署代码修复任务：登记提交起点、绑定任务输入、启动并记录交付关联。"""
    from modules.collaboration.project_inputs import create_bound_task
    from modules.collaboration.repair_source import register_task_commit
    from modules.projects.deliveries import record_delivery

    db = uow.connection
    now = db.scalar(select(func.clock_timestamp()))
    source_ref = register_task_commit(
        db, project_id, source_id, commit, now, authorization.envelope,
    )
    project_rev = int(db.scalar(select(projects.c.revision).where(
        projects.c.project_id == project_id,
    )))
    created = create_bound_task(
        uow,
        actor,
        project_id,
        project_rev,
        command_id,
        source_ref,
        checks,
        title=title,
        goal=goal,
        budget=budget,
        paths=writable_globs,
        protected_globs=protected_globs,
        target_branch=target_branch,
        human_test=human_mode,
        skip_allowed=skip_allowed,
        mode=collaboration_mode,
        client=client,
    )
    record_delivery(
        db,
        project_id,
        command_id,
        created.task.task_id,
        "deployment_rework",
        source_ref,
        target_branch,
        binding_id=binding_id,
    )
    return created
