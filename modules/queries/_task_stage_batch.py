"""按页批量预加载任务只读事实并调用统一判定函数计算任务阶段与待处理提示。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, case, func, or_, select, tuple_
from sqlalchemy.engine import Connection

from database.json_access import json_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.facts import project_merged_stage_blockers
from modules.tasks.tables import task_wait_conditions, work_items
from modules.queries.project_operation_support import load_release_validation_diagnostics
from modules.queries.task_stage import (
    MERGE_UNKNOWN_EVENTS,
    TaskStageInputs,
    evaluate_task_stage,
    parse_release_validation_row,
)
from modules.integration.composition import SCHEMA as COMPOSITION_SCHEMA
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.handoff_tables import workspace_handoffs
from packages.contracts.identity.auth import Principal
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.control import CancellationIntent
from packages.contracts.tasks.results import TaskAttention, TaskStage
from packages.contracts.tasks.work_items import WorkItemRequirements


@dataclass(frozen=True, slots=True)
class TaskBatchState:
    stage: TaskStage
    attention: TaskAttention | None
    work_item_count: int
    required_total: int
    required_done: int
    delivery_id: str | None
    updated_at: datetime
    cancellation: CancellationIntent | None
    active_human_test: Mapping[str, Any] | None


def _cancellation_intent(task: Mapping[str, Any]) -> CancellationIntent | None:
    if task["cancel_requested_at"] is None:
        return None
    return CancellationIntent(
        command_id=task["cancel_command_id"],
        cancel_requested_at=task["cancel_requested_at"].astimezone(UTC),
        cancel_requested_by=Principal.model_validate(task["cancel_requested_by"]),
        cancel_reason=task["cancel_reason"],
        control_revision=task["cancel_control_revision"],
    )


def _load_work_items(connection: Connection, task_ids: tuple[str, ...]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {tid: [] for tid in task_ids}
    rows = connection.execute(
        select(
            work_items.c.task_id,
            work_items.c.work_item_id,
            work_items.c.state,
            work_items.c.required,
            work_items.c.blocked_reason,
            work_items.c.run_requirements_json,
        )
        .where(work_items.c.task_id.in_(task_ids))
        .order_by(work_items.c.work_item_id)
    ).mappings()
    for row in rows:
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        grouped[row["task_id"]].append(
            SimpleNamespace(
                work_item_id=row["work_item_id"],
                state=row["state"],
                required=bool(row["required"]),
                blocked_reason=row["blocked_reason"],
                assignment=getattr(req, "assignment", None),
            )
        )
    return grouped


def _load_updated_at(connection: Connection, project_id: str, task_ids: tuple[str, ...]) -> dict[str, datetime]:
    rows = connection.execute(
        select(event_log.c.aggregate_id, func.max(event_log.c.created_at).label("last_at"))
        .where(
            event_log.c.project_id == project_id,
            event_log.c.aggregate_kind == "task",
            event_log.c.aggregate_id.in_(task_ids),
        )
        .group_by(event_log.c.aggregate_id)
    ).all()
    return {task_id: last_at for task_id, last_at in rows if last_at is not None}


def _load_waiting_input_main_sessions(connection: Connection, task_ids: tuple[str, ...]) -> set[str]:
    if not task_ids:
        return set()
    s = agent_sessions.c
    waiting: set[str] = set()
    for row in connection.execute(
        select(s.task_id, s.state)
        .where(
            s.task_id.in_(task_ids),
            s.deleted_at.is_(None),
            s.parent_session_id.is_(None),
            s.session_kind == "primary",
        )
        .distinct(s.task_id, s.work_item_id)
        .order_by(
            s.task_id,
            s.work_item_id,
            s.last_activity_at.desc(),
            s.created_at.desc(),
            s.session_id.desc(),
        )
    ).mappings():
        if row["state"] == "waiting_input":
            waiting.add(row["task_id"])
    return waiting


def _load_agent_activity(
    connection: Connection, task_ids: tuple[str, ...],
) -> tuple[dict[str, frozenset[str]], dict[str, list[Mapping[str, Any]]]]:
    if not task_ids:
        return {}, {}
    r, s = agent_runs.c, agent_sessions.c
    active_roles_raw: dict[str, set[str]] = {}
    for row in connection.execute(
        select(
            s.task_id,
            json_text(r.start_json, "policy", "role").label("role"),
        )
        .select_from(agent_runs.join(agent_sessions, s.session_id == r.session_id))
        .where(
            s.task_id.in_(task_ids),
            s.deleted_at.is_(None),
            r.state.in_(("queued", "running")),
        )
    ).mappings():
        if row["role"]:
            active_roles_raw.setdefault(row["task_id"], set()).add(row["role"])

    latest_runs: dict[str, list[Mapping[str, Any]]] = {}
    sub = (
        select(
            s.task_id,
            r.run_id,
            r.session_id,
            r.state,
            r.created_at,
            json_text(r.start_json, "policy", "role").label("role"),
            json_text(r.start_json, "context", "work_item_id").label("work_item_id"),
            r.result_json,
        )
        .select_from(agent_runs.join(agent_sessions, s.session_id == r.session_id))
        .where(s.task_id.in_(task_ids), s.deleted_at.is_(None))
        .distinct(r.session_id)
        .order_by(r.session_id, r.created_at.desc(), r.run_id.desc())
    )
    for row in connection.execute(sub).mappings():
        latest_runs.setdefault(row["task_id"], []).append(row)
    for runs in latest_runs.values():
        runs.sort(key=lambda item: (item["created_at"], item["run_id"]), reverse=True)
    return {tid: frozenset(roles) for tid, roles in active_roles_raw.items()}, latest_runs


def _load_autopilot_jobs(
    connection: Connection,
    project_id: str,
    task_rows: Sequence[Mapping[str, Any]],
    delivery_by_task: Mapping[str, str],
):
    task_map = {row["task_id"]: row for row in task_rows}
    task_ids = tuple(task_map.keys())
    pending_actions_raw: dict[str, set[str]] = {}
    human_test_rework: set[str] = set()
    latest_finished: dict[str, Mapping[str, Any]] = {}
    latest_release_job: dict[str, Mapping[str, Any]] = {}
    j = autopilot_jobs.c
    if task_ids:
        for row in connection.execute(
            select(
                j.subject_id,
                j.action,
                j.trigger_kind,
                j.expected_control_revision,
                j.expected_input_validity_revision,
            ).where(
                j.project_id == project_id,
                j.subject_kind == "task",
                j.subject_id.in_(task_ids),
                j.state.in_(("queued", "running")),
            )
        ).mappings():
            task = task_map[row["subject_id"]]
            if (
                row["expected_control_revision"] != task["control_revision"]
                or row["expected_input_validity_revision"] != task["input_validity_revision"]
            ):
                continue
            if row["action"] == "task.after_human_test" and row["trigger_kind"] == "human_test_rework":
                human_test_rework.add(row["subject_id"])
            else:
                pending_actions_raw.setdefault(row["subject_id"], set()).add(row["action"])

        for row in connection.execute(
            select(
                j.subject_id,
                j.action,
                j.state,
                j.reason_code,
                j.finished_at,
                j.created_at,
                j.expected_control_revision,
                j.expected_input_validity_revision,
            )
            .where(
                j.project_id == project_id,
                j.subject_kind == "task",
                j.subject_id.in_(task_ids),
                j.finished_at.is_not(None),
            )
            .order_by(j.subject_id, j.finished_at.desc().nullslast(), j.created_at.desc())
        ).mappings():
            tid = row["subject_id"]
            task = task_map[tid]
            if (
                tid not in latest_finished
                and row["expected_control_revision"] == task["control_revision"]
                and row["expected_input_validity_revision"] == task["input_validity_revision"]
            ):
                latest_finished[tid] = row
            if (
                tid not in latest_release_job
                and row["action"] in ("task.after_completed", "task.after_release_check")
                and row["expected_control_revision"] == task["control_revision"]
            ):
                latest_release_job[tid] = row

    completed_deliveries = {
        delivery_by_task[row["task_id"]]: row["task_id"]
        for row in task_rows
        if row["state"] == "completed" and row["task_id"] in delivery_by_task
    }
    pending_delivery_tasks: set[str] = set()
    if completed_deliveries:
        d_ids = tuple(completed_deliveries.keys())
        for subject_id in connection.scalars(
            select(j.subject_id).where(
                j.project_id == project_id,
                j.subject_kind == "delivery",
                j.subject_id.in_(d_ids),
                j.state.in_(("queued", "running")),
                j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
            )
        ):
            pending_delivery_tasks.add(completed_deliveries[subject_id])
        for row in connection.execute(
            select(j.subject_id, j.state, j.reason_code)
            .where(
                j.project_id == project_id,
                j.subject_kind == "delivery",
                j.subject_id.in_(d_ids),
                j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
                j.finished_at.is_not(None),
            )
            .distinct(j.subject_id)
            .order_by(j.subject_id, j.finished_at.desc().nullslast(), j.created_at.desc())
        ).mappings():
            tid = completed_deliveries[row["subject_id"]]
            latest_release_job.setdefault(tid, row)

    pending_actions = {tid: frozenset(acts) for tid, acts in pending_actions_raw.items()}
    return pending_actions, human_test_rework, latest_finished, latest_release_job, pending_delivery_tasks


def _load_merge_facts(
    connection: Connection,
    project_id: str,
    active_ids: tuple[str, ...],
) -> tuple[dict[str, MergeQueueEntry], dict[str, datetime]]:
    if not active_ids:
        return {}, {}
    mq, ev = merge_queue.c, event_log.c
    merge_by_task: dict[str, MergeQueueEntry] = {}
    for row in connection.execute(
        select(mq.task_id, mq.record_json)
        .where(mq.project_id == project_id, mq.task_id.in_(active_ids), mq.state != "withdrawn")
        .distinct(mq.task_id)
        .order_by(mq.task_id, mq.position.desc())
    ).mappings():
        merge_by_task[row["task_id"]] = MergeQueueEntry.model_validate(row["record_json"])

    latest_merge_at: dict[str, datetime] = {}
    if merge_by_task:
        for row in connection.execute(
            select(
                mq.task_id,
                func.greatest(func.max(mq.created_at), func.max(ev.created_at)).label("latest_at"),
            )
            .select_from(
                merge_queue.outerjoin(
                    event_log,
                    and_(
                        ev.project_id == project_id,
                        ev.aggregate_kind == "integration",
                        ev.aggregate_id == mq.entry_id,
                        ev.event_type != "integration.withdrawn",
                    ),
                )
            )
            .where(
                mq.project_id == project_id,
                mq.task_id.in_(tuple(merge_by_task.keys())),
                mq.state != "withdrawn",
            )
            .group_by(mq.task_id)
        ).mappings():
            if row["latest_at"] is not None:
                latest_merge_at[row["task_id"]] = row["latest_at"]
    return merge_by_task, latest_merge_at


def _load_checks_batch(
    connection: Connection,
    project_id: str,
    active_ids: tuple[str, ...],
    awaiting_ev_ids: tuple[str, ...],
    missing_rel_ids: tuple[str, ...],
) -> tuple[dict[str, ProductCheck], dict[str, ReleaseValidationRecord], dict[str, datetime]]:
    ev = event_log.c
    task_id_expr = json_text(ev.payload, "task_id")

    latest_check_at: dict[str, datetime] = {}
    final_check_by_task: dict[str, ProductCheck] = {}
    if active_ids:
        for tid, last_at in connection.execute(
            select(task_id_expr.label("task_id"), func.max(ev.created_at).label("last_at"))
            .where(
                ev.project_id == project_id,
                ev.aggregate_kind == "product_check",
                task_id_expr.in_(active_ids),
            )
            .group_by(task_id_expr)
        ):
            if tid and last_at is not None:
                latest_check_at[tid] = last_at

    if awaiting_ev_ids:
        for row in connection.execute(
            select(task_id_expr.label("task_id"), ev.payload)
            .where(
                ev.project_id == project_id,
                ev.aggregate_kind == "product_check",
                task_id_expr.in_(awaiting_ev_ids),
            )
            .order_by(ev.created_at.desc(), ev.aggregate_version.desc())
        ).mappings():
            tid = row["task_id"]
            if tid in final_check_by_task:
                continue
            check = ProductCheck.model_validate(row["payload"])
            if isinstance(check.request, FinalCheckRequest):
                final_check_by_task[tid] = check

    rel_val_by_task: dict[str, ReleaseValidationRecord] = {}
    val_task_ids = tuple(dict.fromkeys((*active_ids, *missing_rel_ids)))
    missing_rel_set = set(missing_rel_ids)
    if val_task_ids:
        rv = release_validations.c
        for row in connection.execute(
            select(
                rv.task_id,
                rv.value_json,
                rv.state,
                rv.stage,
                rv.revoked_at,
                rv.revoked_reason,
                rv.created_at,
                rv.updated_at,
                rv.finished_at,
            )
            .where(rv.project_id == project_id, rv.task_id.in_(val_task_ids))
            .distinct(rv.task_id)
            .order_by(rv.task_id, rv.created_at.desc(), rv.operation_id.desc())
        ).mappings():
            tid = row["task_id"]
            updated_at = row["updated_at"]
            if updated_at is not None:
                prev = latest_check_at.get(tid)
                latest_check_at[tid] = updated_at if prev is None or updated_at > prev else prev
            if tid in missing_rel_set:
                rel_val_by_task[tid] = parse_release_validation_row(row)

    return final_check_by_task, rel_val_by_task, latest_check_at


def _load_superseded_release_tasks(
    connection: Connection,
    project_id: str,
    missing_rel_ids: tuple[str, ...],
    delivery_rows_by_task: Mapping[str, Mapping[str, Any]],
    rel_val_by_task: Mapping[str, ReleaseValidationRecord],
) -> set[str]:
    """按 (source_id, target_branch) 单次聚合有效 Release 最新时间，判定旧任务是否已被新版本替代。"""
    if not missing_rel_ids:
        return set()
    candidates: list[tuple[str, tuple[str, str], datetime]] = []
    branch_keys: set[tuple[str, str]] = set()
    for tid in missing_rel_ids:
        drow = delivery_rows_by_task.get(tid)
        if drow is None:
            continue
        source_id = drow["source_id"]
        target_branch = drow["target_branch"]
        if not source_id or not target_branch:
            continue
        rel_val = rel_val_by_task.get(tid)
        baseline_ts = max(
            (
                ts for ts in (
                    drow["created_at"],
                    rel_val.created_at if rel_val is not None else None,
                )
                if ts is not None
            ),
            default=None,
        )
        if baseline_ts is None:
            continue
        key = (source_id, target_branch)
        candidates.append((tid, key, baseline_ts))
        branch_keys.add(key)
    if not branch_keys:
        return set()

    r, pd = releases.c, project_deliveries.c
    latest_release_at_by_branch: dict[tuple[str, str], datetime] = {}
    for row in connection.execute(
        select(
            pd.source_id,
            pd.target_branch,
            func.max(r.created_at).label("latest_created_at"),
        )
        .select_from(
            releases.join(
                project_deliveries,
                and_(
                    pd.project_id == r.project_id,
                    or_(pd.release_id == r.release_id, r.delivery_id == pd.delivery_id),
                ),
            )
        )
        .where(
            r.project_id == project_id,
            r.revoked_at.is_(None),
            tuple_(pd.source_id, pd.target_branch).in_(tuple(branch_keys)),
        )
        .group_by(pd.source_id, pd.target_branch)
    ).mappings():
        if row["latest_created_at"] is not None:
            latest_release_at_by_branch[(row["source_id"], row["target_branch"])] = row["latest_created_at"]

    return {
        tid
        for tid, key, baseline_ts in candidates
        if (latest_at := latest_release_at_by_branch.get(key)) is not None and latest_at > baseline_ts
    }


def batch_derive_task_states(
    connection: Connection,
    project_id: str,
    task_rows: Sequence[Mapping[str, Any]],
) -> dict[str, TaskBatchState]:
    """批量预加载整页任务的只读事实，并调用统一判定树推导阶段、待处理提示与交付关联。"""
    if not task_rows:
        return {}
    task_ids = tuple(row["task_id"] for row in task_rows)

    work_items_by_task = _load_work_items(connection, task_ids)
    updated_at_map = _load_updated_at(connection, project_id, task_ids)
    delivery_rows_by_task: dict[str, Mapping[str, Any]] = {}
    for row in connection.execute(
        select(
            project_deliveries.c.task_id,
            project_deliveries.c.delivery_id,
            project_deliveries.c.source_id,
            project_deliveries.c.target_branch,
            project_deliveries.c.created_at,
        ).where(
            project_deliveries.c.project_id == project_id,
            project_deliveries.c.task_id.in_(task_ids),
        )
    ).mappings():
        if row["task_id"]:
            delivery_rows_by_task[row["task_id"]] = row
    delivery_by_task = {tid: row["delivery_id"] for tid, row in delivery_rows_by_task.items()}

    active_rows = [
        r for r in task_rows
        if r["state"] == "active" and r["cancel_requested_at"] is None and r["input_status"] == "valid"
    ]
    active_ids = tuple(r["task_id"] for r in active_rows)
    completed_ids = tuple(r["task_id"] for r in task_rows if r["state"] == "completed")
    dynamic_rows = [r for r in task_rows if r["state"] in {"active", "completed"}]

    active_handoffs = set(
        connection.scalars(
            select(workspace_handoffs.c.task_id).where(
                workspace_handoffs.c.task_id.in_(active_ids),
                workspace_handoffs.c.state != "agent_owned",
            )
        )
    ) if active_ids else set()

    wait_reasons: dict[str, str] = {}
    if active_ids:
        w = task_wait_conditions.c
        for tid, reason in connection.execute(
            select(w.task_id, w.resume_blocked_reason)
            .where(w.task_id.in_(active_ids), w.state == "waiting", w.resume_blocked_reason.is_not(None))
            .distinct(w.task_id)
            .order_by(w.task_id, w.wait_condition_id)
        ):
            wait_reasons[tid] = reason

    active_ht: dict[str, Mapping[str, Any]] = {}
    if active_ids:
        ht = human_test_sessions.c
        for row in connection.execute(
            select(ht.task_id, ht.session_id, ht.state)
            .where(
                ht.project_id == project_id,
                ht.task_id.in_(active_ids),
                ht.state.in_(("preparing", "awaiting_human", "testing")),
            )
            .order_by(ht.created_at.desc())
        ).mappings():
            active_ht.setdefault(row["task_id"], row)

    active_roles_by_task, latest_runs_by_task = _load_agent_activity(connection, active_ids)
    waiting_input_main_tasks = _load_waiting_input_main_sessions(connection, active_ids)
    pending_actions, ht_rework_tasks, latest_finished, latest_release_job, pending_delivery_tasks = (
        _load_autopilot_jobs(connection, project_id, dynamic_rows, delivery_by_task)
    )

    merge_by_task, latest_merge_at_by_task = _load_merge_facts(connection, project_id, active_ids)
    awaiting_ev_ids = tuple(tid for tid, entry in merge_by_task.items() if entry.state == "awaiting_evidence")

    has_release_tasks: set[str] = set()
    if completed_ids:
        has_release_tasks = set(
            connection.scalars(
                select(releases.c.task_id).where(
                    releases.c.project_id == project_id,
                    releases.c.task_id.in_(completed_ids),
                    releases.c.revoked_at.is_(None),
                )
            )
        )
    missing_rel_ids = tuple(tid for tid in completed_ids if tid not in has_release_tasks)

    final_check_by_task, rel_val_by_task, latest_check_at_by_task = _load_checks_batch(
        connection, project_id, active_ids, awaiting_ev_ids, missing_rel_ids,
    )
    superseded_tasks = _load_superseded_release_tasks(
        connection, project_id, missing_rel_ids, delivery_rows_by_task, rel_val_by_task,
    )
    failed_rv_op_ids = tuple(
        rv.operation_id for rv in rel_val_by_task.values() if rv.state == "failed"
    )
    rv_diag_by_op = (
        load_release_validation_diagnostics(connection, project_id, failed_rv_op_ids)
        if failed_rv_op_ids
        else {}
    )

    unknown_dev_tasks = set(
        connection.scalars(
            select(dev_operations.c.task_id).where(
                dev_operations.c.task_id.in_(awaiting_ev_ids),
                dev_operations.c.operation_state == "unknown",
            )
        )
    ) if awaiting_ev_ids else set()

    ev = event_log.c
    applying_entries = {
        entry.entry_id: (tid, entry)
        for tid, entry in merge_by_task.items()
        if entry.state in {"applying", "preparing"}
    }
    unknown_merge_tasks: set[str] = set()
    if applying_entries:
        for row in connection.execute(
            select(ev.aggregate_id, ev.event_type, ev.payload)
            .where(
                ev.project_id == project_id,
                ev.aggregate_kind == "integration",
                ev.aggregate_id.in_(tuple(applying_entries.keys())),
            )
            .distinct(ev.aggregate_id)
            .order_by(
                ev.aggregate_id,
                ev.created_at.desc(),
                ev.aggregate_version.desc(),
                case((ev.event_type.in_(MERGE_UNKNOWN_EVENTS), 1), else_=0).desc(),
            )
        ).mappings():
            tid, entry = applying_entries[row["aggregate_id"]]
            expected_ev = "integration.apply_unknown" if entry.state == "applying" else "integration.prepare_unknown"
            if (
                row["event_type"] == expected_ev
                and isinstance(row["payload"], Mapping)
                and row["payload"].get("attempt_id") == entry.attempt_id
            ):
                unknown_merge_tasks.add(tid)

    comp_ids = tuple(
        tid for tid in active_ids if tid not in merge_by_task or merge_by_task[tid].state == "merged"
    )
    comp_by_task: dict[str, CompositionView] = {}
    if comp_ids:
        for row in connection.execute(
            select(ev.aggregate_id, ev.payload)
            .where(
                ev.project_id == project_id,
                ev.aggregate_id.in_(comp_ids),
                ev.schema_version == COMPOSITION_SCHEMA,
            )
            .distinct(ev.aggregate_id)
            .order_by(ev.aggregate_id, ev.aggregate_version.desc())
        ).mappings():
            comp_by_task[row["aggregate_id"]] = CompositionView.model_validate(row["payload"])

    init_perm_reason: dict[tuple[str, int], str] = {}
    if active_ids:
        for row in connection.execute(
            select(ev.aggregate_id, ev.aggregate_version, json_text(ev.payload, "reason").label("reason")).where(
                ev.project_id == project_id,
                ev.aggregate_kind == "task",
                ev.aggregate_id.in_(active_ids),
                ev.event_type == "task.initial_permission_denied",
            )
        ).mappings():
            if row["reason"]:
                init_perm_reason[(row["aggregate_id"], int(row["aggregate_version"]))] = row["reason"]

    merged_tasks = [
        r for r in active_rows
        if r["task_id"] in merge_by_task and merge_by_task[r["task_id"]].state == "merged"
    ]
    merged_blockers = project_merged_stage_blockers(connection, project_id, merged_tasks)

    results: dict[str, TaskBatchState] = {}
    for task in task_rows:
        tid = task["task_id"]
        items = work_items_by_task.get(tid, [])
        req_items = [item for item in items if item.required]
        req_done = sum(1 for item in req_items if item.state in {"submitted", "accepted"})
        updated_at = max(ts for ts in (task["created_at"], updated_at_map.get(tid)) if ts is not None)
        cancellation = _cancellation_intent(task)
        merge_entry = merge_by_task.get(tid)

        rel_val = rel_val_by_task.get(tid)
        rel_val_diag = (
            rv_diag_by_op.get(rel_val.operation_id)
            if rel_val is not None and rel_val.state == "failed"
            else None
        )

        stage, attention = evaluate_task_stage(
            TaskStageInputs(
                task=task,
                work_items=items,
                blockers=merged_blockers.get(tid, ()),
                composition=comp_by_task.get(tid),
                has_active_handoff=tid in active_handoffs,
                wait_blocked_reason=wait_reasons.get(tid),
                active_roles=active_roles_by_task.get(tid, frozenset()),
                latest_runs=latest_runs_by_task.get(tid, ()),
                pending_autopilot_actions=pending_actions.get(tid, frozenset()),
                has_human_test_rework_job=tid in ht_rework_tasks,
                latest_finished_job=latest_finished.get(tid),
                latest_merge_entry=merge_entry,
                latest_merge_at=latest_merge_at_by_task.get(tid),
                latest_final_check=final_check_by_task.get(tid),
                latest_release_validation=rel_val,
                latest_release_validation_summary=rel_val_diag.get("summary") if rel_val_diag is not None else None,
                latest_check_at=latest_check_at_by_task.get(tid),
                has_active_human_test=tid in active_ht,
                has_unknown_dev_op=tid in unknown_dev_tasks,
                has_unknown_merge_op=tid in unknown_merge_tasks,
                initial_permission_denied_reason=init_perm_reason.get((tid, int(task["version"]))),
                has_release=tid in has_release_tasks,
                has_pending_delivery_release_job=tid in pending_delivery_tasks,
                latest_release_job=latest_release_job.get(tid),
                has_waiting_input_main_session=tid in waiting_input_main_tasks,
                superseded_by_newer_release=tid in superseded_tasks,
            )
        )

        results[tid] = TaskBatchState(
            stage=stage,
            attention=attention,
            work_item_count=len(items),
            required_total=len(req_items),
            required_done=req_done,
            delivery_id=delivery_by_task.get(tid),
            updated_at=updated_at,
            cancellation=cancellation,
            active_human_test=active_ht.get(tid),
        )
    return results
