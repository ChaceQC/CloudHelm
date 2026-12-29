"""单次交付进度查询：汇总开发、构建、发布验证、环境部署、故障关联与可执行动作。"""

from __future__ import annotations

from sqlalchemy import and_, func, or_, select
from sqlalchemy.engine import Engine

from database.json_access import json_bool, json_path, json_text
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.builds.tables import build_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import task_resource
from modules.tasks.tables import task_declarations, tasks
from modules.queries.task_stage import classify_agent_run_outcome, initial_permission_attention
from modules.identity.actors import Actor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries
from modules.queries._delivery_progress_parts import (
    AUTOPILOT_REASON_RESUME,
    build_action_hints,
    load_build_step,
    load_deployments,
    load_related,
)
from modules.queries._helpers import (
    parse_task_workflow,
    resolve_delivery_workflow_stages,
    user_project_actions,
)
from modules.releases.tables import release_validations, releases
from modules.releases.validity import check_release_validity
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.handoff_tables import workspace_handoffs
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.queries.delivery_progress import DeliveryProgress, DeliveryStep


def _delivery(connection, project_id: str, delivery_id: str):
    d, t, td, m, r, rv = (
        project_deliveries.c,
        tasks.c,
        task_declarations.c,
        merge_queue.c,
        releases.c,
        release_validations.c,
    )
    s, a = agent_sessions.c, agent_runs.c
    active = a.state.in_(("queued", "running"))
    run = (
        select(a.run_id)
        .join(agent_sessions, s.session_id == a.session_id)
        .where(d.task_id.is_not(None), s.task_id == d.task_id, s.deleted_at.is_(None))
        .order_by(active.desc(), a.created_at.desc(), a.run_id.desc())
        .limit(1)
        .correlate(project_deliveries)
        .scalar_subquery()
    )
    entry = (
        select(m.entry_id)
        .where(d.task_id.is_not(None), m.project_id == project_id, m.task_id == d.task_id, m.state != "withdrawn")
        .order_by(m.position.desc())
        .limit(1)
        .correlate(project_deliveries)
        .scalar_subquery()
    )
    release_match = or_(
        and_(d.release_id.is_not(None), r.release_id == d.release_id),
        r.delivery_id == d.delivery_id,
        and_(d.task_id.is_not(None), r.task_id == d.task_id),
    )
    release = (
        select(r.release_id)
        .where(r.project_id == project_id, release_match)
        .order_by((r.release_id == d.release_id).desc(), r.created_at.desc(), r.release_id.desc())
        .limit(1)
        .correlate(project_deliveries)
        .scalar_subquery()
    )
    val_build = (
        select(rv.build_operation_id)
        .where(
            rv.project_id == project_id,
            or_(rv.delivery_id == d.delivery_id, and_(d.task_id.is_not(None), rv.task_id == d.task_id)),
        )
        .order_by(rv.created_at.desc(), rv.operation_id.desc())
        .limit(1)
        .correlate(project_deliveries)
        .scalar_subquery()
    )
    started_ev = event_log.alias("started_ev")
    started_build = (
        select(json_text(started_ev.c.payload, "build_operation_id"))
        .where(
            started_ev.c.project_id == project_id,
            started_ev.c.aggregate_kind == "delivery",
            started_ev.c.aggregate_id == d.delivery_id,
            started_ev.c.event_type == "delivery.started",
        )
        .order_by(started_ev.c.created_at.desc())
        .limit(1)
        .correlate(project_deliveries)
        .scalar_subquery()
    )
    attempt_expr = json_text(m.record_json, "attempt_id")
    row = connection.execute(
        select(
            project_deliveries,
            t.task_id.label("joined_task_id"),
            t.version,
            t.state,
            t.completion_report_id,
            t.control_revision,
            t.input_validity_revision,
            t.cancel_requested_at,
            td.declaration_json.label("declaration_json"),
            a.run_id,
            a.state.label("run_state"),
            a.created_at.label("run_created_at"),
            a.result_json.label("run_result_json"),
            m.entry_id,
            m.state.label("merge_state"),
            attempt_expr.label("attempt"),
            json_text(event_log.c.payload, "snapshot", "candidate_commit").label("integration_commit"),
            func.coalesce(d.release_id, r.release_id).label("resolved_release_id"),
            func.coalesce(d.source_revision_id, r.source_revision_id).label("resolved_source_revision_id"),
            func.coalesce(
                r.build_operation_id,
                val_build,
                started_build,
                json_text(m.record_json, "build_operation_id"),
            ).label("build_id"),
        )
        .select_from(
            project_deliveries.outerjoin(
                tasks,
                and_(t.task_id == d.task_id, t.project_id == project_id, t.deleted_at.is_(None)),
            )
            .outerjoin(
                task_declarations,
                and_(td.project_id == t.project_id, td.declaration_id == t.declaration_id),
            )
        )
        .outerjoin(agent_runs, a.run_id == run)
        .outerjoin(merge_queue, m.entry_id == entry)
        .outerjoin(event_log, event_log.c.event_id == attempt_expr)
        .outerjoin(releases, r.release_id == release)
        .where(d.project_id == project_id, d.delivery_id == delivery_id)
    ).one_or_none()
    if row is None or (row.task_id is not None and row.joined_task_id is None):
        raise TaskBoundaryError("delivery_not_found", status_code=404)
    return row


