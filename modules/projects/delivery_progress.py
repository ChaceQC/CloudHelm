"""读取各模块已经记录的结果，按交付目标顺序展示开发、发布验证与部署进度。"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import DateTime, and_, func, null, or_, select, true
from sqlalchemy.engine import Engine

from database.commands import commands
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import task_resource
from modules.collaboration.tables import tasks
from modules.collaboration.task_stage import initial_permission_attention
from modules.delivery.deployment_prepare import DEPLOYMENT_PREPARE_SCHEMA
from modules.delivery.deployment_queries import project_deployment_status
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
    environment_authorizations,
    environment_bindings,
)
from modules.identity.actors import Actor, AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.merge_tables import merge_queue
from modules.operations.investigation_tables import incident_investigations
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_responses
from modules.operations.tables import deployment_monitoring_observations, incidents
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.queries.delivery_progress import (
    DeliveryDeployment,
    DeliveryProgress,
    DeliveryRelation,
    DeliveryStep,
)


def _delivery(connection, project_id, delivery_id):
    d, t, m, r, rv = (
        project_deliveries.c,
        tasks.c,
        merge_queue.c,
        releases.c,
        release_validations.c,
    )
    s, a = agent_sessions.c, agent_runs.c
    active = a.state.in_(("queued", "running"))
    run = select(a.run_id).join(agent_sessions, s.session_id == a.session_id).where(
        d.task_id.is_not(None), s.task_id == d.task_id, s.deleted_at.is_(None),
    ).order_by(active.desc(), a.created_at.desc()).limit(1).correlate(project_deliveries).scalar_subquery()
    entry = select(m.entry_id).where(
        d.task_id.is_not(None), m.project_id == project_id, m.task_id == d.task_id, m.state != "withdrawn",
    ).order_by(m.position.desc()).limit(1).correlate(project_deliveries).scalar_subquery()
    release_match = or_(
        and_(d.release_id.is_not(None), r.release_id == d.release_id),
        r.delivery_id == d.delivery_id,
        and_(d.task_id.is_not(None), r.task_id == d.task_id),
    )
    release = select(r.release_id).where(
        r.project_id == project_id, release_match,
    ).order_by(
        (r.release_id == d.release_id).desc(),
        r.created_at.desc(),
        r.release_id.desc(),
    ).limit(1).correlate(project_deliveries).scalar_subquery()
    val_build = select(rv.build_operation_id).where(
        rv.project_id == project_id,
        or_(
            rv.delivery_id == d.delivery_id,
            and_(d.task_id.is_not(None), rv.task_id == d.task_id),
        ),
    ).order_by(rv.created_at.desc(), rv.operation_id.desc()).limit(1).correlate(project_deliveries).scalar_subquery()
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
            a.run_id,
            a.state.label("run_state"),
            a.created_at.label("run_created_at"),
            a.result_json["turn"]["reason_code"].astext.label("run_reason"),
            m.entry_id,
            m.state.label("merge_state"),
            m.record_json["attempt_id"].astext.label("attempt"),
            event_log.c.payload["snapshot"]["candidate_commit"].astext.label("integration_commit"),
            func.coalesce(d.release_id, r.release_id).label("resolved_release_id"),
            func.coalesce(d.source_revision_id, r.source_revision_id).label("resolved_source_revision_id"),
            func.coalesce(
                r.build_operation_id,
                val_build,
                m.record_json["build_operation_id"].astext,
            ).label("build_id"),
        )
        .select_from(
            project_deliveries.outerjoin(
                tasks,
                and_(t.task_id == d.task_id, t.project_id == project_id, t.deleted_at.is_(None)),
            )
        )
        .outerjoin(agent_runs, a.run_id == run)
        .outerjoin(merge_queue, m.entry_id == entry)
        .outerjoin(event_log, event_log.c.event_id == m.record_json["attempt_id"].astext)
        .outerjoin(releases, r.release_id == release)
        .where(d.project_id == project_id, d.delivery_id == delivery_id)
    ).one_or_none()
    if row is None:
        raise TaskBoundaryError("delivery_not_found", status_code=404)
    if row.task_id is not None and row.joined_task_id is None:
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
                e.payload["operation_id"].astext.label("operation_id"),
                e.payload["state"].astext.label("state"),
                e.payload["stage"].astext.label("stage"),
                e.payload["reason_code"].astext.label("code"),
                e.payload["build_operation_id"].astext.label("build_id"),
                e.payload["configuration"].label("configuration"),
            )
            .where(
                e.project_id == row.project_id,
                e.aggregate_kind == "product_check",
                e.payload["task_id"].astext == row.task_id,
                e.payload["request"]["entry_id"].astext == row.entry_id,
                e.payload["request"]["attempt_id"].astext == row.attempt,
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

    # 发布验证改读 release_validations 结构化表，兼容任务合入与直接源码提交两条链路。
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
            rv.value_json["reason_code"].astext.label("reason_code"),
        )
        .where(rv.project_id == row.project_id, or_(*val_filters))
        .order_by(
            (rv.delivery_id == row.delivery_id).desc(),
            rv.created_at.desc(),
            rv.operation_id.desc(),
        )
        .limit(1)
    ).one_or_none()
    release_check = None
    if val_row is not None:
        resume_map = {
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

    return final_check, release_check, build_id, configuration


def _automatic_step(connection, row):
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
        subject = or_(
            task_subject,
            and_(j.subject_kind == "delivery", j.subject_id == row.delivery_id),
        )
    job = connection.execute(
        select(j.workflow_id, j.action, j.state, j.reason_code, j.created_at)
        .where(j.project_id == row.project_id, subject)
        .order_by(j.created_at.desc(), j.workflow_id.desc())
        .limit(1)
    ).one_or_none()
    if row.task_id is not None and row.state == "active" and not job and not row.run_id:
        attention = initial_permission_attention(connection, row._mapping)
        if attention:
            return DeliveryStep(kind="task", object_id=row.task_id, state="waiting_user",
                                reason_code=attention.code, resume_by=attention.next_action)
    if row.task_id is not None and row.state == "active" and row.run_id and (not job or row.run_created_at >= job.created_at):
        if row.run_state in ("failed", "interrupted"):
            return DeliveryStep(kind="agent_run", object_id=row.run_id, state=row.run_state,
                                reason_code=row.run_reason, resume_by="开发人员检查本轮记录后继续或接管")
        if row.run_reason in ("agent_human_decision_required", "agent_no_progress", "agent_rework_suggested"):
            return DeliveryStep(kind="agent_run", object_id=row.run_id, state="waiting_user",
                                reason_code=row.run_reason, resume_by="项目成员在开发会话中回复后继续")
    if (
        row.task_id is not None
        and not job
        and row.state == "completed"
        and not release_id
        and row.policy_json.get("release") == "after_push"
    ):
        return _pending_push(connection, row)
    if not job or job.state == "completed":
        return None
    resume = {
        "waiting_user": "有权限的项目成员处理待办", "waiting_external": "收到对应操作的结果",
        "failed": "项目管理员检查失败原因后重试", "ready": "后台工作流继续执行",
    }.get(job.state)
    if job.state in ("waiting_external", "waiting_user"):
        resume = {
            "human_test_required": "测试人员提交人工测试结论", "workspace_handoff_active": "接管人交还工作区",
            "task_paused": "有权限的用户恢复任务", "merge_entry_not_head": "合并队列轮到本次提交",
            "source_acceptance_required": "登记当前源码版本和构建的独立验收结果",
            "target_observation_missing": "目标节点上报现场状态",
            "target_observation_stale": "目标节点重新上报现场状态",
            "target_state_unknown": "目标节点核对现场状态",
            "environment_execution_pending": "核对目标环境中尚未结束的操作",
            "deployment_manual_approval_required": "审批人批准部署计划",
            "deployment_configuration_required": "环境管理员补齐配置并保存采用",
        }.get(job.reason_code, resume)
    return DeliveryStep(kind="autopilot", object_id=job.workflow_id, action=job.action, state=job.state,
                        reason_code=job.reason_code, resume_by=resume)


def _pending_push(connection, row):
    from modules.repositories.push import PUSH_ACCEPTED_EVENT, PUSH_FINISHED_EVENT, PUSH_UNKNOWN_EVENT

    accepted, progress = event_log.alias("intent"), event_log.alias("progress")
    intent = accepted.c.payload
    push = connection.execute(select(
        progress.c.aggregate_id, progress.c.event_type, progress.c.payload["code"].astext.label("code"),
    ).select_from(accepted.join(progress, progress.c.aggregate_id == accepted.c.aggregate_id)).where(
        accepted.c.project_id == row.project_id, accepted.c.event_type == PUSH_ACCEPTED_EVENT,
        intent["project_destination"].as_boolean(), intent["source"]["source_id"].astext == row.source_id,
        intent["source_branch"].astext == row.target_branch, intent["source_commit"].astext == row.integration_commit,
    ).order_by(accepted.c.created_at.desc(), progress.c.aggregate_version.desc()).limit(1)).one_or_none()
    if push is None:
        return DeliveryStep(kind="git_push", object_id=row.entry_id, state="waiting_user",
            reason_code="git_push_required", resume_by=f"将 {row.target_branch} 的合入提交推送到项目远端")
    if push.event_type == PUSH_UNKNOWN_EVENT:
        return DeliveryStep(kind="git_push", object_id=push.aggregate_id, state="waiting_user",
            reason_code=push.code, resume_by="核对原推送操作和远端分支")
    if push.event_type == PUSH_FINISHED_EVENT:
        return DeliveryStep(kind="git_push", object_id=push.aggregate_id, state="failed",
            reason_code=push.code, resume_by="检查推送失败原因，修复后推送本次合入的提交")
    return DeliveryStep(kind="git_push", object_id=push.aggregate_id, state="waiting_external",
                        resume_by="推送成功后自动开始发布验证")


def _deployments(connection, row, policy: DeliveryPolicy):
    release_id = row.resolved_release_id
    if not release_id or not row.binding_ids:
        return ()
    c = commands.c
    binding = c.result_json["binding_id"].astext
    attempts = {item.binding_id: item for item in connection.execute(select(
        binding.label("binding_id"), c.result_json["outcome"].astext.label("outcome"),
        c.result_json["code"].astext.label("code"), c.created_at,
    ).where(c.project_id == row.project_id,
            c.envelope_json["request_schema_revision"].astext == DEPLOYMENT_PREPARE_SCHEMA,
            c.result_json["release_id"].astext == release_id, binding.in_(row.binding_ids))
        .distinct(binding).order_by(binding, c.created_at.desc()))}
    todos = delivery_config_todos.c
    open_todos = {item.binding_id: item for item in connection.execute(select(
        todos.binding_id, todos.todo_id, todos.updated_at,
    ).where(
        todos.project_id == row.project_id,
        todos.release_id == release_id,
        todos.binding_id.in_(row.binding_ids),
        todos.state == "open",
        or_(todos.delivery_id == row.delivery_id, todos.delivery_id.is_(None)),
    ).order_by(todos.updated_at.desc()))}
    b, p, a, e = environment_bindings.c, deployment_plans.c, deployment_approvals.c, event_log.c
    readiness = select(e.payload["checks"]).where(
        e.project_id == row.project_id, e.aggregate_kind == "deployment_plan",
        e.aggregate_id == p.plan_id, e.event_type == "deployment.readiness_checked",
    ).order_by(e.aggregate_version.desc()).limit(1).scalar_subquery()
    operation = a.value_json["operation_id"].astext
    deployment_event = and_(e.project_id == row.project_id, e.aggregate_kind == "deployment", e.aggregate_id == operation)
    observed = select(e.created_at, e.payload["reason_code"].astext.label("code")).where(
        deployment_event, e.event_type == "deployment.step_observed", e.payload["status"].astext != "running",
    ).order_by(e.created_at.desc(), e.aggregate_version.desc()).limit(1).lateral()
    staged = select(e.payload["blocking_code"].astext).where(
        deployment_event, e.event_type == "deployment.staged",
    ).scalar_subquery()
    cancelled = select(e.payload["code"].astext).where(
        deployment_event, e.event_type == "deployment.cancel_requested",
    ).scalar_subquery()
    active = (operation == b.active_operation_id).is_(True)
    grant = environment_authorizations.c
    latest = select(func.max(grant.revision)).where(grant.binding_id == b.binding_id).scalar_subquery()
    authorized = a.value_json["preauthorization_revision"].as_integer()
    expired = a.value_json["expires_at"].astext.cast(DateTime(timezone=True)) <= func.now()
    plans = {plan.binding_id: plan for plan in connection.execute(select(
        b.binding_id, b.active_operation_id, p.plan_id, p.created_at, p.value_json["steps"].label("steps"),
        operation.label("operation_id"), active.label("active"), readiness.label("checks"),
        expired.label("expired"), (authorized != latest).label("authorization_changed"),
        observed.c.created_at.label("observed_at"), observed.c.code, staged.label("staged"), cancelled.label("cancelled"),
    ).select_from(deployment_plans.join(environment_bindings,
                                        b.binding_id == p.value_json["binding"]["binding_id"].astext))
        .outerjoin(deployment_approvals, and_(a.project_id == row.project_id, a.plan_id == p.plan_id))
        .outerjoin(observed, true())
        .where(b.project_id == row.project_id, p.project_id == row.project_id,
               p.value_json["release_id"].astext == release_id, b.binding_id.in_(row.binding_ids))
        .distinct(b.binding_id).order_by(b.binding_id, active.desc(), p.created_at.desc(), p.plan_id.desc()))}

    mon = deployment_monitoring_observations.c
    mon_rows = connection.execute(
        select(mon.operation_id, mon.binding_id, mon.status, mon.reason_code, mon.value_json)
        .where(
            mon.project_id == row.project_id,
            mon.release_id == release_id,
            mon.binding_id.in_(row.binding_ids),
        )
        .order_by(mon.confirmed_at.desc(), mon.operation_id.desc())
    ).mappings().all()
    mon_by_op = {m["operation_id"]: m for m in mon_rows}
    mon_by_binding: dict[str, dict] = {}
    for m in mon_rows:
        mon_by_binding.setdefault(m["binding_id"], m)

    targets = []
    for binding_id in row.binding_ids:
        plan, attempt, open_todo = plans.get(binding_id), attempts.get(binding_id), open_todos.get(binding_id)
        if open_todo is not None and (not plan or (not plan.active and open_todo.updated_at >= plan.created_at)):
            targets.append(DeliveryDeployment(
                binding_id=binding_id,
                state="config_needed",
                reason_code="deployment_configuration_required",
                resume_by="环境管理员补齐配置并保存采用后自动继续",
                monitoring_status="disabled" if policy.monitoring == "disabled" else None,
            ))
        elif attempt and attempt.outcome != "planned" and (
            not plan or not plan.active and attempt.created_at > plan.created_at
        ):
            targets.append(DeliveryDeployment(
                binding_id=binding_id,
                state=attempt.outcome,
                reason_code=attempt.code,
                resume_by="环境管理员补齐配置或排查原因后重新准备计划",
                monitoring_status="disabled" if policy.monitoring == "disabled" else None,
            ))
        elif not plan:
            targets.append(DeliveryDeployment(
                binding_id=binding_id,
                monitoring_status="disabled" if policy.monitoring == "disabled" else None,
            ))
        else:
            mon_row = mon_by_op.get(plan.operation_id) if plan.operation_id else None
            if mon_row is None:
                mon_row = mon_by_binding.get(binding_id)
            targets.append(_deployment(connection, row.project_id, plan, policy=policy, monitoring_row=mon_row))
    return tuple(targets)


def _deployment(connection, project_id, plan, *, policy: DeliveryPolicy, monitoring_row=None):
    refs = SimpleNamespace(plan_id=plan.plan_id, binding=plan,
                           steps=tuple(SimpleNamespace(step_id=s["step_id"]) for s in plan.steps))
    state = project_deployment_status(connection, project_id, refs, plan._mapping, plan if plan.operation_id else None)
    code = plan.code if state in ("failed_known", "needs_reconciliation", "partially_applied") else None
    resume = {
        "approval_pending": "审批人批准部署计划", "awaiting_remote_agent": "目标节点领取计划",
        "execution_registered": "目标节点上报步骤结果", "needs_reconciliation": "目标节点确认原操作结果",
        "cancel_requested": "目标节点确认操作已停止", "closeout_pending": "环境管理员确认操作已停止",
        "partially_applied": "环境管理员核对已生效的服务", "failed_known": "环境管理员核对部署失败原因",
    }.get(state)
    if state in ("cancel_requested", "stopped"):
        code = plan.cancelled
    elif state == "awaiting_remote_agent":
        code = plan.staged
        if plan.authorization_changed or plan.expired:
            state = "rejected"
            code = "deployment_policy_changed" if plan.authorization_changed else "deployment_approval_expired"
            resume = "环境管理员重新准备计划并申请审批"
        elif code and code != "remote_agent_claim_pending":
            resume = "环境管理员核对部署预检和审批结果"
    elif state == "approval_pending":
        code = next((item["code"] for item in plan.checks or () if not item["passed"]), None)
        if code:
            resume = "环境管理员处理预检问题并重新检查"
        else:
            code = "deployment_manual_approval_required"
    completed_at = plan.observed_at if state == "succeeded" else plan.created_at

    monitoring_status = None
    monitoring_reason = None
    required_probes = 0
    passed_probes = 0
    if policy.monitoring == "disabled":
        monitoring_status = "disabled"
    elif state == "succeeded":
        if monitoring_row is not None:
            payload = monitoring_row["value_json"] if isinstance(monitoring_row["value_json"], dict) else {}
            monitoring_status = monitoring_row["status"]
            monitoring_reason = monitoring_row["reason_code"]
            required_probes = len(payload.get("required_probe_keys") or ())
            passed_probes = len(payload.get("passed_probe_keys") or ())
        else:
            monitoring_status = "pending_first_sample"

    return DeliveryDeployment(
        binding_id=plan.binding_id,
        plan_id=plan.plan_id,
        operation_id=plan.operation_id,
        state=state,
        reason_code=code,
        resume_by=resume,
        last_completed_at=completed_at,
        monitoring_status=monitoring_status,
        monitoring_reason=monitoring_reason,
        required_probes=required_probes,
        passed_probes=passed_probes,
    )


def _related(connection, row):
    release_id = row.resolved_release_id
    if not release_id and row.origin not in ("incident_repair", "deployment_rework"):
        return ()
    i, r, ir, e, p, d = (
        incidents.c,
        incident_repairs.c,
        incident_responses.c,
        event_log.c,
        deployment_plans.c,
        project_deliveries.c,
    )
    report = incident_investigations.c.report_json
    release_expr = func.coalesce(
        r.value_json["source"]["release_id"].astext,
        i.value_json["live_source"]["confirmed_release_id"].astext,
        i.value_json["confirmed_release_id"].astext,
        report["release_id"].astext,
    )
    incident_plan_id = func.coalesce(
        i.value_json["live_source"]["confirmed_plan_id"].astext,
        i.value_json["confirmed_plan_id"].astext,
    )

    rel_conds = [releases.c.delivery_id == row.delivery_id]
    if release_id is not None:
        rel_conds.append(releases.c.release_id == release_id)
    if row.task_id is not None:
        rel_conds.append(releases.c.task_id == row.task_id)
    original = select(releases.c.release_id).where(
        releases.c.project_id == row.project_id, or_(*rel_conds),
    )

    relations: list[dict] = []

    if row.origin == "incident_repair":
        # 1. 本修复交付自身对应的故障来源（精确限定到当前修复任务/交付，不串入同故障其他修复）。
        self_conds = [r.delivery_id == row.delivery_id]
        if row.task_id is not None:
            self_conds.append(r.task_id == row.task_id)
        self_rows = connection.execute(
            select(
                i.binding_id,
                release_expr.label("release_id"),
                p.plan_id,
                i.incident_id,
                r.task_id.label("repair_task_id"),
                func.coalesce(r.delivery_id, d.delivery_id).label("repair_delivery_id"),
            )
            .select_from(incident_repairs)
            .join(incidents, and_(i.project_id == r.project_id, i.incident_id == r.incident_id))
            .outerjoin(incident_investigations, incident_investigations.c.incident_id == i.incident_id)
            .outerjoin(deployment_plans, and_(p.project_id == row.project_id, p.plan_id == incident_plan_id))
            .outerjoin(
                project_deliveries,
                and_(
                    d.project_id == row.project_id,
                    or_(
                        and_(r.delivery_id.is_not(None), d.delivery_id == r.delivery_id),
                        and_(r.delivery_id.is_(None), d.task_id == r.task_id),
                    ),
                ),
            )
            .where(r.project_id == row.project_id, or_(*self_conds))
        ).mappings().all()
        relations.extend(self_rows)

        # 2. 若本修复已产出新 Release 且引发了后续新故障，一并展示后续关联。
        if release_id is not None:
            downstream_filter = [release_expr.in_(original)]
            if row.incident_id is not None:
                downstream_filter.append(i.incident_id != row.incident_id)
            downstream_rows = connection.execute(
                select(
                    i.binding_id,
                    release_expr.label("release_id"),
                    p.plan_id,
                    i.incident_id,
                    r.task_id.label("repair_task_id"),
                    func.coalesce(r.delivery_id, d.delivery_id).label("repair_delivery_id"),
                )
                .select_from(incidents)
                .outerjoin(incident_investigations, incident_investigations.c.incident_id == i.incident_id)
                .outerjoin(incident_repairs, and_(r.project_id == row.project_id, r.incident_id == i.incident_id))
                .outerjoin(deployment_plans, and_(p.project_id == row.project_id, p.plan_id == incident_plan_id))
                .outerjoin(
                    project_deliveries,
                    and_(
                        d.project_id == row.project_id,
                        or_(
                            and_(r.delivery_id.is_not(None), d.delivery_id == r.delivery_id),
                            and_(r.delivery_id.is_(None), d.task_id == r.task_id),
                        ),
                    ),
                )
                .where(i.project_id == row.project_id, *downstream_filter)
            ).mappings().all()
            relations.extend(downstream_rows)
    else:
        fault_filter = release_expr.in_(original)
        if row.task_id is not None:
            fault_filter = or_(fault_filter, r.task_id == row.task_id)
        if row.incident_id is not None:
            fault_filter = or_(fault_filter, i.incident_id == row.incident_id)
        fault_rows = connection.execute(
            select(
                i.binding_id,
                release_expr.label("release_id"),
                p.plan_id,
                i.incident_id,
                r.task_id.label("repair_task_id"),
                func.coalesce(r.delivery_id, d.delivery_id).label("repair_delivery_id"),
            )
            .select_from(incidents)
            .outerjoin(incident_investigations, incident_investigations.c.incident_id == i.incident_id)
            .outerjoin(incident_repairs, and_(r.project_id == row.project_id, r.incident_id == i.incident_id))
            .outerjoin(deployment_plans, and_(p.project_id == row.project_id, p.plan_id == incident_plan_id))
            .outerjoin(
                project_deliveries,
                and_(
                    d.project_id == row.project_id,
                    or_(
                        and_(r.delivery_id.is_not(None), d.delivery_id == r.delivery_id),
                        and_(r.delivery_id.is_(None), d.task_id == r.task_id),
                    ),
                ),
            )
            .where(i.project_id == row.project_id, fault_filter)
        ).mappings().all()
        relations.extend(fault_rows)

    # 补充回滚处置记录（当事故通过 incident_responses 关联到本交付的 Release 回滚计划时）。
    resp_rows = connection.execute(
        select(
            ir.binding_id,
            ir.release_id,
            ir.target_id.label("plan_id"),
            ir.incident_id,
            null().label("repair_task_id"),
            null().label("repair_delivery_id"),
        ).where(
            ir.project_id == row.project_id,
            ir.kind == "rollback",
            ir.target_kind == "deployment_plan",
            ir.release_id.is_not(None),
            ir.release_id.in_(original),
        )
    ).mappings().all()
    relations.extend(resp_rows)

    rework_filter = e.payload["release_id"].astext.in_(original)
    if row.task_id is not None:
        rework_filter = or_(rework_filter, d.task_id == row.task_id)
    rework_rows = connection.execute(
        select(
            e.payload["binding_id"].astext.label("binding_id"),
            e.payload["release_id"].astext.label("release_id"),
            e.aggregate_id.label("plan_id"),
            null().label("incident_id"),
            d.task_id.label("repair_task_id"),
            d.delivery_id.label("repair_delivery_id"),
        )
        .select_from(event_log.join(project_deliveries, d.command_id == e.command_id))
        .where(
            d.project_id == row.project_id,
            e.project_id == row.project_id,
            e.aggregate_kind == "deployment",
            e.event_type == "deployment.rework_created",
            rework_filter,
        )
    ).mappings().all()
    relations.extend(rework_rows)

    deduped: list[DeliveryRelation] = []
    seen_keys: set[tuple] = set()
    for record in relations:
        if not record.get("release_id"):
            continue
        key = (
            record["binding_id"],
            record["release_id"],
            record["plan_id"],
            record["incident_id"],
            record["repair_task_id"],
            record["repair_delivery_id"],
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(DeliveryRelation(**record))
    deduped.sort(
        key=lambda item: (
            item.binding_id,
            item.incident_id or "",
            item.plan_id or "",
            item.repair_task_id or "",
            item.repair_delivery_id or "",
        )
    )
    return tuple(deduped)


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
        return last, task.model_copy(update={"reason_code": "cancellation_in_progress",
                                             "resume_by": "执行器确认原操作已停止"}), None
    if row.state in ("paused", "waiting_input"):
        paused = row.state == "paused"
        return last, task.model_copy(update={
            "reason_code": "task_paused" if paused else "task_waiting_input",
            "resume_by": "有权限的用户恢复任务" if paused else "项目成员补充信息或提交决定",
        }), None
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


def _summary(row, policy, final_check, release_check, job, targets):
    release_id = row.resolved_release_id
    if row.task_id is not None and row.state != "completed":
        return _development(row, final_check, job)
    last = DeliveryStep(kind="task", object_id=row.task_id, state=row.state) if row.task_id is not None else None
    if not release_id:
        if release_check:
            if release_check.state != "succeeded":
                return last, release_check, None
            last = release_check
        elif row.task_id is not None and policy.release == "manual":
            return last, None, last
        return last, job, None
    last = DeliveryStep(kind="release", object_id=release_id, state="created")
    if not targets:
        return last, None, last
    running = waiting = failure = latest_at = None
    for target in targets:
        if target.state is None:
            continue
        step = DeliveryStep(kind="deployment" if target.operation_id else "deployment_plan",
                            object_id=target.operation_id or target.plan_id or target.binding_id,
                            state=target.state, reason_code=target.reason_code, resume_by=target.resume_by)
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
                return last, DeliveryStep(
                    kind="monitoring",
                    object_id=target.operation_id or release_id,
                    state="waiting_user",
                    reason_code=target.monitoring_reason or f"monitoring_{target.monitoring_status}",
                    resume_by="检查目标环境的监测探针与首轮样本结果",
                ), None
        for target in targets:
            if target.monitoring_status != "passed":
                return last, DeliveryStep(
                    kind="monitoring",
                    object_id=target.operation_id or release_id,
                    state="waiting_external",
                    reason_code="monitoring_observation_pending",
                    resume_by="等待目标环境完成首轮有效监测样本",
                ), None
        completed_mon = DeliveryStep(kind="monitoring", object_id=release_id, state="passed")
        return completed_mon, None, completed_mon
    return last, None, last


def delivery_progress(engine: Engine, actor: Actor, project_id: str, delivery_id: str) -> DeliveryProgress:
    with UnitOfWork(engine) as uow:
        project_resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, actor, project_resource, "resource.read")
        row = _delivery(uow.connection, project_id, delivery_id)
        if row.task_id is not None:
            authorize_current(uow, actor, task_resource(row._mapping), "operation.query")
        else:
            authorize_current(uow, actor, project_resource, "operation.query")
        policy = DeliveryPolicy.model_validate(row.policy_json)
        final_check, release_check, build_id, configuration = _checks(uow.connection, row)
        job = _automatic_step(uow.connection, row)
        targets = _deployments(uow.connection, row, policy)
        last, current, result = _summary(row, policy, final_check, release_check, job, targets)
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
            binding_ids=row.binding_ids,
            task_id=row.task_id,
            task_state=row.state,
            completion_report_id=row.completion_report_id,
            merge_entry_id=row.entry_id,
            merge_state=row.merge_state,
            build_operation_id=build_id,
            configuration=configuration,
            final_check=final_check,
            release_check=release_check,
            release_id=row.resolved_release_id,
            deployments=targets,
            related=_related(uow.connection, row),
            last_completed=last,
            current=current,
            final_result=result,
        )
