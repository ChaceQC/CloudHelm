"""按页批量计算任务的轻量阶段、待处理提示、工作项计数与活跃人工测试状态。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.engine import Connection

from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.tables import task_inputs, task_reference_records, task_wait_conditions, work_items
from modules.collaboration.task_stage import (
    _BUDGET_CODES,
    _MERGE_UNKNOWN_EVENTS,
    _MODEL_CONFIG_CODES,
    _PERMISSION_STOP_CODES,
    _UNKNOWN_SUFFIXES,
    _attention_from_run,
    _merge_stage,
    _work_item_attention,
)
from modules.integration.composition import SCHEMA as COMPOSITION_SCHEMA
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from modules.sandboxes.preview_access_tables import preview_environments
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.workspaces.handoff_tables import workspace_handoffs
from packages.contracts.identity.auth import Principal
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.control import CancellationIntent
from packages.contracts.tasks.results import TaskAttention, TaskBlocker, TaskStage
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
                assignment=req.assignment,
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


def _load_agent_activity(
    connection: Connection, task_ids: tuple[str, ...],
) -> tuple[dict[str, set[str]], dict[str, list[Mapping[str, Any]]]]:
    if not task_ids:
        return {}, {}
    active_roles: dict[str, set[str]] = {}
    for row in connection.execute(
        select(
            agent_sessions.c.task_id,
            agent_runs.c.start_json["policy"]["role"].astext.label("role"),
        )
        .select_from(agent_runs.join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id))
        .where(
            agent_sessions.c.task_id.in_(task_ids),
            agent_sessions.c.deleted_at.is_(None),
            agent_runs.c.state.in_(("queued", "running")),
        )
    ).mappings():
        if row["role"]:
            active_roles.setdefault(row["task_id"], set()).add(row["role"])

    latest_runs: dict[str, list[Mapping[str, Any]]] = {}
    r, s = agent_runs.c, agent_sessions.c
    sub = (
        select(
            s.task_id,
            r.session_id,
            r.state,
            r.created_at,
            r.start_json["policy"]["role"].astext.label("role"),
            r.start_json["context"]["work_item_id"].astext.label("work_item_id"),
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
        runs.sort(key=lambda item: item["created_at"], reverse=True)
    return active_roles, latest_runs


def _load_autopilot_jobs(
    connection: Connection, project_id: str, task_rows: Sequence[Mapping[str, Any]], delivery_by_task: Mapping[str, str],
):
    task_map = {row["task_id"]: row for row in task_rows}
    task_ids = tuple(task_map.keys())
    pending_actions: dict[str, set[str]] = {}
    human_test_rework: set[str] = set()
    latest_finished: dict[str, Mapping[str, Any]] = {}
    latest_release_job: dict[str, Mapping[str, Any]] = {}
    j = autopilot_jobs.c
    if task_ids:
        for row in connection.execute(
            select(
                j.subject_id,
                j.action,
                j.dedupe_key,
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
            if row["action"] == "task.after_human_test" and row["dedupe_key"].startswith("auto-human-test-rework-"):
                human_test_rework.add(row["subject_id"])
            else:
                pending_actions.setdefault(row["subject_id"], set()).add(row["action"])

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

    return pending_actions, human_test_rework, latest_finished, latest_release_job, pending_delivery_tasks


def _autopilot_attention_from_job(
    job: Mapping[str, Any] | None,
    latest_progress_at: datetime | None,
) -> TaskAttention | None:
    if job is None or job["state"] in {"ready", "completed"}:
        return None
    reason = job["reason_code"] or ""
    if job["state"] == "waiting_external" and not reason.endswith(_UNKNOWN_SUFFIXES):
        return None
    if latest_progress_at is not None and job["finished_at"] is not None and latest_progress_at > job["finished_at"]:
        return None
    if reason == "auto_continue_limit_reached":
        return TaskAttention(
            kind="blocked", code=reason,
            summary="开发会话已达到自动续跑轮次上限，后台已停止继续推进。",
            next_action="查看当前改动与执行记录，按需手动继续会话、调高续跑上限或接管修改。",
        )
    if reason == "auto_rework_limit_reached":
        return TaskAttention(
            kind="rework_limit", code=reason,
            summary="自动返工已达到次数上限，后台已停止继续尝试。",
            next_action="查看最近的冲突或验收失败明细，补充指导、调高返工上限或接管修改。",
        )
    if reason.endswith(_UNKNOWN_SUFFIXES):
        return TaskAttention(
            kind="operation_unknown", code=reason,
            summary="有外部执行操作的结果尚未确认，后台已暂停自动推进。",
            next_action="请到操作核对中查询原操作结果，确认后再继续。",
        )
    if reason in _BUDGET_CODES:
        return TaskAttention(
            kind="budget_exhausted", code=reason,
            summary="任务预算不足或当前模型计费配置不匹配，后台已停止继续调用模型。",
            next_action="核对费用与模型定价后，调整预算或模型配置再继续。",
        )
    if reason in _MODEL_CONFIG_CODES:
        return TaskAttention(
            kind="blocked", code=reason,
            summary="项目未配置可用的默认模型，或模型密钥不可用，无法自动启动会话。",
            next_action="在模型配置中启用默认模型并核对密钥后，再继续任务。",
        )
    if reason == "verification_product_source_required":
        return TaskAttention(
            kind="blocked", code=reason,
            summary="当前发起人与项目验收资产登记人不一致，未能自动启动正式验收。",
            next_action="由具备项目管理与验收权限的成员发起正式验收。",
        )
    if reason in {"auto_rework_target_unavailable", "merge_withdraw_failed"}:
        return TaskAttention(
            kind="blocked", code=reason,
            summary="自动返工前置条件未满足，后台已暂停继续推进。",
            next_action="核对开发会话和合并队列状态后，手动决定后续处理。",
        )
    if reason.startswith("work_plan_"):
        return TaskAttention(
            kind="blocked", code=reason,
            summary="协调 Agent 给出的分工方案未通过校验，未能自动保存。",
            next_action="查看协调建议并手动调整分工，或补充说明后重新协调。",
        )
    if reason in _PERMISSION_STOP_CODES:
        return TaskAttention(
            kind="blocked", code=reason,
            summary="原发起人的权限已变更或不足，后台已停止自动推进。",
            next_action="确认项目成员权限后，由有权限的成员继续操作。",
        )
    if job["state"] == "failed":
        return TaskAttention(
            kind="blocked", code=reason or "autopilot_execution_failed",
            summary="后台自动推进步骤执行失败，已暂停继续调度。",
            next_action="查看执行明细定位原因后决定重试或接管处理。",
        )
    if job["state"] == "waiting_user":
        return TaskAttention(
            kind="blocked", code=reason or "task_action_required",
            summary="任务正在等待你处理。",
            next_action="查看当前工作项和最近的执行记录，处理待办后继续。",
        )
    return None


def _merged_blockers_batch(
    connection: Connection,
    project_id: str,
    merged_tasks: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[TaskBlocker, ...]]:
    """批量检查已合入但尚未完成的任务上的返工、人工测试门与预览环境阻塞。"""
    if not merged_tasks:
        return {}
    task_ids = tuple(row["task_id"] for row in merged_tasks)
    blockers: dict[str, list[TaskBlocker]] = {tid: [] for tid in task_ids}

    # 1. 未解决阻塞返工项
    ev = event_log.c
    rework_rows = connection.execute(
        select(
            ev.payload["task_id"].astext.label("task_id"),
            ev.payload["issue_id"].astext.label("issue_id"),
            ev.payload["severity"].astext.label("severity"),
        ).where(
            ev.project_id == project_id,
            ev.event_type == "rework.issue_received",
            ev.payload["task_id"].astext.in_(task_ids),
            ev.payload["severity"].astext == "blocking",
        )
    ).mappings().all()
    if rework_rows:
        issue_ids = tuple(dict.fromkeys(r["issue_id"] for r in rework_rows if r["issue_id"]))
        resolved_ids = set(
            connection.scalars(
                select(ev.aggregate_id).where(
                    ev.project_id == project_id,
                    ev.event_type == "rework.issue_resolved",
                    ev.aggregate_id.in_(issue_ids),
                )
            )
        ) if issue_ids else set()
        for row in rework_rows:
            if row["issue_id"] and row["issue_id"] not in resolved_ids:
                blockers[row["task_id"]].append(
                    TaskBlocker(code="rework_unresolved", object_kind="rework_issue", object_id=row["issue_id"])
                )

    # 2. 人工测试要求但尚未登记结论
    ti = task_inputs.c
    tr = task_reference_records.c
    input_rows = connection.execute(
        select(ti.task_id, ti.input_validity_revision, ti.human_conclusion_key).where(ti.task_id.in_(task_ids))
    ).mappings().all()
    input_by_task = {(r["task_id"], int(r["input_validity_revision"])): r["human_conclusion_key"] for r in input_rows}

    policy_ref_ids: dict[str, str] = {}
    for task in merged_tasks:
        pol_ref = (task.get("declaration_json") or {}).get("human_test_policy_ref")
        if isinstance(pol_ref, dict) and pol_ref.get("object_id"):
            policy_ref_ids[task["task_id"]] = pol_ref["object_id"]
    if policy_ref_ids:
        gate_ids = set(
            connection.scalars(
                select(tr.metadata_json["policy_id"].astext).where(
                    tr.project_id == project_id,
                    tr.kind == "policy",
                    tr.metadata_json["is_completion_gate"].as_boolean(),
                )
            )
        )
        # 按 object_id 核对策略是否要求人工测试
        gate_objects = set(
            connection.scalars(
                select(tr.reference_json["object_id"].astext).where(
                    tr.project_id == project_id,
                    tr.kind == "policy",
                    tr.reference_json["object_id"].astext.in_(tuple(set(policy_ref_ids.values()))),
                    tr.metadata_json["is_completion_gate"].as_boolean(),
                )
            )
        )
        for task in merged_tasks:
            tid = task["task_id"]
            if policy_ref_ids.get(tid) in (gate_objects | gate_ids):
                key = input_by_task.get((tid, int(task["input_validity_revision"])))
                if key is None:
                    blockers[tid].append(TaskBlocker(code="human_test_gate_unresolved", object_kind="task", object_id=tid))

    # 3. 活跃预览环境占用
    pe = preview_environments.c
    for row in connection.execute(
        select(pe.task_id, pe.environment_id).where(
            pe.project_id == project_id,
            pe.task_id.in_(task_ids),
            pe.state.notin_(("stopped", "destroyed", "failed")),
        )
    ).mappings():
        if row["task_id"]:
            blockers[row["task_id"]].append(
                TaskBlocker(
                    code="preview_environment_active",
                    object_kind="preview_environment",
                    object_id=row["environment_id"],
                    environment_id=row["environment_id"],
                )
            )
    return {tid: tuple(items) for tid, items in blockers.items()}


def _completed_stage_batch(
    task_id: str,
    has_release: bool,
    release_validation: ReleaseValidationRecord | None,
    pending_task_actions: set[str],
    has_pending_delivery_job: bool,
    latest_release_job: Mapping[str, Any] | None,
) -> tuple[TaskStage, TaskAttention | None]:
    if has_release:
        return "done", None
    if release_validation is not None:
        if release_validation.state == "queued" or (
            release_validation.state == "running" and release_validation.stage != "cleanup"
        ):
            return "preparing_release", None
        if release_validation.state == "running" and release_validation.stage == "cleanup":
            return "needs_attention", TaskAttention(
                kind="operation_unknown",
                code=release_validation.reason_code or "release_validation_cleanup_unconfirmed",
                summary="发布前运行验证清理结果尚未确认，已停止自动打包 Release。",
                next_action="请核对原验证操作结果，确认无残留后再决定是否重跑发布验证。",
            )
        if release_validation.state == "failed":
            return "needs_attention", TaskAttention(
                kind="blocked",
                code=release_validation.reason_code or "release_validation_failed",
                summary="发布前运行验证未通过，未能自动生成 Release。",
                next_action="查看发布验证失败原因并修复后重新发起验证。",
            )
        if release_validation.state == "revoked":
            return "needs_attention", TaskAttention(
                kind="blocked",
                code=release_validation.revoked_reason or "release_validation_revoked",
                summary="发布前运行验证已被撤销，需要重新验证后才能创建 Release。",
                next_action="核对最新构建与验收依据后重新发起发布验证。",
            )
    if (pending_task_actions & {"task.after_completed", "task.after_release_check"}) or has_pending_delivery_job:
        return "preparing_release", None
    if latest_release_job is not None:
        reason = latest_release_job["reason_code"] or ""
        if latest_release_job["state"] == "failed":
            return "needs_attention", TaskAttention(
                kind="blocked",
                code=reason or "release_autopilot_failed",
                summary="任务已完成，但自动打包 Release 步骤执行失败。",
                next_action="查看发布验证与构建记录，确认原因后重试创建 Release。",
            )
        if latest_release_job["state"] == "waiting_user":
            return "needs_attention", TaskAttention(
                kind="blocked",
                code=reason or "release_action_required",
                summary="任务已完成，打包 Release 还需要你处理。",
                next_action="核对发起人权限与发布条件后，手动完成发布打包。",
            )
    return "done", None


def batch_derive_task_states(
    connection: Connection,
    project_id: str,
    task_rows: Sequence[Mapping[str, Any]],
) -> dict[str, TaskBatchState]:
    """用 O(1) 条批量 SQL 推导整批任务的阶段、待处理提示、工作项统计与交付关联。"""
    if not task_rows:
        return {}
    task_ids = tuple(row["task_id"] for row in task_rows)

    work_items_by_task = _load_work_items(connection, task_ids)
    updated_at_map = _load_updated_at(connection, project_id, task_ids)
    delivery_by_task = {
        tid: did
        for tid, did in connection.execute(
            select(project_deliveries.c.task_id, project_deliveries.c.delivery_id).where(
                project_deliveries.c.project_id == project_id,
                project_deliveries.c.task_id.in_(task_ids),
            )
        ).all()
        if tid
    }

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
            .where(ht.project_id == project_id, ht.task_id.in_(active_ids), ht.state.in_(("preparing", "awaiting_human", "testing")))
            .order_by(ht.created_at.desc())
        ).mappings():
            active_ht.setdefault(row["task_id"], row)

    active_roles_by_task, latest_runs_by_task = _load_agent_activity(connection, active_ids)
    pending_actions, ht_rework_tasks, latest_finished, latest_release_job, pending_delivery_tasks = (
        _load_autopilot_jobs(connection, project_id, dynamic_rows, delivery_by_task)
    )

    # 合并队列最新条目
    merge_by_task: dict[str, MergeQueueEntry] = {}
    merge_created_by_task: dict[str, datetime] = {}
    if active_ids:
        mq = merge_queue.c
        for row in connection.execute(
            select(mq.task_id, mq.record_json, mq.created_at)
            .where(mq.project_id == project_id, mq.task_id.in_(active_ids), mq.state != "withdrawn")
            .distinct(mq.task_id)
            .order_by(mq.task_id, mq.position.desc())
        ).mappings():
            merge_by_task[row["task_id"]] = MergeQueueEntry.model_validate(row["record_json"])
            merge_created_by_task[row["task_id"]] = row["created_at"]

    # 仅针对等待验收 / 合入中 / 已合入的任务按需查关联状态
    ev = event_log.c
    awaiting_ev_ids = tuple(tid for tid, m in merge_by_task.items() if m.state == "awaiting_evidence")
    final_check_by_task: dict[str, tuple[ProductCheck, datetime]] = {}
    if awaiting_ev_ids:
        for row in connection.execute(
            select(ev.payload["task_id"].astext.label("task_id"), ev.payload, ev.created_at)
            .where(
                ev.project_id == project_id,
                ev.aggregate_kind == "product_check",
                ev.payload["task_id"].astext.in_(awaiting_ev_ids),
            )
            .order_by(ev.created_at.desc(), ev.aggregate_version.desc())
        ).mappings():
            tid = row["task_id"]
            if tid in final_check_by_task:
                continue
            check = ProductCheck.model_validate(row["payload"])
            if isinstance(check.request, FinalCheckRequest):
                final_check_by_task[tid] = (check, row["created_at"])

    unknown_dev_tasks = set(
        connection.scalars(
            select(dev_operations.c.task_id).where(
                dev_operations.c.task_id.in_(awaiting_ev_ids),
                dev_operations.c.operation_state == "unknown",
            )
        )
    ) if awaiting_ev_ids else set()

    applying_entries = {
        m.entry_id: (tid, m)
        for tid, m in merge_by_task.items()
        if m.state in {"applying", "preparing"}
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
                case((ev.event_type.in_(_MERGE_UNKNOWN_EVENTS), 1), else_=0).desc(),
            )
        ).mappings():
            tid, entry = applying_entries[row["aggregate_id"]]
            expected_ev = "integration.apply_unknown" if entry.state == "applying" else "integration.prepare_unknown"
            if (
                row["event_type"] == expected_ev
                and isinstance(row["payload"], dict)
                and row["payload"].get("attempt_id") == entry.attempt_id
            ):
                unknown_merge_tasks.add(tid)

    # 组合视图（用于 active 且未进合入或已合入返工的任务）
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

    # 初始启动权限拒绝事件
    init_perm_reason: dict[tuple[str, int], str] = {}
    if active_ids:
        for row in connection.execute(
            select(ev.aggregate_id, ev.aggregate_version, ev.payload["reason"].astext.label("reason")).where(
                ev.project_id == project_id,
                ev.aggregate_kind == "task",
                ev.aggregate_id.in_(active_ids),
                ev.event_type == "task.initial_permission_denied",
            )
        ).mappings():
            if row["reason"]:
                init_perm_reason[(row["aggregate_id"], int(row["aggregate_version"]))] = row["reason"]

    # 已合入任务阻塞项
    merged_tasks = [r for r in active_rows if r["task_id"] in merge_by_task and merge_by_task[r["task_id"]].state == "merged"]
    merged_blockers = _merged_blockers_batch(connection, project_id, merged_tasks)

    # 已完成任务的 Release 与发布验证状态
    has_release_tasks: set[str] = set()
    rel_val_by_task: dict[str, ReleaseValidationRecord] = {}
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
        if missing_rel_ids:
            rv = release_validations.c
            for row in connection.execute(
                select(rv.task_id, rv.value_json, rv.state, rv.stage, rv.revoked_at, rv.revoked_reason, rv.updated_at, rv.finished_at)
                .where(rv.project_id == project_id, rv.task_id.in_(missing_rel_ids))
                .distinct(rv.task_id)
                .order_by(rv.task_id, rv.created_at.desc(), rv.operation_id.desc())
            ).mappings():
                payload = dict(row["value_json"])
                payload.update({
                    "state": row["state"],
                    "stage": row["stage"],
                    "revoked_at": row["revoked_at"],
                    "revoked_reason": row["revoked_reason"],
                    "updated_at": row["updated_at"],
                    "finished_at": row["finished_at"],
                })
                rel_val_by_task[row["task_id"]] = ReleaseValidationRecord.model_validate(payload)

    # 逐条组装结果（纯内存计算，零额外 SQL）
    results: dict[str, TaskBatchState] = {}
    for task in task_rows:
        tid = task["task_id"]
        items = work_items_by_task.get(tid, [])
        req_items = [item for item in items if item.required]
        req_done = sum(1 for item in req_items if item.state in {"submitted", "accepted"})
        updated_at = max(
            ts for ts in (task["created_at"], updated_at_map.get(tid)) if ts is not None
        )
        cancellation = _cancellation_intent(task)
        state = task["state"]
        stage: TaskStage
        attention: TaskAttention | None = None

        if state == "cancelled":
            stage = "done"
        elif state == "failed":
            stage, attention = "needs_attention", TaskAttention(
                kind="failed", code="task_failed",
                summary="任务执行失败，自动流程已停止。",
                next_action="查看执行明细定位原因后重新发起或清理任务。",
            )
        elif task["cancel_requested_at"] is not None:
            stage, attention = "needs_attention", TaskAttention(
                kind="cancelling", code="cancellation_in_progress",
                summary="已收到取消请求，正在等待后台核对原有操作全部停止。",
                next_action="稍候自动完成取消；若长时间未结束，可在操作核对中查看阻塞项。",
            )
        elif state == "completed":
            stage, attention = _completed_stage_batch(
                tid,
                tid in has_release_tasks,
                rel_val_by_task.get(tid),
                pending_actions.get(tid, set()),
                tid in pending_delivery_tasks,
                latest_release_job.get(tid),
            )
        elif state == "paused":
            stage, attention = "needs_attention", TaskAttention(
                kind="paused", code="task_paused",
                summary="任务已暂停，后台不会继续派发新的自动步骤。",
                next_action="确认无误后点击恢复任务，继续自动推进。",
            )
        elif task["input_status"] != "valid":
            stage, attention = "needs_attention", TaskAttention(
                kind="input_review", code="input_not_current",
                summary="任务输入已变更或尚未确认有效，自动流程已暂停。",
                next_action="核对并确认最新任务输入后再继续推进。",
            )
        elif tid in active_handoffs:
            stage, attention = "needs_attention", TaskAttention(
                kind="human_handoff", code="workspace_handoff_active",
                summary="当前工作区已由人工接管，自动推进已暂停等待交还。",
                next_action="完成本地修改后交还工作区并确认输入，后台将继续推进。",
            )
        elif state == "waiting_input":
            stage, attention = "needs_attention", TaskAttention(
                kind="human_decision", code="task_waiting_input",
                summary="任务正在等待你补充信息或拍板确认。",
                next_action="查看待办说明并提交决定。",
            )
        elif state == "draft":
            stage = "starting"
        elif tid in wait_reasons:
            reason = wait_reasons[tid]
            action = "请在「开发与会话」查看原因，处理后暂停再恢复任务。"
            if reason in _BUDGET_CODES:
                action = "请核对本轮用量、任务预算和模型定价。"
            elif reason in _MODEL_CONFIG_CODES:
                action = "请在「模型配置」检查原会话使用的模型，修复后暂停再恢复任务。"
            elif reason in _PERMISSION_STOP_CODES:
                action = "请管理员核对原发起人的账号和成员权限，修复后暂停再恢复任务。"
            stage, attention = "needs_attention", TaskAttention(
                kind="budget_exhausted" if reason in _BUDGET_CODES else "blocked",
                code=reason,
                summary="已收到操作结果，原会话暂时无法继续。",
                next_action=action,
            )
        else:
            active_roles = active_roles_by_task.get(tid, set())
            runs = latest_runs_by_task.get(tid, [])
            run_attention = _attention_from_run(runs, items)
            pending = pending_actions.get(tid, set())
            ht_rework = tid in ht_rework_tasks
            autopilot_attention = None
            if not pending and not ht_rework:
                latest_run_at = runs[0]["created_at"] if runs else None
                check_tuple = final_check_by_task.get(tid)
                latest_check_at = check_tuple[1] if check_tuple else None
                latest_merge_at = merge_created_by_task.get(tid)
                latest_progress = max(
                    (ts for ts in (latest_run_at, latest_merge_at, latest_check_at) if ts is not None),
                    default=None,
                )
                autopilot_attention = _autopilot_attention_from_job(latest_finished.get(tid), latest_progress)

            merge_entry = merge_by_task.get(tid)
            composition = comp_by_task.get(tid)
            if merge_entry is not None:
                check_obj = final_check_by_task[tid][0] if tid in final_check_by_task else None
                stage, attention = _merge_stage(
                    merge_entry,
                    check_obj,
                    items,
                    merged_blockers.get(tid, ()),
                    composition,
                    merge_entry.state == "merged" and tid in active_ht,
                    active_roles=active_roles,
                    run_attention=run_attention,
                    has_unknown_dev_op=(merge_entry.state == "awaiting_evidence" and tid in unknown_dev_tasks),
                    has_unknown_merge_op=tid in unknown_merge_tasks,
                    pending_rework_autopilot=ht_rework or bool(
                        pending & {"task.resume_progress", "task.after_agent_run", "task.after_composition"}
                    ),
                    pending_merge_autopilot="task.after_merge_prepared" in pending,
                    pending_check_autopilot="task.after_final_check" in pending,
                    pending_completion_autopilot=bool(pending & {"task.after_merge_applied", "task.after_human_test"}),
                    autopilot_attention=autopilot_attention,
                )
            elif composition is not None and composition.state in {"queued", "blocked"}:
                if composition.state == "queued":
                    stage = "composing"
                elif active_roles:
                    stage = "planning" if "coordinator" in active_roles else "developing"
                elif pending & {"task.after_composition", "task.after_agent_run"}:
                    stage = "composing"
                elif autopilot_attention is not None and autopilot_attention.kind == "rework_limit":
                    stage, attention = "needs_attention", autopilot_attention
                elif run_attention is not None:
                    stage, attention = "needs_attention", run_attention
                else:
                    path_hint = f"（冲突文件：{composition.conflict_path}）" if composition.conflict_path else ""
                    stage, attention = "needs_attention", TaskAttention(
                        kind="merge_conflict", code=composition.code,
                        summary=f"多工作项候选组合时发现冲突或输入不一致{path_hint}，已暂停自动推进。",
                        next_action="查看冲突路径并处理返工或调整候选后重新组合。",
                    )
            else:
                item_att = _work_item_attention(items)
                if item_att is not None:
                    stage, attention = "needs_attention", item_att
                elif active_roles:
                    stage = "planning" if "coordinator" in active_roles else "developing"
                elif run_attention is not None:
                    stage, attention = "needs_attention", run_attention
                elif autopilot_attention is not None:
                    stage, attention = "needs_attention", autopilot_attention
                elif not items or all(i.state == "pending" for i in items):
                    perm_reason = init_perm_reason.get((tid, int(task["version"])))
                    if perm_reason is not None:
                        stage, attention = "needs_attention", TaskAttention(
                            kind="blocked", code=perm_reason,
                            summary=(
                                "发起人的账号已停用，任务未能启动。"
                                if perm_reason == "identity_not_current"
                                else "发起人已没有启动任务的权限。"
                            ),
                            next_action="请有权限的项目成员先暂停任务，再恢复任务。",
                        )
                    else:
                        stage = "starting"
                else:
                    assigned = [i for i in items if i.assignment is not None]
                    if task.get("collaboration_mode") == "multi" and not assigned:
                        stage = "planning"
                    else:
                        integ = next((i for i in assigned if i.assignment.key == "integration"), None)
                        if integ is not None and integ.state not in {"submitted", "accepted"}:
                            devs = [i for i in assigned if i.assignment.key != "integration" and not i.assignment.transferred_to]
                            stage = "composing" if (devs and all(i.state in {"submitted", "accepted"} for i in devs)) else "developing"
                        else:
                            stage = "developing"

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