def _checks(connection, row):
    final_check = None
    configuration = None
    build_id = row.build_id

    if row.task_id is not None and row.attempt is not None:
        e = event_log.c
        check = connection.execute(
            select(
                json_text(e.payload, "operation_id").label("operation_id"),
                json_text(e.payload, "state").label("state"),
                json_text(e.payload, "stage").label("stage"),
                json_text(e.payload, "reason_code").label("code"),
                json_text(e.payload, "build_operation_id").label("build_id"),
                json_path(e.payload, "configuration").label("configuration"),
            )
            .where(
                e.project_id == row.project_id,
                e.aggregate_kind == "product_check",
                json_text(e.payload, "task_id") == row.task_id,
                json_text(e.payload, "request", "entry_id") == row.entry_id,
                json_text(e.payload, "request", "attempt_id") == row.attempt,
            )
            .order_by(e.created_at.desc(), e.aggregate_version.desc())
            .limit(1)
        ).one_or_none()
        if check is not None:
            resume = {"failed": "项目管理员检查失败原因后重试", "unknown": "执行器确认原验证结果"}
            final_check = DeliveryStep(
                kind="final_check",
                object_id=check.operation_id,
                state=check.state,
                action=check.stage,
                reason_code=check.code,
                resume_by=resume.get(check.state),
            )
            build_id = build_id or check.build_id
            if check.configuration and check.build_id == build_id and check.configuration["commit"] == row.integration_commit:
                configuration = check.configuration

    rv = release_validations.c
    val_filters = [rv.delivery_id == row.delivery_id]
    if build_id is not None:
        val_filters.append(rv.build_operation_id == build_id)
    if row.task_id is not None:
        val_filters.append(rv.task_id == row.task_id)
    if row.resolved_source_revision_id is not None and row.task_id is None:
        val_filters.append(rv.source_revision_id == row.resolved_source_revision_id)
    val_row = connection.execute(
        select(
            rv.operation_id,
            rv.state,
            rv.stage,
            rv.build_operation_id,
            rv.revoked_reason,
            json_text(rv.value_json, "reason_code").label("reason_code"),
        )
        .where(rv.project_id == row.project_id, or_(*val_filters))
        .order_by((rv.delivery_id == row.delivery_id).desc(), rv.created_at.desc(), rv.operation_id.desc())
        .limit(1)
    ).one_or_none()
    release_check = None
    if val_row is not None:
        resume_map = {
            "queued": "发布前运行验证已入队，等待验证节点执行",
            "running": "等待发布前运行验证完成",
            "failed": "项目管理员检查发布验证失败原因后重试",
            "revoked": "原发布验证已被撤销，请重新运行发布验证",
        }
        release_check = DeliveryStep(
            kind="release_check",
            object_id=val_row.operation_id,
            state=val_row.state,
            action=val_row.stage,
            reason_code=val_row.revoked_reason or val_row.reason_code,
            resume_by=resume_map.get(val_row.state),
        )
        build_id = build_id or val_row.build_operation_id

    if build_id is None and row.origin == "source_revision" and row.resolved_source_revision_id is not None:
        build_id = connection.scalar(
            select(build_runs.c.operation_id)
            .where(
                build_runs.c.project_id == row.project_id,
                build_runs.c.source_kind == "source_revision",
                build_runs.c.source_revision_id == row.resolved_source_revision_id,
            )
            .order_by(build_runs.c.accepted_at.desc(), build_runs.c.operation_id.desc())
            .limit(1)
        )

    build_step = load_build_step(connection, row.project_id, build_id)
    return final_check, release_check, build_id, build_step, configuration


