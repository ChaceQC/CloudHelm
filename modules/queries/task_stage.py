"""单任务进度数据读取与推导入口，统一复用纯内存进度判定逻辑。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.engine import Connection

from database.json_access import json_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.workspaces.handoff_gates import has_active_handoff
from modules.tasks.tables import task_wait_conditions
from modules.queries.project_operation_support import load_release_validation_diagnostics
from modules.queries.task_progress_eval import (
    BUDGET_REASON_CODES,
    CONTINUE_RUN_CODES,
    HUMAN_DECISION_REASON_CODES,
    MANUAL_RUN_REASON_CODES,
    MERGE_UNKNOWN_EVENTS,
    MODEL_CONFIG_REASON_CODES,
    PERMISSION_STOP_REASON_CODES,
    TaskStageInputs,
    UNKNOWN_REASON_SUFFIXES,
    classify_agent_run_outcome,
    evaluate_task_progress as evaluate_task_stage,
    extract_run_reason,
    initial_permission_attention_from_reason,
    parse_release_validation_row,
)
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.sandboxes.development_tables import workspace_development_environment_operations as dev_operations
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.results import TaskAttention, TaskBlocker, TaskStage, WorkItemView


def _latest_merge_entry(connection: Connection, task_id: str) -> MergeQueueEntry | None:
    payload = connection.scalar(
        select(merge_queue.c.record_json)
        .where(merge_queue.c.task_id == task_id, merge_queue.c.state != "withdrawn")
        .order_by(merge_queue.c.position.desc()).limit(1)
    )
    return MergeQueueEntry.model_validate(payload) if payload is not None else None


def _latest_merge_at(connection: Connection, project_id: str, task_id: str) -> datetime | None:
    mq, ev = merge_queue.c, event_log.c
    return connection.scalar(
        select(func.greatest(func.max(mq.created_at), func.max(ev.created_at)))
        .select_from(
            merge_queue.outerjoin(
                event_log,
                and_(
                    ev.project_id == project_id, ev.aggregate_kind == "integration",
                    ev.aggregate_id == mq.entry_id, ev.event_type != "integration.withdrawn",
                ),
            )
        )
        .where(mq.task_id == task_id, mq.state != "withdrawn")
    )


def _latest_checks(
    connection: Connection, project_id: str, task_id: str,
) -> tuple[ProductCheck | None, ReleaseValidationRecord | None, datetime | None]:
    ev = event_log.c
    rows = connection.execute(
        select(ev.payload, ev.created_at)
        .where(
            ev.project_id == project_id, ev.aggregate_kind == "product_check",
            json_text(ev.payload, "task_id") == task_id,
        )
        .order_by(ev.created_at.desc(), ev.aggregate_version.desc()).limit(16)
    ).all()
    latest_final: ProductCheck | None = None
    for payload, _ in rows:
        check = ProductCheck.model_validate(payload)
        if isinstance(check.request, FinalCheckRequest):
            latest_final = check
            break

    rv = release_validations.c
    val_row = connection.execute(
        select(
            rv.value_json, rv.state, rv.stage, rv.revoked_at, rv.revoked_reason,
            rv.created_at, rv.updated_at, rv.finished_at,
        )
        .where(rv.project_id == project_id, rv.task_id == task_id)
        .order_by(rv.created_at.desc(), rv.operation_id.desc()).limit(1)
    ).mappings().one_or_none()
    latest_validation = parse_release_validation_row(val_row) if val_row is not None else None
    timestamps = [ts for ts in (rows[0].created_at if rows else None, val_row["updated_at"] if val_row else None) if ts is not None]
    return latest_final, latest_validation, max(timestamps) if timestamps else None


def _has_unknown_merge_operation(connection: Connection, entry: MergeQueueEntry) -> bool:
    if entry.state not in {"applying", "preparing"}:
        return False
    expected_event = "integration.apply_unknown" if entry.state == "applying" else "integration.prepare_unknown"
    ev = event_log.c
    latest = connection.execute(
        select(ev.event_type, ev.payload)
        .where(ev.project_id == entry.project_id, ev.aggregate_kind == "integration", ev.aggregate_id == entry.entry_id)
        .order_by(ev.created_at.desc(), ev.aggregate_version.desc(), case((ev.event_type.in_(MERGE_UNKNOWN_EVENTS), 1), else_=0).desc())
        .limit(1)
    ).mappings().one_or_none()
    return (
        latest is not None and latest["event_type"] == expected_event
        and isinstance(latest["payload"], Mapping) and latest["payload"].get("attempt_id") == entry.attempt_id
    )


def _has_unknown_dev_operation(connection: Connection, task_id: str) -> bool:
    return connection.scalar(
        select(dev_operations.c.operation_id)
        .where(dev_operations.c.task_id == task_id, dev_operations.c.operation_state == "unknown").limit(1)
    ) is not None


def _pending_background_jobs(connection: Connection, task: Mapping[str, Any]) -> tuple[frozenset[str], bool]:
    actions: set[str] = set()
    human_test_rework = False
    j = autopilot_jobs.c
    for action, trigger_kind in connection.execute(
        select(j.action, j.trigger_kind).where(
            j.subject_kind == "task", j.subject_id == task["task_id"], j.state.in_(("queued", "running")),
            j.expected_control_revision == task["control_revision"],
            j.expected_input_validity_revision == task["input_validity_revision"],
        )
    ):
        if action == "task.after_human_test" and trigger_kind == "human_test_rework":
            human_test_rework = True
        else:
            actions.add(action)
    return frozenset(actions), human_test_rework


def _has_active_human_test(connection: Connection, task_id: str) -> bool:
    return connection.scalar(
        select(human_test_sessions.c.session_id)
        .where(human_test_sessions.c.task_id == task_id, human_test_sessions.c.state.in_(("preparing", "awaiting_human", "testing")))
        .limit(1)
    ) is not None


def _has_waiting_input_main_session(connection: Connection, task_id: str) -> bool:
    s = agent_sessions.c
    latest_states = connection.scalars(
        select(s.state)
        .where(
            s.task_id == task_id,
            s.deleted_at.is_(None),
            s.parent_session_id.is_(None),
            s.session_kind == "primary",
        )
        .distinct(s.work_item_id)
        .order_by(s.work_item_id, s.last_activity_at.desc(), s.created_at.desc(), s.session_id.desc())
    )
    return any(state == "waiting_input" for state in latest_states)


def _agent_activity(connection: Connection, task_id: str) -> tuple[frozenset[str], list[Mapping[str, Any]]]:
    r, s = agent_runs.c, agent_sessions.c
    active_rows = connection.execute(
        select(json_text(r.start_json, "policy", "role").label("role"))
        .join(agent_sessions, s.session_id == r.session_id)
        .where(s.task_id == task_id, s.deleted_at.is_(None), r.state.in_(("queued", "running")))
    ).mappings().all()
    active_roles = frozenset(row["role"] for row in active_rows if row["role"])

    latest_rows = list(
        connection.execute(
            select(
                r.run_id, r.session_id, r.state, r.created_at,
                json_text(r.start_json, "policy", "role").label("role"),
                json_text(r.start_json, "context", "work_item_id").label("work_item_id"),
                r.result_json,
            )
            .join(agent_sessions, s.session_id == r.session_id)
            .where(s.task_id == task_id, s.deleted_at.is_(None))
            .distinct(r.session_id)
            .order_by(r.session_id, r.created_at.desc(), r.run_id.desc())
        ).mappings().all()
    )
    latest_rows.sort(key=lambda item: (item["created_at"], item["run_id"]), reverse=True)
    return active_roles, latest_rows


def _latest_finished_job(connection: Connection, task: Mapping[str, Any]) -> Mapping[str, Any] | None:
    j = autopilot_jobs.c
    return connection.execute(
        select(j.state, j.reason_code, j.finished_at)
        .where(
            j.subject_kind == "task", j.subject_id == task["task_id"], j.finished_at.is_not(None),
            j.expected_control_revision == task["control_revision"],
            j.expected_input_validity_revision == task["input_validity_revision"],
        )
        .order_by(j.finished_at.desc().nullslast(), j.created_at.desc()).limit(1)
    ).mappings().one_or_none()


def _initial_permission_reason(connection: Connection, task: Mapping[str, Any]) -> str | None:
    if task["state"] != "active":
        return None
    ev = event_log.c
    return connection.scalar(
        select(json_text(ev.payload, "reason")).where(
            ev.project_id == task["project_id"], ev.aggregate_kind == "task",
            ev.aggregate_id == task["task_id"], ev.aggregate_version == task["version"],
            ev.event_type == "task.initial_permission_denied",
        )
    )


def initial_permission_attention(connection: Connection, task: Mapping[str, Any]) -> TaskAttention | None:
    return initial_permission_attention_from_reason(_initial_permission_reason(connection, task))


def _latest_release_job(
    connection: Connection, task: Mapping[str, Any], delivery_id: str | None,
) -> Mapping[str, Any] | None:
    j = autopilot_jobs.c
    job = connection.execute(
        select(j.state, j.reason_code)
        .where(
            j.subject_kind == "task", j.subject_id == task["task_id"],
            j.action.in_(("task.after_completed", "task.after_release_check")),
            j.finished_at.is_not(None), j.expected_control_revision == task["control_revision"],
        )
        .order_by(j.finished_at.desc().nullslast(), j.created_at.desc()).limit(1)
    ).mappings().one_or_none()
    if job is not None or delivery_id is None:
        return job
    return connection.execute(
        select(j.state, j.reason_code)
        .where(
            j.subject_kind == "delivery", j.subject_id == delivery_id,
            j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
            j.finished_at.is_not(None),
        )
        .order_by(j.finished_at.desc().nullslast(), j.created_at.desc()).limit(1)
    ).mappings().one_or_none()


def _has_newer_valid_release(
    connection: Connection,
    project_id: str,
    *,
    task_id: str,
    delivery_id: str,
    source_id: str | None,
    target_branch: str | None,
    baseline_ts: datetime | None,
) -> bool:
    if not source_id or not target_branch or baseline_ts is None:
        return False
    r, pd = releases.c, project_deliveries.c
    return connection.scalar(
        select(r.release_id)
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
            pd.source_id == source_id,
            pd.target_branch == target_branch,
            r.created_at > baseline_ts,
            or_(r.task_id.is_distinct_from(task_id), r.delivery_id.is_distinct_from(delivery_id)),
        )
        .limit(1)
    ) is not None


def _load_completed_inputs(
    connection: Connection, task: Mapping[str, Any], work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker], composition: CompositionView | None,
) -> TaskStageInputs:
    has_release = connection.scalar(
        select(releases.c.release_id).where(
            releases.c.project_id == task["project_id"],
            releases.c.task_id == task["task_id"],
            releases.c.revoked_at.is_(None),
        ).limit(1)
    ) is not None
    if has_release:
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition, has_release=True)
    _, release_check, _ = _latest_checks(connection, task["project_id"], task["task_id"])
    release_validation_summary: str | None = None
    if release_check is not None and release_check.state == "failed":
        diag = load_release_validation_diagnostics(
            connection, task["project_id"], (release_check.operation_id,),
        ).get(release_check.operation_id)
        if diag is not None:
            release_validation_summary = diag.get("summary")
    pending, _ = _pending_background_jobs(connection, task)
    delivery_row = connection.execute(
        select(
            project_deliveries.c.delivery_id,
            project_deliveries.c.source_id,
            project_deliveries.c.target_branch,
            project_deliveries.c.created_at,
        ).where(
            project_deliveries.c.project_id == task["project_id"],
            project_deliveries.c.task_id == task["task_id"],
        )
    ).mappings().one_or_none()
    delivery_id = delivery_row["delivery_id"] if delivery_row is not None else None
    j = autopilot_jobs.c
    has_pending_delivery = delivery_id is not None and connection.scalar(
        select(j.workflow_id).where(
            j.subject_kind == "delivery", j.subject_id == delivery_id, j.state.in_(("queued", "running")),
            j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
        ).limit(1)
    ) is not None
    superseded = False
    if delivery_row is not None and delivery_row["source_id"] and delivery_row["target_branch"]:
        baseline_ts = max(
            (
                ts for ts in (
                    delivery_row["created_at"],
                    release_check.created_at if release_check is not None else None,
                )
                if ts is not None
            ),
            default=None,
        )
        superseded = _has_newer_valid_release(
            connection,
            task["project_id"],
            task_id=task["task_id"],
            delivery_id=delivery_id,
            source_id=delivery_row["source_id"],
            target_branch=delivery_row["target_branch"],
            baseline_ts=baseline_ts,
        )
    return TaskStageInputs(
        task=task, work_items=work_items, blockers=blockers, composition=composition,
        has_release=False, latest_release_validation=release_check,
        latest_release_validation_summary=release_validation_summary,
        pending_autopilot_actions=pending,
        has_pending_delivery_release_job=has_pending_delivery,
        latest_release_job=_latest_release_job(connection, task, delivery_id),
        superseded_by_newer_release=superseded,
    )


def _load_active_inputs(
    connection: Connection, task: Mapping[str, Any], work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker], composition: CompositionView | None,
) -> TaskStageInputs:
    final_check, release_check, latest_check_at = _latest_checks(connection, task["project_id"], task["task_id"])
    active_roles, latest_runs = _agent_activity(connection, task["task_id"])
    has_waiting_main = _has_waiting_input_main_session(connection, task["task_id"])
    pending, human_test_rework = _pending_background_jobs(connection, task)
    latest_finished = _latest_finished_job(connection, task) if not pending and not human_test_rework else None
    merge_entry = _latest_merge_entry(connection, task["task_id"])
    latest_merge_at = _latest_merge_at(connection, task["project_id"], task["task_id"]) if latest_finished is not None else None
    has_active_ht = merge_entry is not None and merge_entry.state == "merged" and _has_active_human_test(connection, task["task_id"])
    has_unknown_dev = merge_entry is not None and merge_entry.state == "awaiting_evidence" and _has_unknown_dev_operation(connection, task["task_id"])
    has_unknown_merge = merge_entry is not None and _has_unknown_merge_operation(connection, merge_entry)
    required_items = [item for item in work_items if item.required]
    init_perm_reason = (
        _initial_permission_reason(connection, task)
        if merge_entry is None and (not required_items or all(item.state == "pending" for item in required_items))
        else None
    )
    return TaskStageInputs(
        task=task, work_items=work_items, blockers=blockers, composition=composition,
        active_roles=active_roles, latest_runs=latest_runs, pending_autopilot_actions=pending,
        has_human_test_rework_job=human_test_rework, latest_finished_job=latest_finished,
        latest_merge_entry=merge_entry, latest_merge_at=latest_merge_at,
        latest_final_check=final_check, latest_release_validation=release_check,
        latest_check_at=latest_check_at, has_active_human_test=has_active_ht,
        has_unknown_dev_op=has_unknown_dev, has_unknown_merge_op=has_unknown_merge,
        initial_permission_denied_reason=init_perm_reason,
        has_waiting_input_main_session=has_waiting_main,
    )


def load_task_stage_inputs(
    connection: Connection, task: Mapping[str, Any], work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker], composition: CompositionView | None,
) -> TaskStageInputs:
    """为单任务推导加载所需数据库只读数据，在终态或前置拦截态下跳过无关查询。"""
    state = task["state"]
    if state in {"cancelled", "failed"} or task["cancel_requested_at"] is not None:
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition)
    if state == "completed":
        return _load_completed_inputs(connection, task, work_items, blockers, composition)
    if state in {"paused", "waiting_input", "draft"} or task["input_status"] != "valid":
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition)
    if has_active_handoff(connection, task["task_id"]):
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition, has_active_handoff=True)
    wait = task_wait_conditions.c
    wait_reason = connection.scalar(
        select(wait.resume_blocked_reason)
        .where(wait.task_id == task["task_id"], wait.state == "waiting", wait.resume_blocked_reason.is_not(None))
        .order_by(wait.wait_condition_id).limit(1)
    )
    if wait_reason:
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition, wait_blocked_reason=wait_reason)
    return _load_active_inputs(connection, task, work_items, blockers, composition)


def derive_task_stage(
    connection: Connection, task: Mapping[str, Any], work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker], composition: CompositionView | None,
) -> tuple[TaskStage, TaskAttention | None]:
    return evaluate_task_stage(load_task_stage_inputs(connection, task, work_items, blockers, composition))


__all__ = [
    "BUDGET_REASON_CODES", "CONTINUE_RUN_CODES", "HUMAN_DECISION_REASON_CODES",
    "MANUAL_RUN_REASON_CODES", "MERGE_UNKNOWN_EVENTS", "MODEL_CONFIG_REASON_CODES",
    "PERMISSION_STOP_REASON_CODES", "TaskStageInputs", "UNKNOWN_REASON_SUFFIXES",
    "classify_agent_run_outcome", "derive_task_stage", "evaluate_task_stage",
    "extract_run_reason", "initial_permission_attention", "load_task_stage_inputs",
    "parse_release_validation_row",
]
