"""事故与环境运行态读取、自动处置账本维护及预授权、限额与冲突资格检查。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.uow import UnitOfWork
from modules.agent_runtime.billing_totals import fee_totals
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import operation_closed
from modules.delivery.deployment_store import approval_operation_id, read_object
from modules.delivery.deployment_tables import deployment_approvals
from modules.delivery.preauthorization import current_authorization
from modules.delivery.remote_store import step_results
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.notifications import enqueue_incident_notifications
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_remediation_states, incident_responses
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations
from modules.common.outcomes import AutopilotOutcome
from packages.contracts.operations.incidents import Incident

SOURCE_UNVERIFIED_CODES = frozenset({
    "repair_source_unverified",
    "repair_source_not_deployed",
    "repair_target_services_required",
    "repair_services_multiple_releases",
    "repair_release_mismatch",
    "repair_configuration_mismatch",
    "repair_image_mismatch",
    "repair_operation_mismatch",
    "repair_database_mismatch",
    "repair_environment_drift",
    "repair_repository_mismatch",
    "managed_source_read_only",
    "repair_commit_unavailable",
})
REMEDIATION_REASON_LABELS: dict[str, str] = {
    "remediation_budget_exhausted": "自动修复预算已用尽",
    "remediation_cost_unknown": "存在未结算的模型费用，需先完成费用核对",
    "remediation_limit_reached": "已达到单起故障自动处置次数或返工上限",
    "remediation_not_authorized": "当前项目策略或环境预授权未允许可用的自动处置动作",
    "manual_inspection_required": "当前诊断建议人工排查现场",
    "manual_intervention_required": "环境处于需要人工介入的状态",
    "emergency_maintenance_active": "目标机处于本机应急模式，已暂停自动写入",
    "restore_result_unknown": "数据恢复结果不明，已暂停自动写入等待人工核对",
    "database_or_init_service_restart_forbidden": "受影响服务属于数据库或初始化服务，禁止自动重启",
    "no_safe_rollback_target": "没有可安全回滚的历史稳定版本",
    "rollback_migration_risk_confirmation_required": "回滚涉及未确认的数据库迁移风险，需人工确认",
    "deployment_configuration_required": "回滚目标版本缺少必要的环境配置",
    "deployment_manual_approval_required": "回滚计划未满足环境预授权条件，需人工审批",
    "source_unverified": "线上版本来源未核实或存在混合多版本，需人工指定修复范围",
    "engineering_runtime_unavailable": "后台工程运行环境暂不可用，无法自动创建修复任务",
    "permission_denied": "预授权人当前权限不足以发起自动修复任务",
    "monitoring_disconnected": "监测通道暂未连接，自动处置等待新观测",
    "rollback_approval_required": "回滚计划等待人工审批",
    "rollback_target_unavailable": "没有可安全回滚的历史稳定版本",
    "monitoring_gap": "部署后监测探针存在缺口，需人工核对",
    "monitoring_failed": "部署后首轮监测未通过，需人工核对",
}
_ACTION_LABELS = {
    "investigation": "自动调查",
    "restart": "自动重启",
    "rollback": "自动回滚",
    "repair": "自动修复",
}


def now_utc(connection, now: datetime | None = None) -> datetime:
    if now is not None:
        return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    db_now = connection.scalar(select(func.clock_timestamp()))
    if db_now is None:
        return datetime.now(UTC)
    return db_now.astimezone(UTC) if db_now.tzinfo is not None else db_now.replace(tzinfo=UTC)


def _incident_field(incident: Incident | Mapping[str, Any], name: str) -> Any:
    return incident[name] if isinstance(incident, Mapping) else getattr(incident, name)


def _row_field(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def ensure_remediation_state(connection, incident, project, now: datetime) -> dict[str, Any]:
    """在行锁下初始化或读取故障自动处置账本，首次写入继承项目的返工上限与修复预算。"""
    incident_id = str(_incident_field(incident, "incident_id"))
    project_id = str(_incident_field(incident, "project_id"))
    binding_id = str(_incident_field(incident, "binding_id"))
    ts = now_utc(connection, now)
    rework_limit = int(_row_field(project, "max_auto_rework_attempts", 0) or 0)
    budget_amount = str(_row_field(project, "default_budget_amount", "0") or "0")
    budget_currency = str(_row_field(project, "default_budget_currency", "USD") or "USD")

    connection.execute(
        pg_insert(incident_remediation_states)
        .values(
            incident_id=incident_id,
            project_id=project_id,
            binding_id=binding_id,
            status="active",
            investigate_count=0,
            restart_count=0,
            rollback_count=0,
            repair_count=0,
            rework_attempts_used=0,
            rework_attempts_limit=rework_limit,
            repair_budget_amount=budget_amount,
            repair_budget_currency=budget_currency,
            repair_budget_spent="0",
            summary_json={"attempted_actions": []},
            updated_at=ts,
        )
        .on_conflict_do_nothing(index_elements=[incident_remediation_states.c.incident_id])
    )
    row = connection.execute(
        select(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one()
    return dict(row)


def append_summary_attempt(
    summary: Mapping[str, Any] | None,
    *,
    kind: str,
    outcome: str,
    target_id: str | None = None,
    detail: str | None = None,
    now: datetime,
) -> dict[str, Any]:
    data = dict(summary) if isinstance(summary, Mapping) else {}
    attempts = list(data.get("attempted_actions") or [])
    entry: dict[str, Any] = {
        "kind": kind,
        "outcome": outcome,
        "at": now.astimezone(UTC).isoformat(),
    }
    if target_id:
        entry["target_id"] = target_id
    if detail:
        entry["detail"] = detail[:200]
    attempts.append(entry)
    data["attempted_actions"] = attempts[-24:]
    return data


def format_stop_detail(
    reason_code: str,
    state: Mapping[str, Any],
    summary: Mapping[str, Any],
    *,
    extra: str | None = None,
) -> str:
    reason_text = REMEDIATION_REASON_LABELS.get(reason_code, f"自动处置因 {reason_code} 停止")
    tried: list[str] = []
    if int(state.get("investigate_count") or 0) > 0:
        tried.append(f"调查 {int(state['investigate_count'])} 次")
    if int(state.get("restart_count") or 0) > 0:
        tried.append(f"重启 {int(state['restart_count'])} 次")
    if int(state.get("rollback_count") or 0) > 0:
        tried.append(f"回滚 {int(state['rollback_count'])} 次")
    if int(state.get("repair_count") or 0) > 0:
        tried.append(f"修复 {int(state['repair_count'])} 次")
    rework_used = int(state.get("rework_attempts_used") or 0)
    rework_limit = int(state.get("rework_attempts_limit") or 0)
    if rework_used > 0:
        tried.append(f"自动返工 {rework_used}/{rework_limit} 次")

    attempts_list = summary.get("attempted_actions") if isinstance(summary, Mapping) else None
    if not tried and isinstance(attempts_list, list) and attempts_list:
        for item in attempts_list[-4:]:
            if isinstance(item, Mapping):
                label = _ACTION_LABELS.get(str(item.get("kind")), str(item.get("kind") or "动作"))
                out = str(item.get("outcome") or "")
                tried.append(f"{label}({out})" if out else label)

    tried_text = "、".join(tried) if tried else "尚未执行变更动作"
    parts = [f"原因：{reason_text}", f"已尝试：{tried_text}"]
    if extra:
        parts.append(extra.strip())
    parts.append("请值班人员进入故障详情页核对当前现场并人工接手。")
    return "；".join(parts)[:512]


def update_remediation_state(
    connection,
    incident_id: str,
    now: datetime,
    **values: Any,
) -> None:
    connection.execute(
        update(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .values(updated_at=now_utc(connection, now), **values)
    )


def stop_and_notify(
    connection,
    incident: Incident,
    state: Mapping[str, Any],
    *,
    status: str,
    stop_reason: str,
    pending_todo_kind: str | None,
    pending_target_id: str | None = None,
    summary: dict[str, Any] | None = None,
    extra_detail: str | None = None,
    now: datetime,
) -> AutopilotOutcome:
    merged_summary = dict(summary if summary is not None else (state.get("summary_json") or {}))
    merged_summary["stop_reason"] = stop_reason
    merged_summary["incident_status"] = incident.status
    detail = format_stop_detail(stop_reason, state, merged_summary, extra=extra_detail)
    merged_summary["last_detail"] = detail
    update_remediation_state(
        connection,
        incident.incident_id,
        now,
        status=status,
        stop_reason=stop_reason,
        pending_todo_kind=pending_todo_kind,
        pending_target_id=pending_target_id,
        summary_json=merged_summary,
    )
    enqueue_incident_notifications(connection, incident, "remediation_stopped", now, detail=detail)
    return AutopilotOutcome("waiting_user", stop_reason)


def sync_remediation_on_recovery_in_uow(
    uow,
    incident_id: str,
    new_state: str = "resolved",
    *,
    now: datetime | None = None,
) -> None:
    """在当前事务内将已恢复或已关闭事故的自动处置状态同步收口并清空待办。"""
    if new_state not in {"resolved", "closed"}:
        return
    connection = uow.connection if hasattr(uow, "connection") else uow
    ts = now_utc(connection, now)
    row = connection.execute(
        select(incident_remediation_states.c.status, incident_remediation_states.c.summary_json)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        return
    summary = dict(row["summary_json"] or {})
    if row["status"] == "recovered" and summary.get("incident_status") == new_state:
        return
    summary["incident_status"] = new_state
    connection.execute(
        update(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .values(
            status="recovered",
            stop_reason=None,
            pending_todo_kind=None,
            pending_target_id=None,
            summary_json=summary,
            updated_at=ts,
        )
    )


def sync_remediation_on_recovery(connection, incident_id: str, now: datetime) -> None:
    """故障进入已恢复或已关闭时同步收口自动处置状态。"""
    sync_remediation_on_recovery_in_uow(connection, incident_id, "resolved", now=now)


def compute_incident_costs(
    connection,
    project_id: str,
    incident_id: str,
    repair_currency: str,
) -> tuple[int, Decimal]:
    """汇总事故调查与全部关联修复任务的未结算请求数和已消耗修复费用。"""
    inv_currency = connection.scalar(
        select(incident_investigations.c.budget_currency).where(
            incident_investigations.c.incident_id == incident_id,
        )
    ) or repair_currency
    inv_reqs = (
        select(agent_model_requests.c.request_record_id, agent_model_requests.c.reserved_cost)
        .select_from(agent_model_requests.join(agent_runs).join(agent_sessions))
        .where(agent_sessions.c.incident_id == incident_id)
        .subquery()
    )
    inv_totals = connection.execute(fee_totals(inv_reqs, inv_currency)).one()
    unknown_count = int(inv_totals.unknown_request_count or 0)

    repair_task_ids = set(
        connection.scalars(
            select(incident_repairs.c.task_id).where(
                incident_repairs.c.project_id == project_id,
                incident_repairs.c.incident_id == incident_id,
            )
        ).all()
    )
    delivery_task_ids = connection.scalars(
        select(project_deliveries.c.task_id).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.incident_id == incident_id,
            project_deliveries.c.task_id.is_not(None),
        )
    ).all()
    repair_task_ids.update(delivery_task_ids)

    repair_spent = Decimal(0)
    if repair_task_ids:
        rep_reqs = (
            select(agent_model_requests.c.request_record_id, agent_model_requests.c.reserved_cost)
            .select_from(agent_model_requests.join(agent_runs).join(agent_sessions))
            .where(agent_sessions.c.task_id.in_(tuple(repair_task_ids)))
            .subquery()
        )
        rep_totals = connection.execute(fee_totals(rep_reqs, repair_currency)).one()
        unknown_count += int(rep_totals.unknown_request_count or 0)
        repair_spent = Decimal(rep_totals.effective_budget_cost or 0)
    return unknown_count, repair_spent


def latest_recommendation(connection, project_id: str, incident_id: str) -> str | None:
    run_table, runs = incident_investigation_runs.c, agent_runs.c
    rows = connection.execute(
        select(runs.state, runs.result_json)
        .select_from(incident_investigation_runs.join(agent_runs, runs.run_id == run_table.run_id))
        .where(run_table.project_id == project_id, run_table.incident_id == incident_id)
        .order_by(run_table.created_at.desc(), run_table.response_id.desc())
        .limit(8)
    ).mappings().all()
    for row in rows:
        if row["state"] != "succeeded" or not isinstance(row["result_json"], Mapping):
            continue
        turn = row["result_json"].get("turn") or {}
        handoff = row["result_json"].get("handoff") or {}
        if turn.get("reason_code") == "agent_diagnosis_ready":
            req = handoff.get("requested_action")
            if isinstance(req, str) and req:
                return req
            break
    report = connection.scalar(
        select(incident_investigations.c.report_json).where(
            incident_investigations.c.incident_id == incident_id,
        )
    )
    if isinstance(report, Mapping):
        rec = report.get("recommendation")
        if isinstance(rec, str) and rec:
            return rec
    return None


def active_investigation_exists(connection, project_id: str, incident_id: str) -> bool:
    rt, ar = incident_investigation_runs.c, agent_runs.c
    found = connection.scalar(
        select(rt.run_id)
        .select_from(incident_investigation_runs.join(agent_runs, ar.run_id == rt.run_id))
        .where(
            rt.project_id == project_id,
            rt.incident_id == incident_id,
            ar.state.in_(("queued", "running")),
        )
        .limit(1)
    )
    return found is not None


def active_rollback_state(
    connection,
    project_id: str,
    binding_row: Mapping[str, Any],
    incident_id: str,
    now: datetime,
) -> tuple[str | None, str | None]:
    """检查关联回滚计划状态：返回 ('running', op_id) / ('pending_approval', plan_id) / (None, None)。"""
    ir = incident_responses.c
    plan_ids = connection.scalars(
        select(ir.target_id)
        .where(
            ir.project_id == project_id,
            ir.incident_id == incident_id,
            ir.kind == "rollback",
            ir.target_kind == "deployment_plan",
        )
        .order_by(ir.created_at.desc())
        .limit(8)
    ).all()
    for plan_id in plan_ids:
        try:
            plan = read_object(connection, project_id, "plan", plan_id).value
        except TaskBoundaryError:
            continue
        approval_op = connection.scalar(
            select(approval_operation_id()).where(
                deployment_approvals.c.project_id == project_id,
                deployment_approvals.c.plan_id == plan_id,
            )
        )
        if approval_op is None:
            if (
                plan.start_before > now
                and plan.expected_state.environment_revision == binding_row["environment_revision"]
            ):
                return "pending_approval", plan_id
            continue
        if operation_closed(connection, approval_op) or cancellation_status(connection, approval_op) == "stopped":
            continue
        results = step_results(connection, approval_op)
        if any(res.status == "failed_known" for res in results.values()):
            continue
        if plan.steps and all(s.step_id in results and results[s.step_id].status == "succeeded" for s in plan.steps):
            continue
        return "running", approval_op
    return None, None


def active_repair_task_id(
    connection,
    project_id: str,
    incident_id: str,
    state: Mapping[str, Any],
    *,
    trigger_kind: str | None = None,
    related_object_id: str | None = None,
) -> str | None:
    """检查是否仍有在途的修复任务（绝不计入 backmerge 草稿任务）。"""
    rep = incident_repairs.c
    rows = connection.execute(
        select(rep.task_id, rep.delivery_id, tasks.c.state)
        .select_from(incident_repairs.join(tasks, tasks.c.task_id == rep.task_id))
        .where(
            rep.project_id == project_id,
            rep.incident_id == incident_id,
            tasks.c.deleted_at.is_(None),
        )
        .order_by(rep.created_at.desc())
        .limit(8)
    ).mappings().all()
    exhausted_task = (state.get("summary_json") or {}).get("repair_rework_exhausted_task_id")
    limit_reached = int(state["rework_attempts_used"]) >= int(state["rework_attempts_limit"])
    for row in rows:
        task_id, task_state = row["task_id"], row["state"]
        if task_state in {"cancelled", "failed"}:
            continue
        if task_state in {"draft", "active", "paused", "waiting_input"}:
            if (
                task_id == exhausted_task
                or (
                    trigger_kind in {"repair_rework_limit", "repair_blocked"}
                    and related_object_id == task_id
                )
                or (limit_reached and task_state in {"paused", "waiting_input"})
            ):
                continue
            return task_id
        # 已完成的修复任务：若发布验证或部署仍在进行中，仍等待其结束。
        if task_state == "completed" and row["delivery_id"]:
            val_pending = connection.scalar(
                select(release_validations.c.operation_id).where(
                    release_validations.c.project_id == project_id,
                    release_validations.c.delivery_id == row["delivery_id"],
                    release_validations.c.state.in_(("queued", "running")),
                ).limit(1)
            )
            if val_pending is not None:
                return task_id
    return None


def resolve_valid_preauth(uow: UnitOfWork, project_id: str, binding_id: str, now: datetime):
    db = uow.connection
    grant = current_authorization(db, project_id, binding_id)
    if (
        grant.scope is None
        or grant.command_id is None
        or grant.updated_by is None
        or now >= grant.scope.expires_at
    ):
        return None, None, set()
    try:
        grantor = actor_for_command(uow, grant.command_id)
        resource = AuthoritativeResource(project_id, "project", project_id)
        authorize_current(uow, grantor, resource, "project.manage")
        authorize_current(uow, grantor, resource, "deployment.approve")
    except IdentityError:
        return None, None, set()
    actions = set(grant.scope.actions)
    if "restart" in actions:
        try:
            authorize_current(uow, grantor, resource, "maintenance.approve")
        except IdentityError:
            actions.discard("restart")
    return grant, grantor, actions


def selectable_restart_services(
    db,
    project_id: str,
    incident: Incident,
    runtime_state,
    confirmed_plan,
) -> tuple[str, ...]:
    from modules.maintenance.restarts import collect_init_services, collect_database_services

    db_services = collect_database_services(db, project_id, runtime_state, confirmed_plan)
    init_services = collect_init_services(db, project_id, runtime_state, confirmed_plan)
    forbidden = db_services | init_services

    candidates: list[str] = []
    for svc in incident.affected_services:
        if svc in runtime_state.services and svc not in forbidden and svc not in candidates:
            candidates.append(svc)
    if not candidates:
        for role, origin in sorted(runtime_state.services.items()):
            if role in forbidden or origin.state == "missing":
                continue
            if origin.state != "running" and role not in candidates:
                candidates.append(role)
    if not candidates and not incident.affected_services:
        for role, origin in sorted(runtime_state.services.items()):
            if role in forbidden or origin.state == "missing":
                continue
            if role not in candidates:
                candidates.append(role)
    return tuple(candidates[:16])


def update_remediation_summary_in_uow(connection, *, incident_id: str, summary_json: dict[str, Any], now: datetime) -> None:
    """更新自动处置状态账本的摘要字段。"""
    connection.execute(
        update(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .values(summary_json=summary_json, updated_at=now)
    )


def record_remediation_investigation_started_in_uow(
    connection,
    *,
    incident_id: str,
    investigate_count: int,
    response_id: str,
    now: datetime,
) -> None:
    """自动调查启动后，更新故障自动处置账本为等待动作状态并递增调查次数。"""
    connection.execute(
        update(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .values(
            status="waiting_action",
            investigate_count=investigate_count,
            last_action_kind="investigation",
            last_response_id=response_id,
            updated_at=now,
        )
    )