def _lookup_push(connection, row):
    from modules.repositories.push import PUSH_ACCEPTED_EVENT, PUSH_FINISHED_EVENT, PUSH_UNKNOWN_EVENT

    if not row.integration_commit:
        return None, None
    accepted, progress = event_log.alias("intent"), event_log.alias("progress")
    intent = accepted.c.payload
    push = connection.execute(
        select(
            progress.c.aggregate_id,
            progress.c.event_type,
            json_text(progress.c.payload, "code").label("code"),
        )
        .select_from(accepted.join(progress, progress.c.aggregate_id == accepted.c.aggregate_id))
        .where(
            accepted.c.project_id == row.project_id,
            accepted.c.event_type == PUSH_ACCEPTED_EVENT,
            json_bool(intent, "project_destination"),
            json_text(intent, "source", "source_id") == row.source_id,
            json_text(intent, "source_branch") == row.target_branch,
            json_text(intent, "source_commit") == row.integration_commit,
        )
        .order_by(accepted.c.created_at.desc(), progress.c.aggregate_version.desc())
        .limit(1)
    ).one_or_none()
    if push is None:
        return None, DeliveryStep(
            kind="git_push",
            object_id=row.entry_id,
            state="waiting_user",
            reason_code="git_push_required",
            resume_by=f"将 {row.target_branch} 的合入提交推送到项目远端",
        )
    push_op_id = push.aggregate_id
    if push.event_type == PUSH_UNKNOWN_EVENT:
        return push_op_id, DeliveryStep(
            kind="git_push",
            object_id=push_op_id,
            state="waiting_user",
            reason_code=push.code,
            resume_by="核对原推送操作和远端分支",
        )
    if push.event_type == PUSH_FINISHED_EVENT:
        if push.code in (None, "git_push_succeeded", "push_succeeded"):
            return push_op_id, None
        return push_op_id, DeliveryStep(
            kind="git_push",
            object_id=push_op_id,
            state="failed",
            reason_code=push.code,
            resume_by="检查推送失败原因，修复后推送本次合入的提交",
        )
    return push_op_id, DeliveryStep(
        kind="git_push",
        object_id=push_op_id,
        state="waiting_external",
        resume_by="推送成功后自动开始发布验证",
    )


