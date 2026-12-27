"""自动处置工作流去重入队与重启、部署、返工事件结果回调。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import hashlib
import re
from types import SimpleNamespace
from typing import Literal

from sqlalchemy import select

from database.commands import commands, get_by_id
from modules.delivery.deployment_tables import environment_authorizations
from modules.operations.autopilot import enqueue_autopilot
from modules.operations.investigation_tables import incident_investigation_runs
from modules.operations.remediation_context import (
    append_summary_attempt,
    now_utc,
    sync_remediation_on_recovery,
    update_remediation_state,
)
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents, notification_policies
from modules.workflow.tables import autopilot_jobs

_SAFE_DEDUPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_UNSAFE_DEDUPE_CHARS_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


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
    ts = now_utc(connection, now)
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
        summary = append_summary_attempt(
            row["summary_json"],
            kind="restart",
            outcome=result_status,
            target_id=operation_id,
            now=ts,
        )
        if result_status == "succeeded":
            update_remediation_state(
                connection, incident_id, ts,
                status="waiting_observation",
                pending_todo_kind=None,
                summary_json=summary,
            )
        elif result_status == "unknown":
            update_remediation_state(
                connection, incident_id, ts,
                status="waiting_action",
                pending_todo_kind="restart_result_unknown",
                pending_target_id=operation_id,
                summary_json=summary,
            )
        else:
            update_remediation_state(
                connection, incident_id, ts,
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
    ts = now_utc(connection, now)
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
        summary = append_summary_attempt(
            row["summary_json"],
            kind=row["last_action_kind"] or "rollback",
            outcome="deployment_confirmed",
            target_id=operation_id,
            now=ts,
        )
        if mon_status in {"gap", "failed"}:
            update_remediation_state(
                connection, incident_id, ts,
                status="waiting_human",
                pending_todo_kind=f"monitoring_{mon_status}",
                pending_target_id=operation_id,
                summary_json=summary,
            )
        else:
            update_remediation_state(
                connection, incident_id, ts,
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
    ts = now_utc(connection, now)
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
            summary = append_summary_attempt(
                row["summary_json"],
                kind=row["last_action_kind"] or "repair",
                outcome="deployment_failed",
                target_id=operation_id,
                detail=reason_code,
                now=ts,
            )
            update_remediation_state(
                connection, incident_id, ts,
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
    update_remediation_state(
        connection,
        incident_id,
        now_utc(connection, now),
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
    ts = now_utc(connection, now)
    row = connection.execute(
        select(incident_remediation_states)
        .where(incident_remediation_states.c.incident_id == incident_id)
        .with_for_update()
    ).mappings().one_or_none()
    if row is not None:
        summary = append_summary_attempt(
            row["summary_json"],
            kind="repair",
            outcome="rework_limit_reached" if trigger_kind == "repair_rework_limit" else "repair_blocked",
            target_id=task_id,
            detail=detail or f"返工 {used}/{limit}",
            now=ts,
        )
        summary["repair_rework_exhausted_task_id"] = task_id
        update_remediation_state(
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
