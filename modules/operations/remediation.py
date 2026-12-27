"""故障自动处置编排：统一管理次数与预算限额、动作决策、降级与超限告警。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import re
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.commands import commands, get_by_id
from database.uow import UnitOfWork
from modules.agent_runtime.billing_totals import amount, fee_totals
from modules.agent_runtime.tables import agent_model_requests, agent_runs, agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import operation_closed
from modules.delivery.deployment_store import approval_operation_id, lock_binding, read_object
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_plans,
    environment_authorizations,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.emergency_store import maintenance_pending
from modules.delivery.environment_state import confirmed_plan_record, resolve_environment_runtime
from modules.delivery.preauthorization import current_authorization
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import target_reconciliation_pending
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.maintenance.conflicts import environment_operation_conflict
from modules.maintenance.tables import environment_restores
from modules.operations.autopilot import enqueue_autopilot
from modules.operations.investigation_tables import incident_investigation_runs, incident_investigations
from modules.operations.notifications import enqueue_incident_notifications
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_remediation_states, incident_responses
from modules.operations.tables import incidents, notification_policies
from modules.projects.tables import project_deliveries, projects
from modules.releases.tables import release_validations
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome
from modules.workflow.tables import autopilot_jobs
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.operations.incidents import Incident
from packages.contracts.tasks.requests import TaskBudget

_SAFE_DEDUPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_UNSAFE_DEDUPE_CHARS_RE = re.compile(r"[^A-Za-z0-9_.:-]+")
_SOURCE_UNVERIFIED_CODES = frozenset({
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


def _now_utc(connection, now: datetime | None = None) -> datetime:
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


def _make_dedupe_key(incident_id: str, trigger_key: str) -> str:
    cleaned = _UNSAFE_DEDUPE_CHARS_RE.sub("-", str(trigger_key).strip()).strip("-") or "trigger"
    candidate = f"incident-remediate:{incident_id}:{cleaned}"
    if len(candidate) <= 160 and _SAFE_DEDUPE_RE.fullmatch(candidate):
        return candidate
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:24]
    prefix = f"incident-remediate:{incident_id[:80]}:{digest}"
    return prefix[:160]


def _is_valid_project_command(connection, project_id: str, command_id: str | None) -> bool:
    if not command_id:
        return False
    rec = get_by_id(connection, command_id)
    return bool(
        rec is not None
        and 200 <= rec.status_code < 300
        and rec.envelope.scope.project_id == project_id
        and rec.envelope.scope.resource_kind == "project"
    )


def _resolve_remediation_command_id(
    connection,
    project_id: str,
    incident_id: str,
    preferred_command_id: str | None,
) -> str | None:
    if _is_valid_project_command(connection, project_id, preferred_command_id):
        return preferred_command_id
    inc_row = connection.execute(
        select(incidents.c.binding_id, incidents.c.value_json).where(
            incidents.c.project_id == project_id,
            incidents.c.incident_id == incident_id,
        )
    ).mappings().one_or_none()
    candidates: list[str | None] = []
    if inc_row is not None:
        binding_id = inc_row["binding_id"]
        inc_val = inc_row["value_json"] if isinstance(inc_row["value_json"], Mapping) else {}
        candidates.append(inc_val.get("command_id"))
        grant_cmd = connection.scalar(
            select(environment_authorizations.c.command_id)
            .where(
                environment_authorizations.c.project_id == project_id,
                environment_authorizations.c.binding_id == binding_id,
                environment_authorizations.c.command_id.is_not(None),
            )
            .order_by(environment_authorizations.c.revision.desc())
            .limit(1)
        )
        candidates.append(grant_cmd)
        inv_cmd = connection.scalar(
            select(incident_investigation_runs.c.command_id)
            .where(incident_investigation_runs.c.incident_id == incident_id)
            .order_by(
                incident_investigation_runs.c.created_at.desc(),
                incident_investigation_runs.c.response_id.desc(),
            )
            .limit(1)
        )
        candidates.append(inv_cmd)
        policy_cmd = connection.scalar(
            select(notification_policies.c.command_id)
            .where(notification_policies.c.binding_id == binding_id)
            .order_by(notification_policies.c.revision.desc())
            .limit(1)
        )
        candidates.append(policy_cmd)
    for candidate in candidates:
        if _is_valid_project_command(connection, project_id, candidate):
            return candidate
    c = commands.c
    return connection.scalar(
        select(c.command_id)
        .where(
            c.project_id == project_id,
            c.status_code >= 200,
            c.status_code < 300,
            c.resource_kind == "project",
        )
        .order_by(c.created_at.desc())
        .limit(1)
    )


def ensure_remediation_state(connection, incident, project, now: datetime) -> dict[str, Any]:
    """在行锁下初始化或读取故障自动处置账本，首次写入继承项目的返工上限与修复预算。"""
    incident_id = str(_incident_field(incident, "incident_id"))
    project_id = str(_incident_field(incident, "project_id"))
    binding_id = str(_incident_field(incident, "binding_id"))
    ts = _now_utc(connection, now)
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


def enqueue_auto_remediation(
    connection,
    *,
    client,
    project_id: str,
    incident_id: str,
    trigger_key: str,
    command_id: str | None,
    now: datetime | None = None,
    dedupe_key: str | None = None,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str | None:
    """在同一事务内以确定性去重键入队 incident.auto_remediate，无 client 时安全跳过。"""
    del now
    if client is None:
        return None
    effective_dedupe_key = dedupe_key or _make_dedupe_key(incident_id, trigger_key)
    existing = connection.execute(
        select(autopilot_jobs.c.workflow_id, autopilot_jobs.c.action, autopilot_jobs.c.subject_id).where(
            autopilot_jobs.c.dedupe_key == effective_dedupe_key,
        )
    ).mappings().one_or_none()
    if existing is not None:
        if existing["action"] == "incident.auto_remediate" and existing["subject_id"] == incident_id:
            return str(existing["workflow_id"])
        return None
    effective_cmd = _resolve_remediation_command_id(connection, project_id, incident_id, command_id)
    if effective_cmd is None:
        return None
    return enqueue_autopilot(
        SimpleNamespace(connection=connection),
        client,
        "incident.auto_remediate",
        incident_id,
        effective_cmd,
        effective_dedupe_key,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )


def _append_summary_attempt(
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


def _format_stop_detail(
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
    text = "；".join(parts)
    return text[:512]


def _update_state(
    connection,
    incident_id: str,
    now: datetime,
    **values: Any,
) -> None:
    connection.execute(
        update(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .values(updated_at=_now_utc(connection, now), **values)
    )


def _stop_and_notify(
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
    detail = _format_stop_detail(stop_reason, state, merged_summary, extra=extra_detail)
    merged_summary["last_detail"] = detail
    _update_state(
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
    ts = _now_utc(connection, now)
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


def on_restart_result_in_uow(
    connection,
    *,
    client,
    project_id: str,
    binding_id: str,
    incident_id: str,
    operation_id: str,
    result_status: str,
    command_id: str | None,
    now: datetime,
) -> None:
    """重启结果入库并评估故障后同步处置状态；失败或未启动时唤醒下一轮自动处置。"""
    del binding_id
    ts = _now_utc(connection, now)
    inc_status = connection.scalar(
        select(incidents.c.status).where(
            incidents.c.project_id == project_id,
            incidents.c.incident_id == incident_id,
        )
    )
    if inc_status is None:
        return
    if inc_status in {"resolved", "closed"}:
        sync_remediation_on_recovery(connection, incident_id, ts)
        return

    row = connection.execute(
        select(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is not None:
        summary = _append_summary_attempt(
            row["summary_json"],
            kind="restart",
            outcome=result_status,
            target_id=operation_id,
            now=ts,
        )
        if result_status == "succeeded":
            _update_state(
                connection,
                incident_id,
                ts,
                status="waiting_observation",
                pending_todo_kind=None,
                summary_json=summary,
            )
        elif result_status == "unknown":
            _update_state(
                connection,
                incident_id,
                ts,
                status="waiting_action",
                pending_todo_kind="restart_result_unknown",
                pending_target_id=operation_id,
                summary_json=summary,
            )
        else:
            _update_state(
                connection,
                incident_id,
                ts,
                status="active",
                pending_todo_kind=None,
                summary_json=summary,
            )

    if result_status in {"not_started", "failed", "expired", "invalidated"}:
        enqueue_auto_remediation(
            connection,
            client=client,
            project_id=project_id,
            incident_id=incident_id,
            trigger_key=f"after-restart-{operation_id}",
            command_id=command_id,
            now=ts,
            trigger_kind="restart_finished",
            related_object_kind="restart_operation",
            related_object_id=operation_id,
        )


def on_deployment_succeeded_in_uow(
    connection,
    *,
    project_id: str,
    binding_id: str,
    incident_ids: Sequence[str],
    operation_id: str,
    monitoring_observation,
    now: datetime,
) -> None:
    """回滚或修复部署确认生效并评估恢复后，同步更新对应事故的自动处置状态。"""
    del binding_id
    ts = _now_utc(connection, now)
    for incident_id in dict.fromkeys(incident_ids):
        inc_status = connection.scalar(
            select(incidents.c.status).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            )
        )
        if inc_status is None:
            continue
        mon_status = getattr(monitoring_observation, "status", None) if monitoring_observation is not None else None
        if inc_status in {"resolved", "closed"} and mon_status in {None, "passed"}:
            sync_remediation_on_recovery(connection, incident_id, ts)
            continue
        row = connection.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one_or_none()
        if row is None:
            continue
        summary = _append_summary_attempt(
            row["summary_json"],
            kind=row["last_action_kind"] or "rollback",
            outcome="deployment_confirmed",
            target_id=operation_id,
            now=ts,
        )
        if mon_status in {"gap", "failed"}:
            _update_state(
                connection,
                incident_id,
                ts,
                status="waiting_human",
                pending_todo_kind=f"monitoring_{mon_status}",
                pending_target_id=operation_id,
                summary_json=summary,
            )
        else:
            _update_state(
                connection,
                incident_id,
                ts,
                status="waiting_observation",
                pending_todo_kind=None,
                pending_target_id=operation_id,
                summary_json=summary,
            )


def on_deployment_failed_in_uow(
    connection,
    *,
    client,
    project_id: str,
    incident_ids: Sequence[str],
    operation_id: str,
    reason_code: str | None,
    command_id: str | None,
    now: datetime,
) -> None:
    """关联故障的回滚或修复部署失败/停止时记录结果并同事务唤醒自动处置。"""
    ts = _now_utc(connection, now)
    for incident_id in dict.fromkeys(incident_ids):
        inc_status = connection.scalar(
            select(incidents.c.status).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            )
        )
        if inc_status not in {"investigating", "observing"}:
            continue
        row = connection.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one_or_none()
        if row is not None:
            summary = _append_summary_attempt(
                row["summary_json"],
                kind=row["last_action_kind"] or "repair",
                outcome="deployment_failed",
                target_id=operation_id,
                detail=reason_code,
                now=ts,
            )
            _update_state(
                connection,
                incident_id,
                ts,
                status="active",
                pending_todo_kind=None,
                summary_json=summary,
            )
        enqueue_auto_remediation(
            connection,
            client=client,
            project_id=project_id,
            incident_id=incident_id,
            trigger_key=f"after-deploy-{operation_id}",
            command_id=command_id,
            now=ts,
            trigger_kind="deployment_failed",
            related_object_kind="deployment_operation",
            related_object_id=operation_id,
        )


def record_rework_attempt_in_uow(
    connection,
    *,
    incident_id: str,
    workflow_id: str,
    used: int,
    now: datetime | None = None,
) -> None:
    """幂等递增事故级已用返工次数，避免同一工作流重试导致重复计数。"""
    row = connection.execute(
        select(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is None:
        return
    summary = dict(row["summary_json"] or {})
    counted = list(summary.get("counted_rework_workflows") or [])
    if workflow_id in counted:
        return
    counted.append(workflow_id)
    summary["counted_rework_workflows"] = counted[-64:]
    next_used = max(int(row["rework_attempts_used"]) + 1, int(used))
    _update_state(
        connection,
        incident_id,
        _now_utc(connection, now),
        rework_attempts_used=next_used,
        summary_json=summary,
    )


def on_repair_rework_limit_reached_in_uow(
    connection,
    *,
    client,
    project_id: str,
    incident_id: str,
    task_id: str,
    used: int,
    limit: int,
    command_id: str | None,
    now: datetime | None = None,
    trigger_kind: Literal["repair_rework_limit", "repair_blocked"] = "repair_rework_limit",
    detail: str | None = None,
) -> None:
    """修复任务达到事故级返工上限或开发受阻时同步计数并唤醒自动处置触发停手告警。"""
    ts = _now_utc(connection, now)
    row = connection.execute(
        select(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is not None:
        summary = _append_summary_attempt(
            row["summary_json"],
            kind="repair",
            outcome="rework_limit_reached" if trigger_kind == "repair_rework_limit" else "repair_blocked",
            target_id=task_id,
            detail=detail or f"返工 {used}/{limit}",
            now=ts,
        )
        summary["repair_rework_exhausted_task_id"] = task_id
        _update_state(
            connection,
            incident_id,
            ts,
            rework_attempts_used=max(int(row["rework_attempts_used"]), int(used)),
            summary_json=summary,
        )
    dedupe_prefix = "after-repair-limit" if trigger_kind == "repair_rework_limit" else "after-repair-blocked"
    enqueue_auto_remediation(
        connection,
        client=client,
        project_id=project_id,
        incident_id=incident_id,
        trigger_key=f"{dedupe_prefix}-{task_id}",
        command_id=command_id,
        now=ts,
        trigger_kind=trigger_kind,
        related_object_kind="task",
        related_object_id=task_id,
    )


def _compute_incident_costs(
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


def _latest_recommendation(connection, project_id: str, incident_id: str) -> str | None:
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


def _active_investigation_exists(connection, project_id: str, incident_id: str) -> bool:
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


def _active_rollback_state(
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


def _active_repair_task_id(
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


def _resolve_valid_preauth(uow: UnitOfWork, project_id: str, binding_id: str, now: datetime):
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


def _selectable_restart_services(
    db,
    project_id: str,
    incident: Incident,
    runtime_state,
    confirmed_plan,
) -> tuple[str, ...]:
    from modules.maintenance.restarts import _collect_init_services, collect_database_services

    db_services = collect_database_services(db, project_id, runtime_state, confirmed_plan)
    init_services = _collect_init_services(db, project_id, runtime_state, confirmed_plan)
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


def _choose_action(
    recommendation: str | None,
    allowed: set[str],
    state: Mapping[str, Any],
    incident: Incident,
) -> tuple[str | None, str]:
    """按诊断建议、策略预授权交集和每起事故最多 1 次配额选定本轮动作，或给出停止原因码。"""
    if incident.source == "drift" or recommendation in {"inspect_entry", "inspect", None}:
        return None, "manual_inspection_required"

    counts = {
        "restart": int(state["restart_count"]),
        "rollback": int(state["rollback_count"]),
        "repair": int(state["repair_count"]),
    }
    if recommendation == "request_restart":
        order = ("restart", "rollback", "repair")
    elif recommendation == "request_rollback":
        order = ("rollback", "repair") if counts["rollback"] >= 1 else ("rollback",)
    elif recommendation == "request_repair":
        order = ("repair",)
    else:
        return None, "manual_inspection_required"

    for action in order:
        if action in allowed and counts[action] < 1:
            return action, ""

    if any(counts[action] >= 1 for action in order if action in allowed) or (
        counts["restart"] + counts["rollback"] + counts["repair"] > 0
    ):
        return None, "remediation_limit_reached"
    return None, "remediation_not_authorized"


def _engineering_registration(runtime):
    if getattr(runtime, "engineering", None) is not None:
        registry = getattr(runtime.engineering, "registry", None)
        if registry is not None:
            return getattr(registry, "registration", None)
    if getattr(runtime, "agent_runtime", None) is not None:
        return getattr(runtime.agent_runtime, "engineering_registration", None)
    return None


def _extract_job_info(
    job: AutopilotContext | Mapping[str, Any],
) -> tuple[str, str, str, str | None, str | None, str | None]:
    if isinstance(job, Mapping):
        return (
            str(job["project_id"]),
            str(job["subject_id"]),
            str(job.get("source_command_id") or ""),
            job.get("trigger_kind"),
            job.get("related_object_kind"),
            job.get("related_object_id"),
        )
    return (
        job.project_id,
        job.subject_id,
        job.source_command_id,
        job.trigger_kind,
        job.related_object_kind,
        job.related_object_id,
    )


def _record_forbidden_restart_skip(
    connection,
    incident_id: str,
    state: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    """记录禁止自动重启数据库或初始化服务的跳过说明（避免重复追加），并立即落库。"""
    current_summary = dict(state.get("summary_json") or {})
    attempts = current_summary.get("attempted_actions") or []
    already_recorded = any(
        isinstance(item, Mapping)
        and item.get("kind") == "restart"
        and item.get("outcome") == "skipped_forbidden_service"
        for item in attempts
    )
    if already_recorded:
        summary = current_summary
    else:
        summary = _append_summary_attempt(
            current_summary,
            kind="restart",
            outcome="skipped_forbidden_service",
            detail="数据库或初始化服务禁止自动重启",
            now=now,
        )
    state["summary_json"] = summary
    _update_state(connection, incident_id, now, summary_json=summary)
    return summary


def _plan_remediation_step(
    runtime,
    project_id: str,
    incident_id: str,
    *,
    trigger_kind: str | None = None,
    related_object_id: str | None = None,
):
    """短事务内完成锁定、条件核对与动作选型，绝不在锁内做重 I/O。"""
    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        inc_row = db.execute(
            select(incidents.c.binding_id, incidents.c.status, incidents.c.value_json).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            )
        ).mappings().one_or_none()
        if inc_row is None:
            return AutopilotOutcome("failed", "incident_not_found"), None

        # 按全局锁序先预锁预授权人和项目策略，再锁 environment_bindings -> incidents -> incident_remediation_states。
        preauth_grant = current_authorization(db, project_id, inc_row["binding_id"])
        if preauth_grant.scope is not None and preauth_grant.command_id is not None:
            try:
                lock_current_subject(uow, actor_for_command(uow, preauth_grant.command_id))
                lock_project_policy(uow, project_id)
            except IdentityError:
                pass
        binding_row, binding = lock_binding(db, project_id, inc_row["binding_id"])
        locked_inc = db.execute(
            select(incidents).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            ).with_for_update()
        ).mappings().one_or_none()
        if locked_inc is None:
            return AutopilotOutcome("failed", "incident_not_found"), None
        incident = Incident.model_validate(locked_inc["value_json"])
        project = db.execute(
            select(projects).where(projects.c.project_id == project_id)
        ).mappings().one_or_none()
        if project is None:
            return AutopilotOutcome("failed", "project_not_found"), None

        now = _now_utc(db)
        state = ensure_remediation_state(db, incident, project, now)
        if incident.status in {"resolved", "closed"}:
            sync_remediation_on_recovery(db, incident_id, now)
            return AutopilotOutcome("completed", "incident_recovered"), None

        # 1. 本机应急与结果不明的数据恢复：立即停止自动写入，转人工处理。
        if db.scalar(select(maintenance_pending(binding.installation_id))):
            _update_state(
                db, incident_id, now,
                status="waiting_human",
                stop_reason="emergency_maintenance_active",
                pending_todo_kind="manual_intervention_required",
            )
            return AutopilotOutcome("waiting_user", "manual_intervention_required"), None

        unknown_restore = db.scalar(
            select(environment_restores.c.restore_id).where(
                environment_restores.c.binding_id == binding.binding_id,
                environment_restores.c.status == "unknown",
            ).limit(1)
        )
        if unknown_restore is not None:
            _update_state(
                db, incident_id, now,
                status="waiting_human",
                stop_reason="restore_result_unknown",
                pending_todo_kind="manual_intervention_required",
                pending_target_id=unknown_restore,
            )
            return AutopilotOutcome("waiting_user", "manual_intervention_required"), None

        # 2. 监测断连或执行器切换未核对：绝不发起写入，保持观测等待与告警。
        runtime_state = resolve_environment_runtime(db, project_id, binding_row, now)
        if (
            runtime_state.observation_status in {"missing", "stale", "executor_takeover_pending"}
            or target_reconciliation_pending(db, binding.installation_id)
        ):
            _update_state(
                db, incident_id, now,
                status="waiting_observation",
                pending_todo_kind="monitoring_disconnected",
            )
            return AutopilotOutcome("waiting_external", "monitoring_disconnected"), None

        # 3. 互斥冲突操作、进行中调查、回滚或修复任务检查。
        conflict = environment_operation_conflict(
            db, binding.binding_id, active_deployment_operation_id=binding_row["active_operation_id"], now=now,
        )
        if conflict is not None:
            _update_state(db, incident_id, now, status="waiting_action", pending_target_id=conflict[1])
            return AutopilotOutcome("waiting_external", "remediation_action_in_progress"), None

        if _active_investigation_exists(db, project_id, incident_id):
            _update_state(db, incident_id, now, status="waiting_action")
            return AutopilotOutcome("waiting_external", "investigation_in_progress"), None

        rb_state, rb_target = _active_rollback_state(db, project_id, binding_row, incident_id, now)
        if rb_state == "running":
            _update_state(db, incident_id, now, status="waiting_action", pending_target_id=rb_target)
            return AutopilotOutcome("waiting_external", "rollback_in_progress"), None
        if rb_state == "pending_approval":
            _update_state(
                db, incident_id, now,
                status="waiting_human",
                pending_todo_kind="rollback_approval_required",
                pending_target_id=rb_target,
            )
            return AutopilotOutcome("waiting_user", "rollback_approval_required"), None

        active_repair_task = _active_repair_task_id(
            db,
            project_id,
            incident_id,
            state,
            trigger_kind=trigger_kind,
            related_object_id=related_object_id,
        )
        if active_repair_task is not None:
            _update_state(db, incident_id, now, status="waiting_action", pending_target_id=active_repair_task)
            return AutopilotOutcome("waiting_external", "repair_task_in_progress"), None

        # 4. 费用与预算限额检查。
        repair_currency = state["repair_budget_currency"] or project["default_budget_currency"] or "USD"
        repair_limit = Decimal(state["repair_budget_amount"] or "0")
        unknown_count, repair_spent = _compute_incident_costs(db, project_id, incident_id, repair_currency)
        spent_str = amount(repair_spent)
        _update_state(db, incident_id, now, repair_budget_spent=spent_str)
        state["repair_budget_spent"] = spent_str
        if unknown_count > 0:
            return _stop_and_notify(
                db, incident, state,
                status="stopped",
                stop_reason="remediation_cost_unknown",
                pending_todo_kind="cost_reconciliation_required",
                now=now,
            ), None
        if repair_spent > 0 and repair_spent >= repair_limit:
            return _stop_and_notify(
                db, incident, state,
                status="stopped",
                stop_reason="remediation_budget_exhausted",
                pending_todo_kind="budget_exhausted",
                now=now,
            ), None

        # 5. 计算项目策略与有效环境预授权交集，并结合配额决策动作。
        policy_actions = set((project["delivery_policy"] or {}).get("incident_actions") or ())
        _, grantor, preauth_actions = _resolve_valid_preauth(uow, project_id, binding.binding_id, now)
        allowed = policy_actions & preauth_actions & {"restart", "rollback", "repair"}
        recommendation = _latest_recommendation(db, project_id, incident_id)

        # 若已有修复触及返工上限，直接停止并告警。
        if int(state["repair_count"]) >= 1 and (
            int(state["rework_attempts_used"]) >= int(state["rework_attempts_limit"])
            or trigger_kind in {"repair_rework_limit", "repair_blocked"}
        ):
            return _stop_and_notify(
                db, incident, state,
                status="stopped",
                stop_reason="remediation_limit_reached",
                pending_todo_kind="manual_intervention_required",
                now=now,
            ), None

        chosen, stop_reason = _choose_action(recommendation, allowed, state, incident)
        if chosen == "restart":
            confirmed_obj = confirmed_plan_record(db, binding_row)
            confirmed_plan = confirmed_obj.value if confirmed_obj is not None else None
            restart_services = _selectable_restart_services(db, project_id, incident, runtime_state, confirmed_plan)
            restart_forbidden = not restart_services
            if not restart_forbidden:
                # 重启动作在当前短事务内即可原子落地。
                from modules.maintenance.restarts import create_preauthorized_restart_in_uow

                try:
                    restart_op, response_id = create_preauthorized_restart_in_uow(
                        uow,
                        project_id,
                        binding.binding_id,
                        incident_id=incident_id,
                        services=restart_services,
                        idempotency_key=f"auto-remediate-restart-{incident_id}-{int(state['restart_count']) + 1}",
                    )
                except (TaskBoundaryError, IdentityError) as error:
                    if error.code == "database_or_init_service_restart_forbidden":
                        restart_forbidden = True
                    elif error.code in {"restart_environment_busy", "target_observation_missing", "target_observation_stale"}:
                        todo = "monitoring_disconnected" if "observation" in error.code else "environment_busy"
                        _update_state(db, incident_id, now, status="waiting_observation", pending_todo_kind=todo)
                        return AutopilotOutcome("waiting_external", error.code), None
                    else:
                        summary = _append_summary_attempt(
                            state["summary_json"], kind="restart", outcome="rejected", detail=error.code, now=now,
                        )
                        return _stop_and_notify(
                            db, incident, state,
                            status="waiting_human",
                            stop_reason=error.code,
                            pending_todo_kind="manual_intervention_required",
                            summary=summary,
                            now=now,
                        ), None
                else:
                    summary = _append_summary_attempt(
                        state["summary_json"],
                        kind="restart",
                        outcome="queued",
                        target_id=restart_op.operation_id,
                        detail="、".join(restart_services),
                        now=now,
                    )
                    _update_state(
                        db, incident_id, now,
                        status="waiting_action",
                        restart_count=int(state["restart_count"]) + 1,
                        last_action_kind="restart",
                        last_response_id=response_id,
                        stop_reason=None,
                        pending_todo_kind=None,
                        pending_target_id=restart_op.operation_id,
                        summary_json=summary,
                    )
                    return AutopilotOutcome("waiting_external", "auto_restart_queued"), None

            if restart_forbidden:
                # 受影响服务属于数据库或初始化服务，禁止自动重启；记录跳过并沿降级链尝试回滚或修复。
                summary = _record_forbidden_restart_skip(db, incident_id, state, now)
                chosen, stop_reason = _choose_action(recommendation, allowed - {"restart"}, state, incident)
                if chosen is None:
                    if stop_reason == "remediation_limit_reached":
                        return _stop_and_notify(
                            db, incident, state,
                            status="stopped",
                            stop_reason="remediation_limit_reached",
                            pending_todo_kind="manual_intervention_required",
                            summary=summary,
                            now=now,
                        ), None
                    effective_reason = (
                        "database_or_init_service_restart_forbidden"
                        if stop_reason == "remediation_not_authorized"
                        else stop_reason
                    )
                    return _stop_and_notify(
                        db, incident, state,
                        status="waiting_human",
                        stop_reason=effective_reason,
                        pending_todo_kind="manual_intervention_required",
                        summary=summary,
                        now=now,
                    ), None

        if chosen is None:
            target_status = "stopped" if stop_reason == "remediation_limit_reached" else "waiting_human"
            todo_kind = "manual_inspection_required" if stop_reason == "manual_inspection_required" else "manual_intervention_required"
            return _stop_and_notify(
                db, incident, state,
                status=target_status,
                stop_reason=stop_reason,
                pending_todo_kind=todo_kind,
                now=now,
            ), None

        if chosen == "repair":
            remaining_budget_dec = max(Decimal(0), repair_limit - repair_spent)
            if remaining_budget_dec <= 0:
                return _stop_and_notify(
                    db, incident, state,
                    status="stopped",
                    stop_reason="remediation_budget_exhausted",
                    pending_todo_kind="budget_exhausted",
                    now=now,
                ), None
            remaining_rework = max(0, int(state["rework_attempts_limit"]) - int(state["rework_attempts_used"]))
            return None, {
                "action": "repair",
                "incident": incident,
                "binding_id": binding.binding_id,
                "grantor": grantor,
                "attempt_no": int(state["repair_count"]) + 1,
                "remaining_budget": TaskBudget(amount=amount(remaining_budget_dec), currency=repair_currency),
                "remaining_rework": remaining_rework,
            }

        # chosen == "rollback"
        return None, {
            "action": "rollback",
            "incident": incident,
            "binding_id": binding.binding_id,
            "attempt_no": int(state["rollback_count"]) + 1,
        }


def _finalize_rollback_execution(runtime, project_id: str, incident_id: str, binding_id: str, attempt_no: int) -> AutopilotOutcome:
    from modules.delivery.rollback import execute_preauthorized_rollback

    rb = execute_preauthorized_rollback(
        runtime,
        project_id,
        binding_id,
        incident_id=incident_id,
        idempotency_key=f"auto-remediate-rollback-{incident_id}-{attempt_no}",
    )
    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        now = _now_utc(db)
        inc_row = db.execute(
            select(incidents).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            ).with_for_update()
        ).mappings().one()
        incident = Incident.model_validate(inc_row["value_json"])
        state = db.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one()
        if rb.approved:
            summary = _append_summary_attempt(
                state["summary_json"],
                kind="rollback",
                outcome="queued",
                target_id=rb.operation_id or rb.plan_id,
                detail=rb.release_id,
                now=now,
            )
            _update_state(
                db, incident_id, now,
                status="waiting_action",
                rollback_count=int(state["rollback_count"]) + 1,
                last_action_kind="rollback",
                last_response_id=rb.response_id,
                stop_reason=None,
                pending_todo_kind=None,
                pending_target_id=rb.operation_id or rb.plan_id,
                summary_json=summary,
            )
            return AutopilotOutcome("waiting_external", "auto_rollback_queued")

        if rb.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            _update_state(
                db, incident_id, now,
                status="waiting_observation",
                pending_todo_kind="waiting_host_capacity",
                stop_reason=None,
            )
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")

        todo_map = {
            "migration_risk_confirmation_required": "rollback_migration_risk_confirmation_required",
            "config_needed": "deployment_configuration_required",
            "no_safe_rollback_target": "rollback_target_unavailable",
            "manual_approval_required": "rollback_approval_required",
        }
        todo_kind = todo_map.get(rb.outcome, rb.code or "manual_intervention_required")
        summary = _append_summary_attempt(
            state["summary_json"],
            kind="rollback",
            outcome=rb.outcome,
            target_id=rb.plan_id or rb.todo_id,
            detail=rb.risk_summary or rb.code,
            now=now,
        )
        return _stop_and_notify(
            db, incident, dict(state),
            status="waiting_human",
            stop_reason=rb.code,
            pending_todo_kind=todo_kind,
            pending_target_id=rb.todo_id or rb.plan_id,
            summary=summary,
            extra_detail=rb.risk_summary,
            now=now,
        )


def _finalize_repair_execution(runtime, project_id: str, incident_id: str, plan: Mapping[str, Any]) -> AutopilotOutcome:
    from modules.operations.repair import create_incident_repair

    registration = _engineering_registration(runtime)
    incident: Incident = plan["incident"]
    grantor = plan["grantor"]
    error_code: str | None = None
    repair = None

    if registration is None or grantor is None:
        error_code = "engineering_runtime_unavailable"
    else:
        try:
            repair = create_incident_repair(
                runtime.engine,
                registration,
                grantor,
                project_id,
                incident_id,
                idempotency_key=f"auto-remediate-repair-{incident_id}-{plan['attempt_no']}",
                target_services=incident.affected_services,
                origin="automatic",
                budget_override=plan["remaining_budget"],
                rework_limit=plan["remaining_rework"],
                dbos_client=runtime.client,
                auto_start=True,
                claim_and_acknowledge=False,
            )
        except (TaskBoundaryError, IdentityError) as error:
            error_code = error.code

    with UnitOfWork(runtime.engine) as uow:
        db = uow.connection
        now = _now_utc(db)
        inc_row = db.execute(
            select(incidents).where(
                incidents.c.project_id == project_id,
                incidents.c.incident_id == incident_id,
            ).with_for_update()
        ).mappings().one()
        latest_incident = Incident.model_validate(inc_row["value_json"])
        state = db.execute(
            select(incident_remediation_states)
            .where(incident_remediation_states.c.incident_id == incident_id)
            .with_for_update()
        ).mappings().one()

        if repair is not None:
            summary = _append_summary_attempt(
                state["summary_json"],
                kind="repair",
                outcome="queued",
                target_id=repair.task_id,
                detail=repair.maintenance_branch,
                now=now,
            )
            _update_state(
                db, incident_id, now,
                status="waiting_action",
                repair_count=int(state["repair_count"]) + 1,
                last_action_kind="repair",
                last_response_id=repair.response_id,
                stop_reason=None,
                pending_todo_kind=None,
                pending_target_id=repair.task_id,
                summary_json=summary,
            )
            return AutopilotOutcome("waiting_external", "auto_repair_queued")

        assert error_code is not None
        if error_code in {
            "repair_environment_busy",
            "target_observation_missing",
            "target_observation_stale",
            "executor_takeover_observation_pending",
        }:
            todo = (
                "monitoring_disconnected"
                if "observation" in error_code or "takeover" in error_code
                else "environment_busy"
            )
            _update_state(db, incident_id, now, status="waiting_observation", pending_todo_kind=todo)
            return AutopilotOutcome("waiting_external", error_code)

        todo_kind = "source_unverified" if error_code in _SOURCE_UNVERIFIED_CODES else "manual_intervention_required"
        summary = _append_summary_attempt(
            state["summary_json"],
            kind="repair",
            outcome="blocked",
            detail=error_code,
            now=now,
        )
        return _stop_and_notify(
            db, latest_incident, dict(state),
            status="waiting_human",
            stop_reason=error_code,
            pending_todo_kind=todo_kind,
            summary=summary,
            now=now,
        )


def execute_auto_remediation(runtime, job: AutopilotContext | Mapping[str, Any]) -> AutopilotOutcome:
    """执行故障自动处置编排：短事务决策并按需在事务外执行回滚预检或修复任务创建。"""
    project_id, incident_id, _, trigger_kind, _, related_object_id = _extract_job_info(job)
    outcome, action_plan = _plan_remediation_step(
        runtime,
        project_id,
        incident_id,
        trigger_kind=trigger_kind,
        related_object_id=related_object_id,
    )
    if outcome is not None:
        return outcome
    assert action_plan is not None
    if action_plan["action"] == "rollback":
        return _finalize_rollback_execution(
            runtime, project_id, incident_id, action_plan["binding_id"], action_plan["attempt_no"],
        )
    return _finalize_repair_execution(runtime, project_id, incident_id, action_plan)