def _automatic_step(connection, row, pending_push_step: DeliveryStep | None):
    j = autopilot_jobs.c
    release_id = row.resolved_release_id
    if release_id:
        subject = or_(
            and_(j.subject_kind == "release", j.subject_id == release_id, j.action == "release.prepare_deployments"),
            and_(j.subject_kind == "delivery", j.subject_id == row.delivery_id),
        )
    elif row.task_id is None:
        subject = and_(j.subject_kind == "delivery", j.subject_id == row.delivery_id)
    else:
        task_subject = and_(
            j.subject_kind == "task",
            j.subject_id == row.task_id,
            j.expected_control_revision == row.control_revision,
            j.expected_input_validity_revision == row.input_validity_revision,
        )
        if row.state == "completed":
            task_subject = and_(task_subject, j.action.in_(("task.after_completed", "task.after_release_check")))
        subject = or_(task_subject, and_(j.subject_kind == "delivery", j.subject_id == row.delivery_id))
    job = connection.execute(
        select(j.workflow_id, j.action, j.state, j.reason_code, j.created_at)
        .where(j.project_id == row.project_id, subject)
        .order_by(j.created_at.desc(), j.workflow_id.desc())
        .limit(1)
    ).one_or_none()
    if row.task_id is not None and row.state == "active" and not job and not row.run_id:
        attention = initial_permission_attention(connection, row._mapping)
        if attention:
            return DeliveryStep(
                kind="task",
                object_id=row.task_id,
                state="waiting_user",
                reason_code=attention.code,
                resume_by=attention.next_action,
            )
    if row.task_id is not None and row.state == "active" and row.run_id and (not job or row.run_created_at >= job.created_at):
        category, resolved_reason = classify_agent_run_outcome(row.run_state, row.run_result_json)
        if category in ("failed", "interrupted"):
            return DeliveryStep(
                kind="agent_run",
                object_id=row.run_id,
                state=row.run_state,
                reason_code=resolved_reason,
                resume_by="开发人员检查本轮记录后继续或接管",
            )
        if category == "budget_exhausted":
            return DeliveryStep(
                kind="agent_run",
                object_id=row.run_id,
                state="waiting_user",
                reason_code=resolved_reason,
                resume_by="核对任务预算与模型费用后调整预算或接管继续",
            )
        if category == "operation_unknown":
            return DeliveryStep(
                kind="agent_run",
                object_id=row.run_id,
                state="waiting_user",
                reason_code=resolved_reason,
                resume_by="在操作核对中确认原操作结果后再继续",
            )
        if category in ("human_decision", "rework_suggested", "manual_attention"):
            return DeliveryStep(
                kind="agent_run",
                object_id=row.run_id,
                state="waiting_user",
                reason_code=resolved_reason,
                resume_by="项目成员在开发会话中回复后继续",
            )
    if (
        row.task_id is not None
        and not job
        and row.state == "completed"
        and not release_id
        and row.policy_json.get("release") == "after_push"
    ):
        return pending_push_step
    if not job or job.state == "completed":
        return None
    resume = {
        "waiting_user": "有权限的项目成员处理待办",
        "waiting_external": "等待对应操作上报结果",
        "failed": "项目管理员检查失败原因后重试",
        "ready": "后台工作流继续执行",
    }.get(job.state)
    if job.state in ("waiting_external", "waiting_user", "failed"):
        resume = AUTOPILOT_REASON_RESUME.get(job.reason_code or "", resume)
    return DeliveryStep(
        kind="autopilot",
        object_id=job.workflow_id,
        action=job.action,
        state=job.state,
        reason_code=job.reason_code,
        resume_by=resume,
    )


def _development(row, check, job):
    task = DeliveryStep(kind="task", object_id=row.task_id, state=row.state)
    last = check if check and check.state == "succeeded" else None
    merge = None
    if row.entry_id:
        merge = DeliveryStep(kind="merge", object_id=row.entry_id, state=row.merge_state)
        if row.merge_state == "merged":
            last = merge
    if row.state in ("cancelled", "failed"):
        return last, None, task
    if row.cancel_requested_at:
        return (
            last,
            task.model_copy(update={"reason_code": "cancellation_in_progress", "resume_by": "执行器确认原操作已停止"}),
            None,
        )
    if row.state in ("paused", "waiting_input"):
        paused = row.state == "paused"
        return (
            last,
            task.model_copy(
                update={
                    "reason_code": "task_paused" if paused else "task_waiting_input",
                    "resume_by": "有权限的用户恢复任务" if paused else "项目成员补充信息或提交决定",
                }
            ),
            None,
        )
    if row.run_state in ("queued", "running"):
        return last, DeliveryStep(kind="agent_run", object_id=row.run_id, state=row.run_state), None
    if check and check.state in ("queued", "running"):
        return last, check, None
    if job and job.state in ("queued", "running", "waiting_user", "failed", "interrupted"):
        return last, job, None
    if check and check.state != "succeeded" and row.merge_state == "awaiting_evidence":
        return last, check, None
    if merge and row.merge_state != "merged":
        if row.merge_state == "conflict":
            merge = merge.model_copy(update={"reason_code": "merge_conflict", "resume_by": "开发人员解决合并冲突"})
        elif job:
            merge = merge.model_copy(update={"reason_code": job.reason_code, "resume_by": job.resume_by})
        return last, merge, None
    return last, job or task, None


