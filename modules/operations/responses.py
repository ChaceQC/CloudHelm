"""故障处置记录账本与各负责模块实时状态查询。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import re
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.agent_runtime.tables import agent_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import task_completion_reports, task_declarations, tasks
from modules.delivery.deployment_store import approval_operation_id, plan_release_id
from modules.delivery.deployment_tables import (
    deployment_approvals,
    deployment_plans,
    environment_revisions,
)
from modules.delivery.remote_tables import remote_results
from modules.identity.grants import user_display_names
from modules.maintenance.tables import environment_restarts, environment_restores
from modules.operations.response_tables import incident_remediation_states, incident_responses
from packages.contracts.operations.responses import (
    IncidentRemediationStateView,
    IncidentResponseItem,
)

_SERVICE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_MAX_RESPONSE_ITEMS = 256


def _clean_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\x00", "")
    if not text:
        return None
    return text[:limit]


def _to_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _normalize_services(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    result: list[str] = []
    for item in raw:
        if isinstance(item, str) and _SERVICE_KEY_RE.fullmatch(item) and item not in result:
            result.append(item)
            if len(result) >= 16:
                break
    return tuple(result)


def record_incident_response(
    connection,
    *,
    incident_id: str,
    project_id: str,
    binding_id: str,
    kind: str,
    origin: str = "manual",
    target_kind: str,
    target_id: str,
    observation_id: str | None = None,
    observed_at: datetime | None = None,
    environment_revision: int | None = None,
    release_id: str | None = None,
    created_by: str | None = None,
    command_id: str | None = None,
    metadata: dict | None = None,
    response_id: str | None = None,
    created_at: datetime | None = None,
) -> str:
    """幂等登记一条故障处置关联记录；同一目标重复登记时返回已有 response_id。"""
    resolved_id = response_id or f"resp-{uuid4().hex}"
    meta = dict(metadata) if isinstance(metadata, dict) else {}
    values: dict[str, Any] = {
        "response_id": resolved_id,
        "incident_id": incident_id,
        "project_id": project_id,
        "binding_id": binding_id,
        "kind": kind,
        "origin": origin,
        "target_kind": target_kind,
        "target_id": target_id,
        "observation_id": observation_id,
        "observed_at": observed_at,
        "environment_revision": environment_revision,
        "release_id": release_id,
        "created_by": created_by,
        "command_id": command_id,
        "metadata_json": meta,
        "created_at": created_at if created_at is not None else func.clock_timestamp(),
    }
    inserted = connection.scalar(
        pg_insert(incident_responses)
        .values(**values)
        .on_conflict_do_nothing()
        .returning(incident_responses.c.response_id)
    )
    if inserted is not None:
        return str(inserted)
    r = incident_responses.c
    existing = connection.scalar(
        select(r.response_id).where(
            r.incident_id == incident_id,
            r.kind == kind,
            r.target_kind == target_kind,
            r.target_id == target_id,
        )
    )
    if existing is not None:
        return str(existing)
    by_id = connection.execute(
        select(r.response_id, r.incident_id, r.kind, r.target_kind, r.target_id).where(
            r.response_id == resolved_id,
        )
    ).mappings().one_or_none()
    if by_id is not None and (
        by_id["incident_id"] == incident_id
        and by_id["kind"] == kind
        and by_id["target_kind"] == target_kind
        and by_id["target_id"] == target_id
    ):
        return str(by_id["response_id"])
    raise TaskBoundaryError("incident_response_conflict", object_ids=(resolved_id,))


def _load_agent_runs(connection, run_ids: set[str]) -> dict[str, tuple[str, str | None, str | None, datetime | None]]:
    if not run_ids:
        return {}
    r = agent_runs.c
    rows = connection.execute(
        select(r.run_id, r.state, r.result_json).where(r.run_id.in_(tuple(run_ids)))
    ).mappings().all()
    mapped: dict[str, tuple[str, str | None, str | None, datetime | None]] = {}
    for row in rows:
        state = str(row["state"] or "unknown")[:64]
        result = row["result_json"] if isinstance(row["result_json"], dict) else {}
        turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
        handoff = result.get("handoff") if isinstance(result.get("handoff"), dict) else {}
        detail = _clean_text(turn.get("reason_code"), 512)
        summary_parts: list[str] = []
        if isinstance(handoff.get("summary"), str) and handoff["summary"].strip():
            summary_parts.append(handoff["summary"].strip())
        if isinstance(handoff.get("next_action"), str) and handoff["next_action"].strip():
            summary_parts.append("建议：" + handoff["next_action"].strip())
        summary = _clean_text(" ".join(summary_parts), 512) if summary_parts else None
        mapped[row["run_id"]] = (state, detail, summary, None)
    return mapped


def _load_restarts(
    connection,
    operation_ids: set[str],
    now: datetime,
) -> dict[str, tuple[str, str | None, str | None, datetime | None, tuple[str, ...]]]:
    if not operation_ids:
        return {}
    rs = environment_restarts.c
    rows = connection.execute(
        select(rs.operation_id, rs.status, rs.finished_at, rs.value_json).where(
            rs.operation_id.in_(tuple(operation_ids))
        )
    ).mappings().all()
    mapped: dict[str, tuple[str, str | None, str | None, datetime | None, tuple[str, ...]]] = {}
    for row in rows:
        status = str(row["status"] or "unknown")
        val = row["value_json"] if isinstance(row["value_json"], dict) else {}
        plan = val.get("plan") if isinstance(val.get("plan"), dict) else {}
        res = val.get("result") if isinstance(val.get("result"), dict) else {}
        expires_at = _to_utc(plan.get("expires_at"))
        if status in ("pending", "approved") and expires_at is not None and now >= expires_at:
            status = "expired"
        services = _normalize_services(plan.get("services"))
        detail = _clean_text(res.get("reason_code") or val.get("reason_code"), 512)
        summary = _clean_text(
            plan.get("impact") or (f"重启服务：{'、'.join(services)}" if services else None),
            512,
        )
        mapped[row["operation_id"]] = (status[:64], detail, summary, _to_utc(row["finished_at"]), services)
    return mapped


def _load_rollbacks(
    connection,
    project_id: str,
    plan_ids: set[str],
) -> dict[str, tuple[str, str | None, str | None, datetime | None]]:
    if not plan_ids:
        return {}
    dp, da, er = deployment_plans.c, deployment_approvals.c, environment_revisions.c
    approval_op = approval_operation_id()
    plan_rows = connection.execute(
        select(
            dp.plan_id,
            plan_release_id().label("release_id"),
            dp.value_json["steps"].label("steps_json"),
            approval_op.label("operation_id"),
            er.environment_revision.label("env_revision"),
        )
        .select_from(
            deployment_plans
            .outerjoin(deployment_approvals, (da.plan_id == dp.plan_id) & (da.project_id == dp.project_id))
            .outerjoin(environment_revisions, (er.plan_id == dp.plan_id) & (er.operation_id == approval_op))
        )
        .where(dp.project_id == project_id, dp.plan_id.in_(tuple(plan_ids)))
    ).mappings().all()

    op_ids = [row["operation_id"] for row in plan_rows if row["operation_id"]]
    step_map: dict[str, dict[str, dict[str, Any]]] = {}
    if op_ids:
        rr = remote_results.c
        res_rows = connection.execute(
            select(
                rr.operation_id,
                rr.step_id,
                rr.value_json["status"].astext.label("status"),
                rr.value_json["reason_code"].astext.label("reason_code"),
                rr.value_json["observed_at"].astext.label("observed_at"),
            ).where(rr.operation_id.in_(tuple(op_ids)))
        ).mappings().all()
        for rrow in res_rows:
            op_id, step_id = rrow["operation_id"], rrow["step_id"]
            if not op_id or not step_id:
                continue
            observed = _to_utc(rrow["observed_at"])
            existing = step_map.setdefault(op_id, {}).get(step_id)
            if existing is None or (observed is not None and (existing["observed_at"] is None or observed >= existing["observed_at"])):
                step_map[op_id][step_id] = {
                    "status": rrow["status"],
                    "reason_code": rrow["reason_code"],
                    "observed_at": observed,
                }

    mapped: dict[str, tuple[str, str | None, str | None, datetime | None]] = {}
    for row in plan_rows:
        plan_id = row["plan_id"]
        release_id = row["release_id"]
        op_id = row["operation_id"]
        summary = _clean_text(f"回滚至版本 {release_id}" if release_id else "回滚部署计划", 512)
        if not op_id:
            mapped[plan_id] = ("planned", None, summary, None)
            continue
        steps_raw = row["steps_json"] if isinstance(row["steps_json"], list) else []
        step_ids = [item.get("step_id") for item in steps_raw if isinstance(item, dict) and item.get("step_id")]
        steps = step_map.get(op_id, {})
        reason_code = next(
            (v["reason_code"] for v in steps.values() if v["status"] in {"failed_known", "unknown"} and v["reason_code"]),
            None,
        )
        observed_times = [v["observed_at"] for v in steps.values() if v["observed_at"] is not None]
        latest_ts = max(observed_times) if observed_times else None
        if any(v["status"] == "unknown" for v in steps.values()):
            status, finished = "unknown", None
        elif any(v["status"] == "failed_known" for v in steps.values()):
            status, finished = "failed", latest_ts
        elif step_ids and all(sid in steps and steps[sid]["status"] == "succeeded" for sid in step_ids):
            status, finished = "succeeded", latest_ts
        elif steps or row["env_revision"] is not None:
            status, finished = "running", None
        else:
            status, finished = "approved", None
        mapped[plan_id] = (status, _clean_text(reason_code, 512), summary, finished)
    return mapped


def _load_restores(
    connection,
    restore_targets: set[str],
    now: datetime,
) -> dict[str, tuple[str, str | None, str | None, datetime | None]]:
    if not restore_targets:
        return {}
    rt = environment_restores.c
    targets = tuple(restore_targets)
    rows = connection.execute(
        select(
            rt.restore_id, rt.operation_id, rt.backup_id, rt.status, rt.finished_at, rt.plan_json, rt.result_json,
        ).where(or_(rt.restore_id.in_(targets), rt.operation_id.in_(targets)))
    ).mappings().all()
    mapped: dict[str, tuple[str, str | None, str | None, datetime | None]] = {}
    for row in rows:
        status = str(row["status"] or "unknown")
        plan_json = row["plan_json"] if isinstance(row["plan_json"], dict) else {}
        result_json = row["result_json"] if isinstance(row["result_json"], dict) else {}
        if status in ("pending", "approved"):
            inner_plan = plan_json.get("plan") if isinstance(plan_json.get("plan"), dict) else {}
            deadlines = [
                ts for raw in (inner_plan.get("start_before"), plan_json.get("expires_at"))
                if (ts := _to_utc(raw)) is not None
            ]
            if deadlines and now >= min(deadlines):
                status = "expired"
        detail = _clean_text(result_json.get("reason_code") or plan_json.get("reason_code"), 512)
        summary = _clean_text(
            plan_json.get("note") or (f"从备份 {row['backup_id']} 恢复数据" if row["backup_id"] else None),
            512,
        )
        entry = (status[:64], detail, summary, _to_utc(row["finished_at"]))
        mapped[row["restore_id"]] = entry
        mapped[row["operation_id"]] = entry
    return mapped


def _load_tasks(connection, task_ids: set[str]) -> dict[str, tuple[str, str | None, str | None, datetime | None]]:
    if not task_ids:
        return {}
    t, td, tr = tasks.c, task_declarations.c, task_completion_reports.c
    rows = connection.execute(
        select(
            t.task_id,
            t.state,
            t.cancel_requested_at,
            t.cancel_reason,
            t.deleted_at,
            func.coalesce(t.display_title, td.declaration_json["title"].astext).label("title"),
            tr.created_at.label("completed_at"),
        )
        .select_from(
            tasks
            .join(task_declarations, (td.project_id == t.project_id) & (td.declaration_id == t.declaration_id))
            .outerjoin(task_completion_reports, tr.report_id == t.completion_report_id)
        )
        .where(t.task_id.in_(tuple(task_ids)))
    ).mappings().all()
    mapped: dict[str, tuple[str, str | None, str | None, datetime | None]] = {}
    for row in rows:
        if row["deleted_at"] is not None:
            status = "deleted"
        else:
            status = str(row["state"] or "unknown")[:64]
        detail = _clean_text(row["cancel_reason"], 512)
        summary = _clean_text(row["title"], 512)
        finished_at = None
        if status == "completed":
            finished_at = _to_utc(row["completed_at"])
        elif status == "cancelled":
            finished_at = _to_utc(row["cancel_requested_at"])
        mapped[row["task_id"]] = (status, detail, summary, finished_at)
    return mapped


def list_incident_responses(connection, project_id: str, incident_id: str) -> tuple[IncidentResponseItem, ...]:
    """按创建时间升序返回故障的全部处置记录，并实时从各负责模块拉取当前状态与摘要。"""
    r = incident_responses.c
    rows = connection.execute(
        select(incident_responses)
        .where(r.project_id == project_id, r.incident_id == incident_id)
        .order_by(r.created_at.asc(), r.response_id.asc())
        .limit(_MAX_RESPONSE_ITEMS)
    ).mappings().all()
    if not rows:
        return ()

    now = _to_utc(connection.scalar(select(func.clock_timestamp()))) or datetime.now(UTC)
    display_names = user_display_names(connection, (row["created_by"] for row in rows))

    run_ids = {row["target_id"] for row in rows if row["kind"] == "investigation" and row["target_kind"] == "agent_run"}
    restart_ids = {row["target_id"] for row in rows if row["kind"] == "restart" and row["target_kind"] == "restart_operation"}
    rollback_ids = {row["target_id"] for row in rows if row["kind"] == "rollback" and row["target_kind"] == "deployment_plan"}
    restore_ids = {row["target_id"] for row in rows if row["kind"] == "restore" and row["target_kind"] == "restore_operation"}
    task_ids = {
        row["target_id"]
        for row in rows
        if row["kind"] in ("repair", "backmerge") and row["target_kind"] == "task"
    }

    runs_map = _load_agent_runs(connection, run_ids)
    restarts_map = _load_restarts(connection, restart_ids, now)
    rollbacks_map = _load_rollbacks(connection, project_id, rollback_ids)
    restores_map = _load_restores(connection, restore_ids, now)
    tasks_map = _load_tasks(connection, task_ids)

    items: list[IncidentResponseItem] = []
    for row in rows:
        meta = row["metadata_json"] if isinstance(row["metadata_json"], Mapping) else {}
        target_services = _normalize_services(meta.get("target_services"))
        raw_delivery_id = meta.get("delivery_id")
        delivery_id = raw_delivery_id if isinstance(raw_delivery_id, str) and 1 <= len(raw_delivery_id) <= 160 else None

        kind, target_kind, target_id = row["kind"], row["target_kind"], row["target_id"]
        live_status, live_detail, summary, finished_at = "unknown", None, None, None

        if kind == "investigation" and target_kind == "agent_run":
            if target_id in runs_map:
                live_status, live_detail, summary, finished_at = runs_map[target_id]
        elif kind == "restart" and target_kind == "restart_operation":
            if target_id in restarts_map:
                live_status, live_detail, summary, finished_at, restart_svcs = restarts_map[target_id]
                if not target_services and restart_svcs:
                    target_services = restart_svcs
        elif kind == "rollback" and target_kind == "deployment_plan":
            if target_id in rollbacks_map:
                live_status, live_detail, summary, finished_at = rollbacks_map[target_id]
        elif kind == "restore" and target_kind == "restore_operation":
            if target_id in restores_map:
                live_status, live_detail, summary, finished_at = restores_map[target_id]
        elif kind in ("repair", "backmerge") and target_kind == "task":
            if target_id in tasks_map:
                live_status, live_detail, summary, finished_at = tasks_map[target_id]

        items.append(
            IncidentResponseItem(
                response_id=row["response_id"],
                incident_id=row["incident_id"],
                project_id=row["project_id"],
                binding_id=row["binding_id"],
                kind=kind,
                origin=row["origin"],
                target_kind=target_kind,
                target_id=target_id,
                observation_id=row["observation_id"],
                observed_at=_to_utc(row["observed_at"]),
                environment_revision=int(row["environment_revision"]) if row["environment_revision"] is not None else None,
                release_id=row["release_id"],
                target_services=target_services,
                delivery_id=delivery_id,
                created_by=row["created_by"],
                created_by_display_name=display_names.get(row["created_by"]) if row["created_by"] else None,
                command_id=row["command_id"],
                created_at=_to_utc(row["created_at"]) or now,
                live_status=live_status,
                live_detail=live_detail,
                summary=summary,
                finished_at=finished_at,
            )
        )
    return tuple(items)


def read_remediation_state_view(connection, incident_id: str) -> IncidentRemediationStateView | None:
    """读取故障当前的自动处置状态视图；未启用或无记录时返回 None。"""
    s = incident_remediation_states.c
    row = connection.execute(
        select(incident_remediation_states).where(s.incident_id == incident_id)
    ).mappings().one_or_none()
    if row is None:
        return None
    return IncidentRemediationStateView(
        incident_id=row["incident_id"],
        status=row["status"],
        investigate_count=int(row["investigate_count"]),
        restart_count=int(row["restart_count"]),
        rollback_count=int(row["rollback_count"]),
        repair_count=int(row["repair_count"]),
        rework_attempts_used=int(row["rework_attempts_used"]),
        rework_attempts_limit=int(row["rework_attempts_limit"]),
        repair_budget_amount=row["repair_budget_amount"],
        repair_budget_currency=row["repair_budget_currency"],
        repair_budget_spent=row["repair_budget_spent"],
        stop_reason=row["stop_reason"],
        pending_todo_kind=row["pending_todo_kind"],
        pending_target_id=row["pending_target_id"],
        last_action_kind=row["last_action_kind"],
        last_response_id=row["last_response_id"],
        updated_at=_to_utc(row["updated_at"]) or datetime.now(UTC),
    )
