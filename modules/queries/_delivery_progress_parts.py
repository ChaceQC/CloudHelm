"""单次交付进度的构建步骤、环境部署明细、关联故障与可执行动作构建辅助。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import DateTime, and_, func, null, or_, select, true

from database.commands import command_release_id, command_schema_revision, commands
from database.json_access import json_int, json_path, json_text
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import build_view, read_build_intent
from modules.delivery.deployment_prepare import DEPLOYMENT_PREPARE_SCHEMA
from modules.delivery.deployment_queries import DeploymentProjection, project_deployments_batch
from modules.delivery.deployment_store import (
    approval_operation_id,
    plan_binding_id,
    plan_release_id,
)
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_closeouts,
    deployment_plans,
    environment_authorizations,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_closeouts
from modules.operations.investigation_tables import incident_investigations
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_remediation_states, incident_responses
from modules.operations.tables import deployment_monitoring_observations, incidents
from modules.projects.tables import project_deliveries
from modules.releases.tables import releases
from modules.sync.tables import event_log
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.queries.delivery_progress import (
    DeliveryActionHint,
    DeliveryDeployment,
    DeliveryRelation,
    DeliveryStep,
)

AUTOPILOT_REASON_RESUME: dict[str, str] = {
    "human_test_required": "测试人员提交人工测试结论",
    "workspace_handoff_active": "接管人交还工作区",
    "task_paused": "有权限的用户恢复任务",
    "merge_entry_not_head": "合并队列轮到本次提交",
    "source_acceptance_required": "登记当前源码版本和构建的独立验收结果",
    "target_observation_missing": "目标节点上报现场状态",
    "target_observation_stale": "目标节点重新上报现场状态",
    "target_state_unknown": "目标节点核对现场状态",
    "target_executor_reconciliation_pending": "等待目标节点完成执行器换代核对",
    "environment_execution_pending": "核对目标环境中尚未结束的操作",
    "deployment_awaiting_remote_agent": "等待目标节点领取部署计划",
    "deployment_manual_approval_required": "审批人批准部署计划",
    "deployment_configuration_required": "环境管理员补齐配置并保存采用",
    "monitoring_observation_pending": "等待目标环境完成首轮监测采样",
    "monitoring_gap": "目标环境监测存在采样缺口，请检查探针配置和节点连通性",
    "monitoring_failed": "部署后首轮监测未通过，请查看探针结果和线上状态",
    "build_queued": "镜像构建已入队，等待构建节点执行",
    "build_already_pending": "已有相同输入的镜像构建正在执行，等待完成",
    "release_validation_queued": "发布前运行验证已入队，等待验证节点执行",
    "release_validation_already_pending": "已有发布前运行验证正在执行，等待完成",
    "waiting_host_capacity": "宿主机资源暂满，等待释放容量后继续",
    "candidate_kept_for_review": "查看代码候选后可继续修改、手动加入合并队列或直接完成任务",
}


def load_build_step(connection, project_id: str, build_id: str | None) -> DeliveryStep | None:
    """从 build_runs 与构建事件读取当前构建步骤状态和下一步建议。"""
    if not build_id:
        return None
    try:
        _, record = read_build_intent(connection, build_id)
        if record.project_id != project_id:
            return None
        view = build_view(connection, record)
    except BuildBoundaryError:
        return None

    obs = view.execution.observation if view.execution is not None else None
    reason_code: str | None = None
    resume_by: str | None = None
    if view.state == "accepted":
        reason_code = "build_queued"
        resume_by = "等待构建节点开始执行镜像构建"
    elif view.state == "running":
        reason_code = "running"
        resume_by = "等待镜像构建执行完成"
    elif view.state == "failed":
        reason_code = obs.closure if obs is not None else "build_failed"
        resume_by = "查看构建失败日志，修复后重新发起构建"
    elif view.state == "unknown":
        reason_code = obs.closure if obs is not None else "build_result_unknown"
        resume_by = "在操作记录中核对构建实际结果后再继续"

    return DeliveryStep(
        kind="build",
        object_id=build_id,
        state=view.state,
        action="build",
        reason_code=reason_code,
        resume_by=resume_by,
    )


def _build_single_deployment(
    plan,
    projection: DeploymentProjection,
    *,
    policy: DeliveryPolicy,
    monitoring_row=None,
) -> DeliveryDeployment:
    state = projection.effective_status
    code = (plan.code or projection.reason_code) if state in ("failed_known", "needs_reconciliation", "partially_applied") else None
    resume = {
        "approval_pending": "审批人批准部署计划",
        "awaiting_remote_agent": "等待目标节点领取部署计划",
        "execution_registered": "目标节点上报步骤结果",
        "needs_reconciliation": "目标节点确认原操作结果",
        "cancel_requested": "目标节点确认操作已停止",
        "closeout_pending": "环境管理员确认操作已停止",
        "partially_applied": "环境管理员核对已生效的服务",
        "failed_known": "环境管理员核对部署失败原因",
    }.get(state)
    if state in ("cancel_requested", "stopped"):
        code = projection.cancel_code or plan.cancelled
    elif state == "awaiting_remote_agent":
        code = plan.staged or "deployment_awaiting_remote_agent"
        if plan.authorization_changed or plan.expired:
            state = "rejected"
            code = "deployment_policy_changed" if plan.authorization_changed else "deployment_approval_expired"
            resume = "环境管理员重新准备计划并申请审批"
        elif plan.staged and plan.staged != "remote_agent_claim_pending":
            resume = AUTOPILOT_REASON_RESUME.get(plan.staged, "环境管理员核对部署预检和审批结果")
    elif state == "approval_pending":
        code = next((item["code"] for item in plan.checks or () if not item["passed"]), None)
        if code:
            resume = AUTOPILOT_REASON_RESUME.get(code, "环境管理员处理预检问题并重新检查")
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
        environment_id=plan.environment_id,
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


def load_deployments(connection, row, policy: DeliveryPolicy) -> tuple[DeliveryDeployment, ...]:
    release_id = row.resolved_release_id
    if not release_id or not row.binding_ids:
        return ()

    eb = environment_bindings.c
    env_names = dict(
        connection.execute(
            select(eb.binding_id, eb.environment_id).where(
                eb.project_id == row.project_id,
                eb.binding_id.in_(row.binding_ids),
            )
        ).all()
    )

    c = commands.c
    binding = json_text(c.result_json, "binding_id")
    attempts = {
        item.binding_id: item
        for item in connection.execute(
            select(
                binding.label("binding_id"),
                json_text(c.result_json, "outcome").label("outcome"),
                json_text(c.result_json, "code").label("code"),
                c.created_at,
            )
            .where(
                c.project_id == row.project_id,
                command_schema_revision() == DEPLOYMENT_PREPARE_SCHEMA,
                command_release_id() == release_id,
                binding.in_(row.binding_ids),
            )
            .distinct(binding)
            .order_by(binding, c.created_at.desc())
        )
    }
    todos = delivery_config_todos.c
    open_todos: dict[str, object] = {}
    for item in connection.execute(
        select(todos.binding_id, todos.todo_id, todos.updated_at)
        .where(
            todos.project_id == row.project_id,
            todos.release_id == release_id,
            todos.binding_id.in_(row.binding_ids),
            todos.state == "open",
            or_(todos.delivery_id == row.delivery_id, todos.delivery_id.is_(None)),
        )
        .order_by((todos.delivery_id == row.delivery_id).desc(), todos.updated_at.desc())
    ):
        open_todos.setdefault(item.binding_id, item)

    b, p, a, e = environment_bindings.c, deployment_plans.c, deployment_approvals.c, event_log.c
    er, dc, rc = environment_revisions.c, deployment_closeouts.c, remote_closeouts.c
    readiness = (
        select(json_path(e.payload, "checks"))
        .where(
            e.project_id == row.project_id,
            e.aggregate_kind == "deployment_plan",
            e.aggregate_id == p.plan_id,
            e.event_type == "deployment.readiness_checked",
        )
        .order_by(e.aggregate_version.desc())
        .limit(1)
        .scalar_subquery()
    )
    operation = approval_operation_id()
    deployment_event = and_(
        e.project_id == row.project_id,
        e.aggregate_kind == "deployment",
        e.aggregate_id == operation,
    )
    observed = (
        select(e.created_at, json_text(e.payload, "reason_code").label("code"))
        .where(
            deployment_event,
            e.event_type == "deployment.step_observed",
            json_text(e.payload, "status") != "running",
        )
        .order_by(e.created_at.desc(), e.aggregate_version.desc())
        .limit(1)
        .lateral()
    )
    staged = (
        select(json_text(e.payload, "blocking_code"))
        .where(deployment_event, e.event_type == "deployment.staged")
        .scalar_subquery()
    )
    cancelled = (
        select(json_text(e.payload, "code"))
        .where(deployment_event, e.event_type == "deployment.cancel_requested")
        .scalar_subquery()
    )
    active = (operation == b.active_operation_id).is_(True)
    grant = environment_authorizations.c
    latest = select(func.max(grant.revision)).where(grant.binding_id == b.binding_id).scalar_subquery()
    authorized = json_int(a.value_json, "preauthorization_revision")
    expired = json_text(a.value_json, "expires_at").cast(DateTime(timezone=True)) <= func.now()
    plan_rows = connection.execute(
        select(
            b.binding_id,
            b.environment_id,
            b.active_operation_id,
            p.plan_id,
            p.created_at,
            json_path(p.value_json, "steps").label("steps_json"),
            a.plan_id.label("approved_plan_id"),
            operation.label("operation_id"),
            er.environment_revision.label("env_revision"),
            dc.created_at.label("closed_at"),
            rc.id.label("remote_closeout_id"),
            active.label("active"),
            readiness.label("checks"),
            expired.label("expired"),
            (authorized != latest).label("authorization_changed"),
            observed.c.created_at.label("observed_at"),
            observed.c.code,
            staged.label("staged"),
            cancelled.label("cancelled"),
        )
        .select_from(
            deployment_plans.join(
                environment_bindings,
                b.binding_id == plan_binding_id(),
            )
        )
        .outerjoin(deployment_approvals, and_(a.project_id == row.project_id, a.plan_id == p.plan_id))
        .outerjoin(environment_revisions, and_(er.plan_id == p.plan_id, er.operation_id == operation))
        .outerjoin(deployment_closeouts, and_(dc.project_id == row.project_id, dc.operation_id == operation))
        .outerjoin(remote_closeouts, rc.id == operation)
        .outerjoin(observed, true())
        .where(
            b.project_id == row.project_id,
            p.project_id == row.project_id,
            plan_release_id() == release_id,
            b.binding_id.in_(row.binding_ids),
        )
        .distinct(b.binding_id)
        .order_by(b.binding_id, active.desc(), p.created_at.desc(), p.plan_id.desc())
    ).all()
    plans = {plan.binding_id: plan for plan in plan_rows}
    projections = (
        project_deployments_batch(connection, row.project_id, [plan._mapping for plan in plan_rows])
        if plan_rows
        else {}
    )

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

    targets: list[DeliveryDeployment] = []
    for binding_id in row.binding_ids:
        env_id = env_names.get(binding_id)
        plan, attempt, open_todo = plans.get(binding_id), attempts.get(binding_id), open_todos.get(binding_id)
        if open_todo is not None and (not plan or (not plan.active and open_todo.updated_at >= plan.created_at)):
            targets.append(
                DeliveryDeployment(
                    binding_id=binding_id,
                    environment_id=env_id,
                    todo_id=open_todo.todo_id,
                    state="config_needed",
                    reason_code="deployment_configuration_required",
                    resume_by="环境管理员补齐配置并保存采用后自动继续",
                    monitoring_status="disabled" if policy.monitoring == "disabled" else None,
                )
            )
        elif attempt and attempt.outcome != "planned" and (
            not plan or (not plan.active and attempt.created_at > plan.created_at)
        ):
            targets.append(
                DeliveryDeployment(
                    binding_id=binding_id,
                    environment_id=env_id,
                    todo_id=open_todo.todo_id if open_todo is not None else None,
                    state=attempt.outcome,
                    reason_code=attempt.code,
                    resume_by=AUTOPILOT_REASON_RESUME.get(attempt.code or "", "环境管理员补齐配置或排查原因后重新准备计划"),
                    monitoring_status="disabled" if policy.monitoring == "disabled" else None,
                )
            )
        elif not plan:
            targets.append(
                DeliveryDeployment(
                    binding_id=binding_id,
                    environment_id=env_id,
                    monitoring_status="disabled" if policy.monitoring == "disabled" else None,
                )
            )
        else:
            mon_row = mon_by_op.get(plan.operation_id) if plan.operation_id else None
            if mon_row is None:
                mon_row = mon_by_binding.get(binding_id)
            targets.append(
                _build_single_deployment(plan, projections[plan.plan_id], policy=policy, monitoring_row=mon_row)
            )
    return tuple(targets)


def load_related(connection, row) -> tuple[DeliveryRelation, ...]:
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
        json_text(r.value_json, "source", "release_id"),
        json_text(i.value_json, "live_source", "confirmed_release_id"),
        json_text(i.value_json, "confirmed_release_id"),
        json_text(report, "release_id"),
    )
    incident_plan_id = func.coalesce(
        json_text(i.value_json, "live_source", "confirmed_plan_id"),
        json_text(i.value_json, "confirmed_plan_id"),
    )

    rel_conds = [releases.c.delivery_id == row.delivery_id]
    if release_id is not None:
        rel_conds.append(releases.c.release_id == release_id)
    if row.task_id is not None:
        rel_conds.append(releases.c.task_id == row.task_id)
    original = select(releases.c.release_id).where(
        releases.c.project_id == row.project_id,
        or_(*rel_conds),
    )

    relations: list[dict] = []

    if row.origin == "incident_repair":
        self_conds = [r.delivery_id == row.delivery_id]
        if row.task_id is not None:
            self_conds.append(r.task_id == row.task_id)
        relations.extend(
            connection.execute(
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
        )
        if release_id is not None:
            downstream_filter = [release_expr.in_(original)]
            if row.incident_id is not None:
                downstream_filter.append(i.incident_id != row.incident_id)
            relations.extend(
                connection.execute(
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
            )
    else:
        fault_filter = release_expr.in_(original)
        if row.task_id is not None:
            fault_filter = or_(fault_filter, r.task_id == row.task_id)
        if row.incident_id is not None:
            fault_filter = or_(fault_filter, i.incident_id == row.incident_id)
        relations.extend(
            connection.execute(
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
        )

    relations.extend(
        connection.execute(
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
    )

    rework_rel_expr = json_text(e.payload, "release_id")
    rework_filter = rework_rel_expr.in_(original)
    if row.task_id is not None:
        rework_filter = or_(rework_filter, d.task_id == row.task_id)
    relations.extend(
        connection.execute(
            select(
                json_text(e.payload, "binding_id").label("binding_id"),
                rework_rel_expr.label("release_id"),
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
    )

    incident_ids = tuple(dict.fromkeys(rec["incident_id"] for rec in relations if rec.get("incident_id")))
    inc_states: dict[str, str] = {}
    rem_states: dict[str, str] = {}
    restart_by_inc: dict[str, str] = {}
    rollback_by_inc: dict[str, str] = {}
    if incident_ids:
        inc_states = dict(
            connection.execute(
                select(i.incident_id, i.status).where(
                    i.project_id == row.project_id,
                    i.incident_id.in_(incident_ids),
                )
            ).all()
        )
        rem_states = dict(
            connection.execute(
                select(incident_remediation_states.c.incident_id, incident_remediation_states.c.status).where(
                    incident_remediation_states.c.project_id == row.project_id,
                    incident_remediation_states.c.incident_id.in_(incident_ids),
                )
            ).all()
        )
        for resp in connection.execute(
            select(ir.incident_id, ir.kind, ir.target_kind, ir.target_id)
            .where(
                ir.project_id == row.project_id,
                ir.incident_id.in_(incident_ids),
                ir.kind.in_(("restart", "rollback")),
            )
            .order_by(ir.created_at.desc(), ir.response_id.desc())
        ).mappings():
            if resp["kind"] == "restart":
                restart_by_inc.setdefault(resp["incident_id"], resp["target_id"])
            elif resp["kind"] == "rollback" and resp["target_kind"] == "deployment_plan":
                rollback_by_inc.setdefault(resp["incident_id"], resp["target_id"])

    deduped: list[DeliveryRelation] = []
    seen_keys: set[tuple] = set()
    for record in relations:
        if not record.get("release_id"):
            continue
        inc_id = record["incident_id"]
        key = (
            record["binding_id"],
            record["release_id"],
            record["plan_id"],
            inc_id,
            record["repair_task_id"],
            record["repair_delivery_id"],
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped.append(
            DeliveryRelation(
                binding_id=record["binding_id"],
                release_id=record["release_id"],
                plan_id=record["plan_id"],
                incident_id=inc_id,
                incident_state=inc_states.get(inc_id) if inc_id else None,
                remediation_status=rem_states.get(inc_id) if inc_id else None,
                restart_operation_id=restart_by_inc.get(inc_id) if inc_id else None,
                rollback_plan_id=rollback_by_inc.get(inc_id) if inc_id else None,
                repair_task_id=record["repair_task_id"],
                repair_delivery_id=record["repair_delivery_id"],
            )
        )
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


def build_action_hints(
    *,
    row,
    actions: set[str],
    release_id: str | None,
    build_step: DeliveryStep | None,
    release_check: DeliveryStep | None,
    targets: Sequence[DeliveryDeployment],
    related: Sequence[DeliveryRelation],
    active_handoff_id: str | None,
    human_test_session_id: str | None,
    human_test_pending: bool,
    source_push_operation_id: str | None,
) -> tuple[DeliveryActionHint, ...]:
    """根据当前阻塞项与用户权限，生成交付页面可直接触发的结构化动作列表。"""
    hints: list[DeliveryActionHint] = []
    seen: set[tuple[str, str]] = set()

    def _add(
        action: str,
        label: str,
        target_id: str,
        *,
        allowed: bool,
        binding_id: str | None = None,
        rel_id: str | None = None,
        reason_code: str | None = None,
    ) -> None:
        key = (action, target_id)
        if key in seen or len(hints) >= 32:
            return
        seen.add(key)
        hints.append(
            DeliveryActionHint(
                action=action,
                label=label[:80],
                target_id=target_id,
                binding_id=binding_id,
                release_id=rel_id,
                allowed=allowed,
                reason_code=reason_code if allowed else (reason_code or "permission_denied"),
            )
        )

    can_task = "task.command" in actions
    can_manage = "project.manage" in actions
    can_approve = "deployment.approve" in actions
    can_human_test = bool({"human_test.pass", "human_test.skip"} & actions)
    can_handoff = bool({"workspace.handoff", "workspace.write"} & actions)
    can_query_op = bool({"operation.query", "resource.read"} & actions)

    if row.task_id is not None and row.state not in ("completed", "cancelled", "failed") and row.cancel_requested_at is None:
        if row.state == "paused":
            _add("resume_task", "恢复任务", row.task_id, allowed=can_task)
        else:
            _add("pause_task", "暂停任务", row.task_id, allowed=can_task)
        _add("cancel_task", "取消任务", row.task_id, allowed=can_task)

    if active_handoff_id is not None:
        _add("open_handoff", "处理工作区接管", active_handoff_id, allowed=can_handoff, reason_code="workspace_handoff_active")

    if human_test_pending:
        ht_target = human_test_session_id or row.task_id
        if ht_target:
            _add(
                "submit_human_test",
                "提交人工测试结论",
                ht_target,
                allowed=can_human_test,
                reason_code="human_test_required",
            )

    for target in targets:
        env_label = target.environment_id or target.binding_id
        if target.state == "config_needed":
            _add(
                "fill_config",
                f"补齐环境配置（{env_label}）",
                target.todo_id or target.binding_id,
                binding_id=target.binding_id,
                rel_id=release_id,
                allowed=can_manage,
                reason_code=target.reason_code or "deployment_configuration_required",
            )
        elif target.state == "approval_pending" and target.plan_id:
            _add(
                "approve_plan",
                f"审批部署计划（{env_label}）",
                target.plan_id,
                binding_id=target.binding_id,
                rel_id=release_id,
                allowed=can_approve,
                reason_code=target.reason_code,
            )
        elif target.state in ("awaiting_remote_agent", "execution_registered", "needs_reconciliation") and target.operation_id:
            _add(
                "cancel_deployment",
                f"取消部署（{env_label}）",
                target.operation_id,
                binding_id=target.binding_id,
                rel_id=release_id,
                allowed=can_approve,
            )

    if build_step is not None and build_step.state in ("accepted", "running", "failed", "unknown"):
        _add("inspect_operation", "查看构建操作", build_step.object_id, allowed=can_query_op, reason_code=build_step.reason_code)
    if release_check is not None and release_check.state in ("queued", "running", "failed", "revoked"):
        _add("inspect_operation", "查看发布验证", release_check.object_id, allowed=can_query_op, reason_code=release_check.reason_code)
    if source_push_operation_id is not None:
        _add("inspect_operation", "查看代码推送记录", source_push_operation_id, allowed=can_query_op)
    for target in targets:
        if target.operation_id and target.state in ("failed_known", "needs_reconciliation", "partially_applied", "closeout_pending"):
            env_label = target.environment_id or target.binding_id
            _add(
                "inspect_operation",
                f"查看部署操作（{env_label}）",
                target.operation_id,
                binding_id=target.binding_id,
                rel_id=release_id,
                allowed=can_query_op,
                reason_code=target.reason_code,
            )

    for rel in related:
        if rel.incident_id and rel.incident_state != "closed":
            _add(
                "open_incident",
                "查看关联故障",
                rel.incident_id,
                binding_id=rel.binding_id,
                rel_id=rel.release_id,
                allowed=("resource.read" in actions),
            )
    if row.incident_id:
        _add("open_incident", "查看源故障", row.incident_id, rel_id=release_id, allowed=("resource.read" in actions))

    return tuple(hints)