def _summary(row, policy, final_check, release_check, job, targets, *, build_step=None):
    release_id = row.resolved_release_id
    if row.task_id is not None and row.state != "completed":
        return _development(row, final_check, job)
    last = DeliveryStep(kind="task", object_id=row.task_id, state=row.state) if row.task_id is not None else None
    if not release_id:
        if row.task_id is not None and policy.release == "manual" and release_check is None:
            return last, None, last
        if build_step is not None and build_step.state == "succeeded":
            last = build_step
        if release_check is not None:
            if release_check.state != "succeeded":
                return last, release_check, None
            last = release_check
        elif build_step is not None and build_step.state != "succeeded":
            if build_step.state == "failed":
                return last, None, build_step
            return last, build_step, None
        return last, job, None

    last = DeliveryStep(kind="release", object_id=release_id, state="created")
    if not targets:
        return last, None, last
    running = waiting = failure = latest_at = None
    for target in targets:
        if target.state is None:
            continue
        step = DeliveryStep(
            kind="deployment" if target.operation_id else "deployment_plan",
            object_id=target.operation_id or target.plan_id or target.binding_id,
            state=target.state,
            reason_code=target.reason_code,
            resume_by=target.resume_by,
        )
        if target.last_completed_at and (not latest_at or target.last_completed_at > latest_at):
            latest_at = target.last_completed_at
            last = step if target.state == "succeeded" else DeliveryStep(
                kind="deployment_plan", object_id=target.plan_id, state="planned",
            )
        if target.state in ("stopped", "closed_retained", "failed_known", "partially_applied"):
            failure = failure or step
        elif target.state in ("execution_registered", "awaiting_remote_agent", "cancel_requested"):
            running = running or step
        elif target.state != "succeeded":
            waiting = waiting or step
    if running or waiting or any(t.state is None for t in targets):
        return last, running or waiting or job, None
    if failure:
        return last, None, failure
    if policy.monitoring == "environment":
        for target in targets:
            if target.monitoring_status in ("gap", "failed"):
                code = target.monitoring_reason or f"monitoring_{target.monitoring_status}"
                return (
                    last,
                    DeliveryStep(
                        kind="monitoring",
                        object_id=target.operation_id or release_id,
                        state="waiting_user",
                        reason_code=code,
                        resume_by=AUTOPILOT_REASON_RESUME.get(code, "检查目标环境的监测探针与首轮样本结果"),
                    ),
                    None,
                )
        for target in targets:
            if target.monitoring_status != "passed":
                return (
                    last,
                    DeliveryStep(
                        kind="monitoring",
                        object_id=target.operation_id or release_id,
                        state="waiting_external",
                        reason_code="monitoring_observation_pending",
                        resume_by=AUTOPILOT_REASON_RESUME["monitoring_observation_pending"],
                    ),
                    None,
                )
        completed_mon = DeliveryStep(kind="monitoring", object_id=release_id, state="passed")
        return completed_mon, None, completed_mon
    return last, None, last


