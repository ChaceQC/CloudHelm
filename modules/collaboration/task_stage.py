"""根据当前数据库事实推导任务面向用户的运行阶段与可读提示。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.engine import Connection

from database.json_access import json_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.autopilot import has_active_handoff
from modules.collaboration.proposal_tables import interface_change_proposals
from modules.collaboration.tables import task_wait_conditions
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.results import TaskAttention, TaskBlocker, TaskStage, WorkItemView

BUDGET_REASON_CODES = frozenset({
    "agent_budget_exceeded",
    "agent_budget_unknown_blocked",
    "agent_request_limit_reached",
    "model_budget_exhausted",
    "agent_budget_currency_unsupported",
    "model_pricing_unavailable",
})
MODEL_CONFIG_REASON_CODES = frozenset({
    "agent_model_configuration_not_configured",
    "agent_model_configuration_disabled",
    "agent_model_configuration_not_found",
    "agent_model_configuration_unsupported",
    "agent_model_secret_unavailable",
})
PERMISSION_STOP_REASON_CODES = frozenset({
    "permission_denied",
    "permission_revision_changed",
    "identity_not_current",
})
HUMAN_DECISION_REASON_CODES = frozenset({
    "agent_human_decision_required",
})
MANUAL_RUN_REASON_CODES = frozenset({
    "agent_no_progress",
    "agent_wait_cycle",
    "agent_result_requires_review",
    "work_plan_too_large",
    "agent_history_limit",
})
CONTINUE_RUN_CODES = frozenset({
    "agent_candidate_ready",
    "agent_plan_ready",
    "agent_proposal_decided",
    "agent_proposal_waiting",
    "agent_continue_required",
    "turn_limit_reached",
    "agent_run_deadline_exceeded",
    "agent_workspace_preparing",
    "agent_reply_waiting",
    "agent_operation_waiting",
    "agent_diagnosis_ready",
    "agent_verification_report_ready",
    "agent_review_feedback_ready",
    "agent_turn_committed",
})
UNKNOWN_REASON_SUFFIXES = (
    "_unknown",
    "_unconfirmed",
    "_reconciliation_required",
    "_requires_reconciliation",
)
MERGE_UNKNOWN_EVENTS = ("integration.apply_unknown", "integration.prepare_unknown")

_PIPELINE_WAIT_BLOCK_REASONS = frozenset({
    "work_item_dependencies_pending",
    "work_item_integration_pending",
})
_HUMAN_TEST_BLOCKER_CODES = frozenset({
    "human_test_required",
    "human_conclusion_missing",
    "human_test_gate_unresolved",
    "human_test_not_current",
    "human_skip_not_authorized_by_policy",
    "human_conclusion_not_authorized",
})
_COORDINATOR_ATTENTION_REASONS = frozenset({
    "agent_rework_suggested",
    "agent_human_decision_required",
})


@dataclass(frozen=True, slots=True)
class TaskStageInputs:
    """纯内存推导任务阶段与待处理提示所需的全部只读事实。"""

    task: Mapping[str, Any]
    work_items: Sequence[Any]
    blockers: Sequence[TaskBlocker] = ()
    composition: CompositionView | None = None
    has_active_handoff: bool = False
    wait_blocked_reason: str | None = None
    active_roles: frozenset[str] = frozenset()
    latest_runs: Sequence[Mapping[str, Any]] = ()
    pending_autopilot_actions: frozenset[str] = frozenset()
    has_human_test_rework_job: bool = False
    latest_finished_job: Mapping[str, Any] | None = None
    latest_merge_entry: MergeQueueEntry | None = None
    latest_merge_at: datetime | None = None
    latest_final_check: ProductCheck | None = None
    latest_release_validation: ReleaseValidationRecord | None = None
    latest_check_at: datetime | None = None
    has_active_human_test: bool = False
    has_unknown_dev_op: bool = False
    has_unknown_merge_op: bool = False
    initial_permission_denied_reason: str | None = None
    has_release: bool = False
    has_pending_delivery_release_job: bool = False
    latest_release_job: Mapping[str, Any] | None = None
    escalated_proposal: Mapping[str, Any] | None = None


def _trim_text(value: str | None, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def extract_run_reason(
    result_json: Mapping[str, Any] | Any,
) -> tuple[str | None, Mapping[str, Any]]:
    """统一读取单轮运行的终止原因码，缺失时回退到 handoff.reason。"""
    result = result_json if isinstance(result_json, Mapping) else {}
    turn = result.get("turn") if isinstance(result.get("turn"), Mapping) else {}
    handoff = result.get("handoff") if isinstance(result.get("handoff"), Mapping) else {}
    raw_reason = turn.get("reason_code") or handoff.get("reason")
    reason = raw_reason if isinstance(raw_reason, str) and raw_reason else None
    return reason, handoff


def classify_agent_run_outcome(
    state: str | None,
    result_json: Mapping[str, Any] | Any = None,
    *,
    reason: str | None = None,
) -> tuple[str, str | None]:
    """统一归类单轮 Agent 运行的结果类型与原因码。"""
    if state in {"queued", "running"}:
        return "running", None
    resolved_reason = reason if (isinstance(reason, str) and reason) else extract_run_reason(result_json)[0]
    if state == "succeeded" and resolved_reason in CONTINUE_RUN_CODES:
        return "continue", resolved_reason
    if resolved_reason in HUMAN_DECISION_REASON_CODES:
        return "human_decision", resolved_reason
    if resolved_reason == "agent_rework_suggested":
        return "rework_suggested", resolved_reason
    if resolved_reason in BUDGET_REASON_CODES:
        return "budget_exhausted", resolved_reason
    if isinstance(resolved_reason, str) and resolved_reason.endswith(UNKNOWN_REASON_SUFFIXES):
        return "operation_unknown", resolved_reason
    if resolved_reason in MANUAL_RUN_REASON_CODES:
        return "manual_attention", resolved_reason
    if state == "failed":
        return "failed", resolved_reason or "agent_turn_failed"
    if state == "interrupted":
        return "interrupted", resolved_reason
    return "none", resolved_reason


def parse_release_validation_row(row: Mapping[str, Any]) -> ReleaseValidationRecord:
    """结合表列与 JSON 载荷还原最新状态的发布验证记录。"""
    payload = dict(row["value_json"])
    for key in ("state", "stage", "revoked_at", "revoked_reason", "updated_at", "finished_at"):
        if key in row:
            payload[key] = row[key]
    return ReleaseValidationRecord.model_validate(payload)


def _latest_merge_entry(connection: Connection, task_id: str) -> MergeQueueEntry | None:
    payload = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state != "withdrawn",
    ).order_by(merge_queue.c.position.desc()).limit(1))
    return MergeQueueEntry.model_validate(payload) if payload is not None else None


def _latest_merge_at(connection: Connection, project_id: str, task_id: str) -> datetime | None:
    mq, ev = merge_queue.c, event_log.c
    return connection.scalar(
        select(func.greatest(func.max(mq.created_at), func.max(ev.created_at)))
        .select_from(merge_queue.outerjoin(event_log, and_(
            ev.project_id == project_id,
            ev.aggregate_kind == "integration",
            ev.aggregate_id == mq.entry_id,
            ev.event_type != "integration.withdrawn",
        )))
        .where(mq.task_id == task_id, mq.state != "withdrawn")
    )


def _latest_checks(
    connection: Connection, project_id: str, task_id: str,
) -> tuple[ProductCheck | None, ReleaseValidationRecord | None, datetime | None]:
    ev = event_log.c
    rows = connection.execute(select(ev.payload, ev.created_at).where(
        ev.project_id == project_id,
        ev.aggregate_kind == "product_check",
        json_text(ev.payload, "task_id") == task_id,
    ).order_by(ev.created_at.desc(), ev.aggregate_version.desc()).limit(16)).all()
    latest_final: ProductCheck | None = None
    for payload, _ in rows:
        check = ProductCheck.model_validate(payload)
        if isinstance(check.request, FinalCheckRequest):
            latest_final = check
            break

    rv = release_validations.c
    val_row = connection.execute(select(
        rv.value_json,
        rv.state,
        rv.stage,
        rv.revoked_at,
        rv.revoked_reason,
        rv.updated_at,
        rv.finished_at,
    ).where(
        rv.project_id == project_id,
        rv.task_id == task_id,
    ).order_by(
        rv.created_at.desc(),
        rv.operation_id.desc(),
    ).limit(1)).mappings().one_or_none()
    latest_validation = parse_release_validation_row(val_row) if val_row is not None else None
    timestamps = [
        ts for ts in (rows[0].created_at if rows else None, val_row["updated_at"] if val_row else None)
        if ts is not None
    ]
    return latest_final, latest_validation, max(timestamps) if timestamps else None


def _has_unknown_merge_operation(connection: Connection, entry: MergeQueueEntry) -> bool:
    if entry.state not in {"applying", "preparing"}:
        return False
    expected_event = "integration.apply_unknown" if entry.state == "applying" else "integration.prepare_unknown"
    ev = event_log.c
    latest = connection.execute(select(ev.event_type, ev.payload).where(
        ev.project_id == entry.project_id,
        ev.aggregate_kind == "integration",
        ev.aggregate_id == entry.entry_id,
    ).order_by(
        ev.created_at.desc(),
        ev.aggregate_version.desc(),
        case((ev.event_type.in_(MERGE_UNKNOWN_EVENTS), 1), else_=0).desc(),
    ).limit(1)).mappings().one_or_none()
    return (
        latest is not None
        and latest["event_type"] == expected_event
        and isinstance(latest["payload"], Mapping)
        and latest["payload"].get("attempt_id") == entry.attempt_id
    )


def _has_unknown_dev_operation(connection: Connection, task_id: str) -> bool:
    return connection.scalar(select(dev_operations.c.operation_id).where(
        dev_operations.c.task_id == task_id,
        dev_operations.c.operation_state == "unknown",
    ).limit(1)) is not None


def _pending_autopilot(
    connection: Connection, task: Mapping[str, Any],
) -> tuple[frozenset[str], bool]:
    actions: set[str] = set()
    human_test_rework = False
    j = autopilot_jobs.c
    for action, trigger_kind in connection.execute(select(j.action, j.trigger_kind).where(
        j.subject_kind == "task",
        j.subject_id == task["task_id"],
        j.state.in_(("queued", "running")),
        j.expected_control_revision == task["control_revision"],
        j.expected_input_validity_revision == task["input_validity_revision"],
    )):
        if action == "task.after_human_test" and trigger_kind == "human_test_rework":
            human_test_rework = True
        else:
            actions.add(action)
    return frozenset(actions), human_test_rework


def _has_active_human_test(connection: Connection, task_id: str) -> bool:
    return connection.scalar(select(human_test_sessions.c.session_id).where(
        human_test_sessions.c.task_id == task_id,
        human_test_sessions.c.state.in_(("preparing", "awaiting_human", "testing")),
    ).limit(1)) is not None


def _agent_activity(connection: Connection, task_id: str) -> tuple[frozenset[str], list[Mapping[str, Any]]]:
    r, s = agent_runs.c, agent_sessions.c
    active_rows = connection.execute(select(
        json_text(r.start_json, "policy", "role").label("role"),
    ).join(agent_sessions, s.session_id == r.session_id).where(
        s.task_id == task_id,
        s.deleted_at.is_(None),
        r.state.in_(("queued", "running")),
    )).mappings().all()
    active_roles = frozenset(row["role"] for row in active_rows if row["role"])

    latest_rows = list(connection.execute(select(
        r.run_id,
        r.session_id,
        r.state,
        r.created_at,
        json_text(r.start_json, "policy", "role").label("role"),
        json_text(r.start_json, "context", "work_item_id").label("work_item_id"),
        r.result_json,
    ).join(agent_sessions, s.session_id == r.session_id).where(
        s.task_id == task_id,
        s.deleted_at.is_(None),
    ).distinct(r.session_id).order_by(
        r.session_id,
        r.created_at.desc(),
        r.run_id.desc(),
    )).mappings().all())
    latest_rows.sort(key=lambda item: (item["created_at"], item["run_id"]), reverse=True)
    return active_roles, latest_rows


def _latest_finished_autopilot_job(connection: Connection, task: Mapping[str, Any]) -> Mapping[str, Any] | None:
    j = autopilot_jobs.c
    return connection.execute(select(
        j.state,
        j.reason_code,
        j.finished_at,
    ).where(
        j.subject_kind == "task",
        j.subject_id == task["task_id"],
        j.finished_at.is_not(None),
        j.expected_control_revision == task["control_revision"],
        j.expected_input_validity_revision == task["input_validity_revision"],
    ).order_by(
        j.finished_at.desc().nullslast(),
        j.created_at.desc(),
    ).limit(1)).mappings().one_or_none()


def _initial_permission_reason(connection: Connection, task: Mapping[str, Any]) -> str | None:
    if task["state"] != "active":
        return None
    ev = event_log.c
    return connection.scalar(select(json_text(ev.payload, "reason")).where(
        ev.project_id == task["project_id"],
        ev.aggregate_kind == "task",
        ev.aggregate_id == task["task_id"],
        ev.aggregate_version == task["version"],
        ev.event_type == "task.initial_permission_denied",
    ))


def _initial_permission_attention_from_reason(reason: str | None) -> TaskAttention | None:
    if reason is None:
        return None
    return TaskAttention(
        kind="blocked",
        code=reason,
        summary=(
            "发起人的账号已停用，任务未能启动。"
            if reason == "identity_not_current"
            else "发起人已没有启动任务的权限。"
        ),
        next_action="请有权限的项目成员先暂停任务，再恢复任务。",
    )


def initial_permission_attention(connection: Connection, task: Mapping[str, Any]) -> TaskAttention | None:
    return _initial_permission_attention_from_reason(_initial_permission_reason(connection, task))


def _work_item_attention(work_items: Sequence[Any]) -> TaskAttention | None:
    if any(item.state == "blocked" and item.blocked_reason == "rework_needs_decision" for item in work_items):
        return TaskAttention(
            kind="rework_limit",
            code="rework_needs_decision",
            summary="自动返工已达到次数上限，需要你决定后续方案。",
            next_action="查看返工问题明细，决定补充指导、接管修改或调整方案。",
        )
    for item in work_items:
        if item.state == "blocked":
            if item.blocked_reason in _PIPELINE_WAIT_BLOCK_REASONS:
                continue
            return TaskAttention(
                kind="blocked",
                code=item.blocked_reason or "work_item_blocked",
                summary="有工作项处于阻塞状态，后台已暂停继续推进。",
                next_action="查看阻塞原因并处理后继续。",
            )
        if item.state == "failed":
            return TaskAttention(
                kind="failed",
                code=item.blocked_reason or "work_item_failed",
                summary="有工作项执行失败，自动流程已停下。",
                next_action="查看失败详情后决定重试或人工接管。",
            )
    return None


def _attention_from_run(
    latest_runs: Sequence[Mapping[str, Any]],
    work_items: Sequence[Any],
) -> TaskAttention | None:
    by_item = {item.work_item_id: item for item in work_items}
    has_work_plan = any(item.assignment is not None for item in work_items)
    for row in latest_runs:
        if row["state"] in {"queued", "running"}:
            continue
        item = by_item.get(row["work_item_id"])
        if item is not None and item.state in {"submitted", "accepted"} and row["role"] == "developer":
            continue
        reason, handoff = extract_run_reason(row["result_json"])
        if row["role"] == "coordinator" and has_work_plan and reason not in _COORDINATOR_ATTENTION_REASONS:
            continue
        category, code = classify_agent_run_outcome(row["state"], row["result_json"], reason=reason)
        if category == "continue":
            continue
        if category == "human_decision":
            summary = _trim_text(handoff.get("summary"), limit=512) or "需求存在歧义或待确认事项，需要你决定后再继续。"
            next_action = _trim_text(handoff.get("next_action"), limit=512) or "查看协调说明并回复确认方案。"
            return TaskAttention(
                kind="human_decision",
                code=code or "agent_human_decision_required",
                summary=summary,
                next_action=next_action,
            )
        if category == "budget_exhausted":
            return TaskAttention(
                kind="budget_exhausted",
                code=code or "agent_budget_exceeded",
                summary="任务预算或模型请求次数已达到上限，后台已停止继续调用模型。",
                next_action="核对当前费用与产出后，按需调整预算或接管继续处理。",
            )
        if category == "operation_unknown":
            return TaskAttention(
                kind="operation_unknown",
                code=code or "operation_unknown",
                summary="有外部执行操作的结果尚未确认，后台已暂停自动推进。",
                next_action="请到操作核对中查询原操作结果，确认后再继续。",
            )
        if category == "rework_suggested":
            summary = _trim_text(handoff.get("summary")) or "后台会话建议返工调整，需要你介入确认。"
            next_action = _trim_text(handoff.get("next_action")) or "查看执行明细并在开发会话中回复或接管修改。"
            return TaskAttention(
                kind="blocked",
                code=code or "agent_rework_suggested",
                summary=summary,
                next_action=next_action,
            )
        if category in {"manual_attention", "failed"}:
            summary = _trim_text(handoff.get("summary")) or "后台开发会话已暂停，需要你介入确认。"
            next_action = _trim_text(handoff.get("next_action")) or "查看执行明细定位原因后决定继续或接管修改。"
            return TaskAttention(
                kind="blocked",
                code=code or "agent_turn_failed",
                summary=summary,
                next_action=next_action,
            )
    return None


def _evaluate_autopilot_attention(
    job: Mapping[str, Any] | None,
    latest_progress_at: datetime | None,
) -> TaskAttention | None:
    if job is None or job["state"] in {"ready", "completed"}:
        return None
    reason = job["reason_code"] or ""
    if job["state"] == "waiting_external" and not reason.endswith(UNKNOWN_REASON_SUFFIXES):
        return None
    if latest_progress_at is not None and job["finished_at"] is not None and latest_progress_at > job["finished_at"]:
        return None
    if reason == "auto_continue_limit_reached":
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="开发会话已达到自动续跑轮次上限，后台已停止继续推进。",
            next_action="查看当前改动与执行记录，按需手动继续会话、调高续跑上限或接管修改。",
        )
    if reason == "auto_rework_limit_reached":
        return TaskAttention(
            kind="rework_limit",
            code=reason,
            summary="自动返工已达到次数上限，后台已停止继续尝试。",
            next_action="查看最近的冲突或验收失败明细，补充指导、调高返工上限或接管修改。",
        )
    if reason.endswith(UNKNOWN_REASON_SUFFIXES):
        return TaskAttention(
            kind="operation_unknown",
            code=reason,
            summary="有外部执行操作的结果尚未确认，后台已暂停自动推进。",
            next_action="请到操作核对中查询原操作结果，确认后再继续。",
        )
    if reason in BUDGET_REASON_CODES:
        return TaskAttention(
            kind="budget_exhausted",
            code=reason,
            summary="任务预算不足或当前模型计费配置不匹配，后台已停止继续调用模型。",
            next_action="核对费用与模型定价后，调整预算或模型配置再继续。",
        )
    if reason in MODEL_CONFIG_REASON_CODES:
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="项目未配置可用的默认模型，或模型密钥不可用，无法自动启动会话。",
            next_action="在模型配置中启用默认模型并核对密钥后，再继续任务。",
        )
    if reason == "verification_product_source_required":
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="当前发起人与项目验收资产登记人不一致，未能自动启动正式验收。",
            next_action="由具备项目管理与验收权限的成员发起正式验收。",
        )
    if reason in {"auto_rework_target_unavailable", "merge_withdraw_failed"}:
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="自动返工前置条件未满足，后台已暂停继续推进。",
            next_action="核对开发会话和合并队列状态后，手动决定后续处理。",
        )
    if reason.startswith("work_plan_"):
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="协调 Agent 给出的分工方案未通过校验，未能自动保存。",
            next_action="查看协调建议并手动调整分工，或补充说明后重新协调。",
        )
    if reason in PERMISSION_STOP_REASON_CODES:
        return TaskAttention(
            kind="blocked",
            code=reason,
            summary="原发起人的权限已变更或不足，后台已停止自动推进。",
            next_action="确认项目成员权限后，由有权限的成员继续操作。",
        )
    if job["state"] == "failed":
        return TaskAttention(
            kind="blocked",
            code=reason or "autopilot_execution_failed",
            summary="后台自动推进步骤执行失败，已暂停继续调度。",
            next_action="查看执行明细定位原因后决定重试或接管处理。",
        )
    if job["state"] == "waiting_user":
        return TaskAttention(
            kind="blocked",
            code=reason or "task_action_required",
            summary="任务正在等待你处理。",
            next_action="查看当前工作项和最近的执行记录，处理待办后继续。",
        )
    return None


def _evaluate_completed_stage(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None]:
    if inputs.has_release:
        return "done", None
    release_validation = inputs.latest_release_validation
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
    if (
        (inputs.pending_autopilot_actions & {"task.after_completed", "task.after_release_check"})
        or inputs.has_pending_delivery_release_job
    ):
        return "preparing_release", None
    latest_release_job = inputs.latest_release_job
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


def _final_check_failure_attention(reason_code: str | None) -> TaskAttention:
    code = reason_code or "verification_failed"
    if code == "project_descriptor_required":
        return TaskAttention(
            kind="blocked",
            code=code,
            summary="仓库根目录缺少 cloudhelm.project.json，无法解析镜像构建与验收配置（project_descriptor_required）。",
            next_action="在仓库根目录补充 cloudhelm.project.json、compose.yaml 和对应 Dockerfile（也可先在代码源运行 AI 部署分析生成），提交新候选后再重新验收。",
        )
    if code == "workspace_project_descriptor_invalid":
        return TaskAttention(
            kind="blocked",
            code=code,
            summary="cloudhelm.project.json 格式或字段校验未通过，无法继续构建（workspace_project_descriptor_invalid）。",
            next_action="核对 cloudhelm.project.json 的 schema_revision、services、compose_path 等字段，修正后重新提交候选。",
        )
    if code == "build_dockerfile_missing":
        return TaskAttention(
            kind="blocked",
            code=code,
            summary="compose.yaml 声明的 Dockerfile 不存在，无法构建镜像（build_dockerfile_missing）。",
            next_action="补齐缺失的 Dockerfile 或修正 compose.yaml 中的 build.context / dockerfile 路径后重新提交候选。",
        )
    if code in {"build_context_path_invalid", "build_dockerfile_path_invalid"}:
        return TaskAttention(
            kind="blocked",
            code=code,
            summary=f"compose.yaml 中的构建上下文或 Dockerfile 路径不合法（{code}）。",
            next_action="请使用仓库内相对路径配置 build.context 和 dockerfile 后重新提交候选。",
        )
    if code == "final_build_failed":
        return TaskAttention(
            kind="blocked",
            code=code,
            summary="合并前镜像构建失败（final_build_failed），无法完成正式验收。",
            next_action="打开对应构建操作查看失败日志，修复代码、依赖或 Dockerfile 后重新提交候选。",
        )
    if code.startswith("compose_") or code in {"service_count_out_of_bounds", "undeclared_controlled_variable"}:
        return TaskAttention(
            kind="blocked",
            code=code,
            summary=f"Compose 编排配置校验未通过（{code}），无法构建镜像。",
            next_action="请核对 compose.yaml 的服务、端口、变量和 x-cloudhelm 声明，修正后重新提交候选。",
        )
    return TaskAttention(
        kind="blocked",
        code=code,
        summary=f"正式验收未通过（{code}），等待返工修复或人工排查。",
        next_action="查看下方报错代码或「验收与测试 / 合入与资源」明细，等待自动返工或手动接管修复。",
    )


def _merge_stage(
    entry: MergeQueueEntry,
    final_check: ProductCheck | None,
    work_items: Sequence[Any],
    blockers: Sequence[TaskBlocker],
    composition: CompositionView | None,
    has_active_human_test: bool,
    *,
    active_roles: frozenset[str] | set[str],
    run_attention: TaskAttention | None = None,
    has_unknown_dev_op: bool = False,
    has_unknown_merge_op: bool = False,
    pending_rework_autopilot: bool = False,
    pending_merge_autopilot: bool = False,
    pending_check_autopilot: bool = False,
    pending_completion_autopilot: bool = False,
    autopilot_attention: TaskAttention | None = None,
) -> tuple[TaskStage, TaskAttention | None]:
    if entry.state == "merged":
        if active_roles & {"developer", "coordinator"}:
            return ("planning" if "coordinator" in active_roles else "developing"), None
        item_attention = _work_item_attention(work_items)
        if item_attention is not None and item_attention.kind == "rework_limit":
            return "needs_attention", item_attention
        if pending_rework_autopilot:
            return "developing", None
        if composition is not None and composition.state == "queued":
            return "composing", None
        if autopilot_attention is not None and autopilot_attention.kind == "rework_limit":
            return "needs_attention", autopilot_attention
        if item_attention is not None:
            return "needs_attention", item_attention
        if run_attention is not None:
            return "needs_attention", run_attention

        blocker_codes = {blocker.code for blocker in blockers}
        all_required_delivered = all(item.state in {"submitted", "accepted"} for item in work_items if item.required)
        # 复测结论也是解决返工项的条件，先告诉测试人员需要检查当前合入的版本。
        if all_required_delivered and (
            has_active_human_test
            or bool(blocker_codes & _HUMAN_TEST_BLOCKER_CODES)
            or (autopilot_attention is not None and autopilot_attention.code == "human_test_required")
        ):
            return "needs_attention", TaskAttention(
                kind="human_test",
                code="human_test_required",
                summary="代码已合入，等待人工复测。" if "rework_unresolved" in blocker_codes else "代码已合入，等待人工测试。",
                next_action="请测试人员在「验收与测试」检查本次合入的版本并提交结论。",
            )
        if "rework_unresolved" in blocker_codes or not all_required_delivered:
            if autopilot_attention is not None:
                return "needs_attention", autopilot_attention
            if "rework_unresolved" in blocker_codes:
                return "needs_attention", TaskAttention(
                    kind="blocked",
                    code="rework_unresolved",
                    summary="代码已合入目标分支，但仍有未解决的阻塞返工项，暂不能完成任务。",
                    next_action="查看并处理未解决的返工项后再完成任务。",
                )
            return "developing", None

        if pending_completion_autopilot:
            return "completing", None
        environment = next((item for item in blockers if item.environment_id), None)
        if environment:
            return "needs_attention", TaskAttention(
                kind="operation_unknown",
                code=environment.code,
                summary=f"环境 {environment.environment_id} 仍在使用或等待清理，暂不能完成任务。",
                next_action="停止仍在使用的预览，等待代理确认断开和执行器回收实例。",
            )
        if "writes_unsettled" in blocker_codes:
            return "needs_attention", TaskAttention(
                kind="operation_unknown",
                code="writes_unsettled",
                summary="代码已合入目标分支，但仍有未结束或结果未确认的操作，暂不能完成任务。",
                next_action="请到操作核对中确认全部写操作已结束，再继续完成任务。",
            )
        if autopilot_attention is not None:
            return "needs_attention", autopilot_attention
        return "completing", None
    if entry.state == "conflict":
        if pending_merge_autopilot:
            return "merging", None
        return "needs_attention", TaskAttention(
            kind="merge_conflict",
            code="merge_conflict",
            summary="合并队列检测到代码冲突，无法自动合入目标分支。",
            next_action="查看冲突文件并处理返工，或在工作区解决冲突后重新提交候选。",
        )
    if entry.state in {"applying", "preparing"}:
        if has_unknown_merge_op:
            return "needs_attention", TaskAttention(
                kind="operation_unknown",
                code="merge_operation_unknown",
                summary="合并队列执行结果尚未确认，后台已停止自动推进。",
                next_action="请到合并队列核对原操作结果，确认后再决定下一步。",
            )
        return "merging", None
    if entry.state == "awaiting_evidence":
        if has_unknown_dev_op:
            return "needs_attention", TaskAttention(
                kind="operation_unknown",
                code="workspace_development_operation_unknown",
                summary="开发环境销毁或控制操作结果尚未确认，已暂停自动验收。",
                next_action="请到操作核对中确认开发环境状态后再继续。",
            )
        if final_check is not None and final_check.subject_id == entry.attempt_id:
            if final_check.state == "unknown":
                return "needs_attention", TaskAttention(
                    kind="operation_unknown",
                    code=final_check.reason_code or "verification_unknown",
                    summary="正式验收执行结果尚未确认，已暂停自动合入。",
                    next_action="请先核对构建与验收操作状态，确认后再处理。",
                )
            if final_check.state == "failed":
                if pending_check_autopilot:
                    return "verifying", None
                return "needs_attention", _final_check_failure_attention(final_check.reason_code)
        if autopilot_attention is not None:
            return "needs_attention", autopilot_attention
        return "verifying", None
    return "merging", None


def load_task_stage_inputs(
    connection: Connection,
    task: Mapping[str, Any],
    work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker],
    composition: CompositionView | None,
) -> TaskStageInputs:
    """为单任务推导加载所需数据库只读事实，在终态或前置拦截态下自动跳过无关查询。"""
    state = task["state"]
    if state in {"cancelled", "failed"} or task["cancel_requested_at"] is not None:
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition)

    if state == "completed":
        has_release = connection.scalar(select(releases.c.release_id).where(
            releases.c.project_id == task["project_id"],
            releases.c.task_id == task["task_id"],
            releases.c.revoked_at.is_(None),
        ).limit(1)) is not None
        if has_release:
            return TaskStageInputs(
                task=task, work_items=work_items, blockers=blockers, composition=composition, has_release=True,
            )
        _, release_check, _ = _latest_checks(connection, task["project_id"], task["task_id"])
        pending, _ = _pending_autopilot(connection, task)
        delivery_id = connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == task["project_id"],
            project_deliveries.c.task_id == task["task_id"],
        ))
        j = autopilot_jobs.c
        has_pending_delivery = False
        if delivery_id is not None:
            has_pending_delivery = connection.scalar(select(j.workflow_id).where(
                j.subject_kind == "delivery",
                j.subject_id == delivery_id,
                j.state.in_(("queued", "running")),
                j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
            ).limit(1)) is not None
        latest_release_job = connection.execute(select(j.state, j.reason_code).where(
            j.subject_kind == "task",
            j.subject_id == task["task_id"],
            j.action.in_(("task.after_completed", "task.after_release_check")),
            j.finished_at.is_not(None),
            j.expected_control_revision == task["control_revision"],
        ).order_by(j.finished_at.desc().nullslast(), j.created_at.desc()).limit(1)).mappings().one_or_none()
        if latest_release_job is None and delivery_id is not None:
            latest_release_job = connection.execute(select(j.state, j.reason_code).where(
                j.subject_kind == "delivery",
                j.subject_id == delivery_id,
                j.action.in_(("delivery.after_release_validation", "delivery.after_build")),
                j.finished_at.is_not(None),
            ).order_by(j.finished_at.desc().nullslast(), j.created_at.desc()).limit(1)).mappings().one_or_none()
        return TaskStageInputs(
            task=task,
            work_items=work_items,
            blockers=blockers,
            composition=composition,
            has_release=False,
            latest_release_validation=release_check,
            pending_autopilot_actions=pending,
            has_pending_delivery_release_job=has_pending_delivery,
            latest_release_job=latest_release_job,
        )

    if state in {"paused", "waiting_input", "draft"} or task["input_status"] != "valid":
        return TaskStageInputs(task=task, work_items=work_items, blockers=blockers, composition=composition)

    if has_active_handoff(connection, task["task_id"]):
        return TaskStageInputs(
            task=task, work_items=work_items, blockers=blockers, composition=composition, has_active_handoff=True,
        )

    wait = task_wait_conditions.c
    wait_reason = connection.scalar(select(wait.resume_blocked_reason).where(
        wait.task_id == task["task_id"],
        wait.state == "waiting",
        wait.resume_blocked_reason.is_not(None),
    ).order_by(wait.wait_condition_id).limit(1))
    if wait_reason:
        return TaskStageInputs(
            task=task,
            work_items=work_items,
            blockers=blockers,
            composition=composition,
            wait_blocked_reason=wait_reason,
        )

    final_check, release_check, latest_check_at = _latest_checks(connection, task["project_id"], task["task_id"])
    active_roles, latest_runs = _agent_activity(connection, task["task_id"])
    pending, human_test_rework = _pending_autopilot(connection, task)
    latest_finished = (
        _latest_finished_autopilot_job(connection, task)
        if not pending and not human_test_rework
        else None
    )
    merge_entry = _latest_merge_entry(connection, task["task_id"])
    latest_merge_at = (
        _latest_merge_at(connection, task["project_id"], task["task_id"])
        if latest_finished is not None
        else None
    )
    has_active_ht = (
        merge_entry is not None
        and merge_entry.state == "merged"
        and _has_active_human_test(connection, task["task_id"])
    )
    has_unknown_dev = (
        merge_entry is not None
        and merge_entry.state == "awaiting_evidence"
        and _has_unknown_dev_operation(connection, task["task_id"])
    )
    has_unknown_merge = (
        merge_entry is not None
        and _has_unknown_merge_operation(connection, merge_entry)
    )
    init_perm_reason = (
        _initial_permission_reason(connection, task)
        if merge_entry is None and (not work_items or all(item.state == "pending" for item in work_items))
        else None
    )
    p = interface_change_proposals.c
    escalated_proposal = connection.execute(
        select(p.proposal_id, p.proposal_json, p.decision_json)
        .where(p.task_id == task["task_id"], p.state == "escalated")
        .order_by(p.updated_at.desc(), p.proposal_id.desc())
        .limit(1)
    ).mappings().one_or_none()

    return TaskStageInputs(
        task=task,
        work_items=work_items,
        blockers=blockers,
        composition=composition,
        active_roles=active_roles,
        latest_runs=latest_runs,
        pending_autopilot_actions=pending,
        has_human_test_rework_job=human_test_rework,
        latest_finished_job=latest_finished,
        latest_merge_entry=merge_entry,
        latest_merge_at=latest_merge_at,
        latest_final_check=final_check,
        latest_release_validation=release_check,
        latest_check_at=latest_check_at,
        has_active_human_test=has_active_ht,
        has_unknown_dev_op=has_unknown_dev,
        has_unknown_merge_op=has_unknown_merge,
        initial_permission_denied_reason=init_perm_reason,
        escalated_proposal=escalated_proposal,
    )


def evaluate_task_stage(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None]:
    """根据预加载的只读事实在内存中判定任务阶段与待处理提示。"""
    task = inputs.task
    work_items = inputs.work_items
    state = task["state"]

    if state == "cancelled":
        return "done", None
    if state == "failed":
        return "needs_attention", TaskAttention(
            kind="failed",
            code="task_failed",
            summary="任务执行失败，自动流程已停止。",
            next_action="查看执行明细定位原因后重新发起或清理任务。",
        )
    if task["cancel_requested_at"] is not None:
        return "needs_attention", TaskAttention(
            kind="cancelling",
            code="cancellation_in_progress",
            summary="已收到取消请求，正在等待后台核对原有操作全部停止。",
            next_action="稍候自动完成取消；若长时间未结束，可在操作核对中查看阻塞项。",
        )
    if state == "completed":
        return _evaluate_completed_stage(inputs)
    if state == "paused":
        return "needs_attention", TaskAttention(
            kind="paused",
            code="task_paused",
            summary="任务已暂停，后台不会继续派发新的自动步骤。",
            next_action="确认无误后点击恢复任务，继续自动推进。",
        )
    if task["input_status"] != "valid":
        return "needs_attention", TaskAttention(
            kind="input_review",
            code="input_not_current",
            summary="任务输入已变更或尚未确认有效，自动流程已暂停。",
            next_action="核对并确认最新任务输入后再继续推进。",
        )
    if inputs.has_active_handoff:
        return "needs_attention", TaskAttention(
            kind="human_handoff",
            code="workspace_handoff_active",
            summary="当前工作区已由人工接管，自动推进已暂停等待交还。",
            next_action="完成本地修改后交还工作区并确认输入，后台将继续推进。",
        )
    if state == "waiting_input":
        return "needs_attention", TaskAttention(
            kind="human_decision",
            code="task_waiting_input",
            summary="任务正在等待你补充信息或拍板确认。",
            next_action="查看待办说明并提交决定。",
        )
    if state == "draft":
        return "starting", None

    if inputs.wait_blocked_reason:
        reason = inputs.wait_blocked_reason
        action = "请在「开发与会话」查看原因，处理后暂停再恢复任务。"
        if reason in BUDGET_REASON_CODES:
            action = "请核对本轮用量、任务预算和模型定价。"
        elif reason in MODEL_CONFIG_REASON_CODES:
            action = "请在「模型配置」检查原会话使用的模型，修复后暂停再恢复任务。"
        elif reason in PERMISSION_STOP_REASON_CODES:
            action = "请管理员核对原发起人的账号和成员权限，修复后暂停再恢复任务。"
        return "needs_attention", TaskAttention(
            kind="budget_exhausted" if reason in BUDGET_REASON_CODES else "blocked",
            code=reason,
            summary="已收到操作结果，原会话暂时无法继续。",
            next_action=action,
        )

    if inputs.escalated_proposal is not None:
        proposal_payload = inputs.escalated_proposal.get("proposal_json") or {}
        decision_payload = inputs.escalated_proposal.get("decision_json") or {}
        title = _trim_text(proposal_payload.get("title"), limit=120) or inputs.escalated_proposal["proposal_id"]
        summary = _trim_text(decision_payload.get("summary"), limit=512) or f"接口变更提案「{title}」需要你拍板决定。"
        next_action = _trim_text(decision_payload.get("next_action"), limit=512) or "查看接口变更提案详情并决定批准或驳回。"
        return "needs_attention", TaskAttention(
            kind="human_decision",
            code="interface_proposal_escalated",
            summary=summary,
            next_action=next_action,
        )

    active_roles = inputs.active_roles
    run_attention = _attention_from_run(inputs.latest_runs, work_items)
    pending = inputs.pending_autopilot_actions
    human_test_rework = inputs.has_human_test_rework_job
    autopilot_attention = None
    if not pending and not human_test_rework:
        latest_run_at = inputs.latest_runs[0]["created_at"] if inputs.latest_runs else None
        progress = (latest_run_at, inputs.latest_merge_at, inputs.latest_check_at)
        latest_progress_at = max((ts for ts in progress if ts is not None), default=None)
        autopilot_attention = _evaluate_autopilot_attention(inputs.latest_finished_job, latest_progress_at)

    merge_entry = inputs.latest_merge_entry
    composition = inputs.composition
    if merge_entry is not None:
        return _merge_stage(
            merge_entry,
            inputs.latest_final_check,
            work_items,
            inputs.blockers,
            composition,
            merge_entry.state == "merged" and inputs.has_active_human_test,
            active_roles=active_roles,
            run_attention=run_attention,
            has_unknown_dev_op=(merge_entry.state == "awaiting_evidence" and inputs.has_unknown_dev_op),
            has_unknown_merge_op=inputs.has_unknown_merge_op,
            pending_rework_autopilot=human_test_rework or bool(
                pending & {"task.resume_progress", "task.after_agent_run", "task.after_composition"}
            ),
            pending_merge_autopilot="task.after_merge_prepared" in pending,
            pending_check_autopilot="task.after_final_check" in pending,
            pending_completion_autopilot=bool(pending & {"task.after_merge_applied", "task.after_human_test"}),
            autopilot_attention=autopilot_attention,
        )

    if composition is not None:
        if composition.state == "queued":
            return "composing", None
        if composition.state == "blocked":
            if active_roles:
                return ("planning" if "coordinator" in active_roles else "developing"), None
            if pending & {"task.after_composition", "task.after_agent_run"}:
                return "composing", None
            if autopilot_attention is not None and autopilot_attention.kind == "rework_limit":
                return "needs_attention", autopilot_attention
            if run_attention is not None:
                return "needs_attention", run_attention
            path_hint = f"（冲突文件：{composition.conflict_path}）" if composition.conflict_path else ""
            return "needs_attention", TaskAttention(
                kind="merge_conflict",
                code=composition.code,
                summary=f"多工作项候选组合时发现冲突或输入不一致{path_hint}，已暂停自动推进。",
                next_action="查看冲突路径并处理返工或调整候选后重新组合。",
            )

    item_attention = _work_item_attention(work_items)
    if item_attention is not None:
        return "needs_attention", item_attention

    if active_roles:
        return ("planning" if "coordinator" in active_roles else "developing"), None
    if run_attention is not None:
        return "needs_attention", run_attention
    if autopilot_attention is not None:
        return "needs_attention", autopilot_attention

    if not work_items or all(item.state == "pending" for item in work_items):
        attention = _initial_permission_attention_from_reason(inputs.initial_permission_denied_reason)
        if attention is not None:
            return "needs_attention", attention
        return "starting", None

    assigned = [item for item in work_items if item.assignment is not None]
    if task.get("collaboration_mode") == "multi" and not assigned:
        return "planning", None
    integration_item = next((item for item in assigned if item.assignment.key == "integration"), None)
    if integration_item is not None and integration_item.state not in {"submitted", "accepted"}:
        dev_items = [
            item for item in assigned
            if item.assignment.key != "integration" and not item.assignment.transferred_to
        ]
        if dev_items and all(item.state in {"submitted", "accepted"} for item in dev_items):
            return "composing", None
    return "developing", None


def derive_task_stage(
    connection: Connection,
    task: Mapping[str, Any],
    work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker],
    composition: CompositionView | None,
) -> tuple[TaskStage, TaskAttention | None]:
    return evaluate_task_stage(
        load_task_stage_inputs(connection, task, work_items, blockers, composition)
    )