def delivery_progress_in_uow(uow: UnitOfWork, actor: Actor, project_id: str, delivery_id: str) -> DeliveryProgress:
    project = get_project(uow, actor, project_id)
    project_resource = AuthoritativeResource(project_id, "project", project_id)
    row = _delivery(uow.connection, project_id, delivery_id)
    if row.task_id is not None:
        authorize_current(uow, actor, task_resource(row._mapping), "operation.query")
    else:
        authorize_current(uow, actor, project_resource, "operation.query")

    connection = uow.connection
    policy = DeliveryPolicy.model_validate(row.policy_json)
    workflow = parse_task_workflow(row.declaration_json) if row.task_id is not None else None
    bindings = tuple(row.binding_ids or ())
    workflow_stages = resolve_delivery_workflow_stages(
        row.origin,
        workflow,
        policy_release=policy.release,
        binding_ids=bindings,
        include_deploy=True,
    )
    final_check, release_check, build_id, build_step, configuration = _checks(connection, row)
    source_push_operation_id, pending_push_step = _lookup_push(connection, row)
    job = _automatic_step(connection, row, pending_push_step)
    targets = load_deployments(connection, row, policy)
    related = load_related(connection, row)
    last, current, result = _summary(row, policy, final_check, release_check, job, targets, build_step=build_step)

    release_valid: bool | None = None
    release_invalid_reasons: tuple[str, ...] = ()
    if row.resolved_release_id is not None:
        validity = check_release_validity(connection, project_id, row.resolved_release_id)
        release_valid = validity.valid
        release_invalid_reasons = validity.reasons

    human_test_session_id: str | None = None
    human_test_pending = False
    active_handoff_id: str | None = None
    if row.task_id is not None:
        ht = human_test_sessions.c
        ht_row = connection.execute(
            select(ht.session_id, ht.state)
            .where(ht.project_id == project_id, ht.task_id == row.task_id)
            .order_by(ht.state.in_(("preparing", "awaiting_human", "testing")).desc(), ht.created_at.desc())
            .limit(1)
        ).one_or_none()
        if ht_row is not None:
            human_test_session_id = ht_row.session_id
            human_test_pending = ht_row.state in ("preparing", "awaiting_human", "testing")
        if current is not None and current.reason_code == "human_test_required":
            human_test_pending = True

        wh = workspace_handoffs.c
        active_handoff_id = connection.scalar(
            select(wh.handoff_id)
            .where(wh.task_id == row.task_id, wh.state != "agent_owned")
            .order_by(wh.created_at.desc())
            .limit(1)
        )

    actions_set = user_project_actions(uow, actor, project)
    action_hints = build_action_hints(
        row=row,
        actions=actions_set,
        release_id=row.resolved_release_id,
        build_step=build_step,
        release_check=release_check,
        targets=targets,
        related=related,
        active_handoff_id=active_handoff_id,
        human_test_session_id=human_test_session_id,
        human_test_pending=human_test_pending,
        source_push_operation_id=source_push_operation_id,
    )

    return DeliveryProgress(
        project_id=project_id,
        delivery_id=delivery_id,
        origin=row.origin,
        source_id=row.source_id,
        source_revision_id=row.resolved_source_revision_id,
        source_commit=row.source_commit,
        target_branch=row.target_branch,
        project_revision=row.project_revision,
        policy=policy,
        workflow=workflow,
        workflow_stages=workflow_stages,
        binding_ids=bindings,
        parent_delivery_id=row.parent_delivery_id,
        incident_id=row.incident_id,
        source_deployment_id=row.source_deployment_id,
        human_test_session_id=human_test_session_id,
        source_push_operation_id=source_push_operation_id,
        task_id=row.task_id,
        task_state=row.state,
        completion_report_id=row.completion_report_id,
        merge_entry_id=row.entry_id,
        merge_state=row.merge_state,
        build_operation_id=build_id,
        build_step=build_step,
        configuration=configuration,
        final_check=final_check,
        release_check=release_check,
        release_id=row.resolved_release_id,
        release_valid=release_valid,
        release_invalid_reasons=release_invalid_reasons,
        deployments=targets,
        related=related,
        actions=action_hints,
        last_completed=last,
        current=current,
        final_result=result,
    )


def delivery_progress(engine: Engine, actor: Actor, project_id: str, delivery_id: str) -> DeliveryProgress:
    with UnitOfWork(engine) as uow:
        return delivery_progress_in_uow(uow, actor, project_id, delivery_id)
