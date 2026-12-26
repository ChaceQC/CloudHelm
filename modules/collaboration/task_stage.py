"""Derive user-facing Task stage and readable attention hints from current database facts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.engine import Connection

from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.autopilot import has_active_handoff
from modules.collaboration.tables import task_wait_conditions
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations, releases
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_tables import merge_queue
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.results import TaskAttention, TaskBlocker, TaskStage, WorkItemView

_BUDGET_CODES = frozenset({
    "agent_budget_exceeded",
    "agent_budget_unknown_blocked",
    "agent_request_limit_reached",
    "model_budget_exhausted",
    "agent_budget_currency_unsupported",
    "model_pricing_unavailable",
})
_MODEL_CONFIG_CODES = frozenset({
    "agent_model_configuration_not_configured",
    "agent_model_configuration_disabled",
    "agent_model_configuration_not_found",
    "agent_model_configuration_unsupported",
    "agent_model_secret_unavailable",
})
_PERMISSION_STOP_CODES = frozenset({
    "permission_denied",
    "permission_revision_changed",
    "identity_not_current",
})
_MANUAL_RUN_CODES = frozenset({
    "agent_no_progress",
    "agent_wait_cycle",
    "agent_result_requires_review",
    "work_plan_too_large",
    "agent_history_limit",
})
_CONTINUE_RUN_CODES = frozenset({
    "agent_candidate_ready",
    "agent_plan_ready",
    "agent_continue_required",
    "turn_limit_reached",
    "agent_run_deadline_exceeded",
    "agent_workspace_preparing",
    "agent_reply_waiting",
    "agent_operation_waiting",
    "agent_diagnosis_ready",
    "agent_verification_report_ready",
    "agent_review_feedback_ready",
    "agent_rework_suggested",
    "agent_turn_committed",
})


def _trim_text(value: str | None, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _latest_merge_entry(connection: Connection, task_id: str) -> MergeQueueEntry | None:
    payload = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state != "withdrawn",
    ).order_by(merge_queue.c.position.desc()).limit(1))
    return MergeQueueEntry.model_validate(payload) if payload is not None else None


def _latest_checks(
    connection: Connection, project_id: str, task_id: str,
) -> tuple[ProductCheck | None, ReleaseValidationRecord | None, datetime | None]:
    rows = connection.execute(select(event_log.c.payload, event_log.c.created_at).where(
        event_log.c.project_id == project_id,
        event_log.c.aggregate_kind == "product_check",
        event_log.c.payload["task_id"].astext == task_id,
    ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(16)).all()
    latest_final: ProductCheck | None = None
    for payload, _ in rows:
        check = ProductCheck.model_validate(payload)
        if isinstance(check.request, FinalCheckRequest):
            latest_final = check
            break

    val_row = connection.execute(select(
        release_validations.c.value_json,
        release_validations.c.updated_at,
    ).where(
        release_validations.c.project_id == project_id,
        release_validations.c.task_id == task_id,
    ).order_by(
        release_validations.c.created_at.desc(),
        release_validations.c.operation_id.desc(),
    ).limit(1)).mappings().one_or_none()
    latest_validation = (
        ReleaseValidationRecord.model_validate(val_row["value_json"])
        if val_row is not None else None
    )
    timestamps = [ts for ts in (rows[0].created_at if rows else None, val_row["updated_at"] if val_row else None) if ts is not None]
    return latest_final, latest_validation, max(timestamps) if timestamps else None


_PIPELINE_WAIT_BLOCK_REASONS = frozenset({
    "work_item_dependencies_pending",
    "work_item_integration_pending",
})
_UNKNOWN_SUFFIXES = ("_unknown", "_unconfirmed", "_reconciliation_required", "_requires_reconciliation")
_MERGE_UNKNOWN_EVENTS = ("integration.apply_unknown", "integration.prepare_unknown")


def _has_unknown_merge_operation(connection: Connection, entry: MergeQueueEntry) -> bool:
    if entry.state not in {"applying", "preparing"}:
        return False
    expected_event = "integration.apply_unknown" if entry.state == "applying" else "integration.prepare_unknown"
    latest = connection.execute(select(event_log.c.event_type, event_log.c.payload).where(
        event_log.c.project_id == entry.project_id,
        event_log.c.aggregate_kind == "integration",
        event_log.c.aggregate_id == entry.entry_id,
    ).order_by(
        event_log.c.created_at.desc(),
        event_log.c.aggregate_version.desc(),
        case((event_log.c.event_type.in_(_MERGE_UNKNOWN_EVENTS), 1), else_=0).desc(),
    ).limit(1)).mappings().one_or_none()
    return (
        latest is not None
        and latest["event_type"] == expected_event
        and isinstance(latest["payload"], dict)
        and latest["payload"].get("attempt_id") == entry.attempt_id
    )


def _has_unknown_dev_operation(connection: Connection, task_id: str) -> bool:
    return connection.scalar(select(dev_operations.c.operation_id).where(
        dev_operations.c.task_id == task_id,
        dev_operations.c.operation_state == "unknown",
    ).limit(1)) is not None


def _pending_autopilot(
    connection: Connection, task: Mapping[str, Any],
) -> tuple[set[str], bool]:
    actions: set[str] = set()
    human_test_rework = False
    for action, key in connection.execute(select(autopilot_jobs.c.action, autopilot_jobs.c.dedupe_key).where(
        autopilot_jobs.c.subject_kind == "task",
        autopilot_jobs.c.subject_id == task["task_id"],
        autopilot_jobs.c.state.in_(("queued", "running")),
        autopilot_jobs.c.expected_control_revision == task["control_revision"],
        autopilot_jobs.c.expected_input_validity_revision == task["input_validity_revision"],
    )):
        if action == "task.after_human_test" and key.startswith("auto-human-test-rework-"):
            human_test_rework = True
        else:
            actions.add(action)
    return actions, human_test_rework


def _work_item_attention(work_items: Sequence[WorkItemView]) -> TaskAttention | None:
    if any(item.state == "blocked" and item.blocked_reason == "rework_needs_decision" for item in work_items):
        return TaskAttention(
            kind="rework_limit", code="rework_needs_decision",
            summary="自动返工已达到次数上限，需要你决定后续方案。",
            next_action="查看返工问题明细，决定补充指导、接管修改或调整方案。",
        )
    for item in work_items:
        if item.state == "blocked":
            if item.blocked_reason in _PIPELINE_WAIT_BLOCK_REASONS:
                continue
            return TaskAttention(
                kind="blocked", code=item.blocked_reason or "work_item_blocked",
                summary="有工作项处于阻塞状态，后台已暂停继续推进。",
                next_action="查看阻塞原因并处理后继续。",
            )
        if item.state == "failed":
            return TaskAttention(
                kind="failed", code=item.blocked_reason or "work_item_failed",
                summary="有工作项执行失败，自动流程已停下。",
                next_action="查看失败详情后决定重试或人工接管。",
            )
    return None


def _has_active_human_test(connection: Connection, task_id: str) -> bool:
    return connection.scalar(select(human_test_sessions.c.session_id).where(
        human_test_sessions.c.task_id == task_id,
        human_test_sessions.c.state.in_(("preparing", "awaiting_human", "testing")),
    ).limit(1)) is not None


def _agent_activity(connection: Connection, task_id: str) -> tuple[set[str], list[Mapping[str, Any]]]:
    active_rows = connection.execute(select(
        agent_runs.c.start_json["policy"]["role"].astext.label("role"),
    ).join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id).where(
        agent_sessions.c.task_id == task_id,
        agent_sessions.c.deleted_at.is_(None),
        agent_runs.c.state.in_(("queued", "running")),
    )).mappings().all()
    active_roles = {row["role"] for row in active_rows if row["role"]}
    recent_rows = connection.execute(select(
        agent_runs.c.session_id,
        agent_runs.c.state,
        agent_runs.c.created_at,
        agent_runs.c.start_json["policy"]["role"].astext.label("role"),
        agent_runs.c.start_json["context"]["work_item_id"].astext.label("work_item_id"),
        agent_runs.c.result_json,
    ).join(agent_sessions, agent_sessions.c.session_id == agent_runs.c.session_id).where(
        agent_sessions.c.task_id == task_id,
        agent_sessions.c.deleted_at.is_(None),
    ).order_by(agent_runs.c.created_at.desc()).limit(16)).mappings().all()
    latest_by_session: list[Mapping[str, Any]] = []
    seen_sessions: set[str] = set()
    for row in recent_rows:
        if row["session_id"] not in seen_sessions:
            seen_sessions.add(row["session_id"])
            latest_by_session.append(row)
    return active_roles, latest_by_session


def _attention_from_run(
    latest_runs: Sequence[Mapping[str, Any]],
    work_items: Sequence[WorkItemView],
) -> TaskAttention | None:
    by_item = {item.work_item_id: item for item in work_items}
    has_work_plan = any(item.assignment is not None for item in work_items)
    for row in latest_runs:
        if row["state"] in {"queued", "running"}:
            continue
        item = by_item.get(row["work_item_id"])
        if item is not None and item.state in {"submitted", "accepted"} and row["role"] == "developer":
            continue
        if row["role"] == "coordinator" and has_work_plan:
            continue
        result = row["result_json"] if isinstance(row["result_json"], dict) else {}
        turn = result.get("turn") if isinstance(result.get("turn"), dict) else {}
        handoff = result.get("handoff") if isinstance(result.get("handoff"), dict) else {}
        reason = turn.get("reason_code") or handoff.get("reason")
        if reason in _CONTINUE_RUN_CODES and row["state"] == "succeeded":
            continue
        if reason == "agent_human_decision_required":
            summary = _trim_text(handoff.get("summary"), limit=512) or "需求存在歧义或待确认事项，需要你决定后再继续。"
            next_action = _trim_text(handoff.get("next_action"), limit=512) or "查看协调说明并回复确认方案。"
            return TaskAttention(kind="human_decision", code=reason, summary=summary, next_action=next_action)
        if reason in _BUDGET_CODES:
            return TaskAttention(
                kind="budget_exhausted", code=reason,
                summary="任务预算或模型请求次数已达到上限，后台已停止继续调用模型。",
                next_action="核对当前费用与产出后，按需调整预算或接管继续处理。",
            )
        if isinstance(reason, str) and reason.endswith(("_unknown", "_unconfirmed", "_reconciliation_required")):
            return TaskAttention(
                kind="operation_unknown", code=reason,
                summary="有外部执行操作的结果尚未确认，后台已暂停自动推进。",
                next_action="请到操作核对中查询原操作结果，确认后再继续。",
            )
        if reason in _MANUAL_RUN_CODES or row["state"] == "failed":
            code = reason if isinstance(reason, str) else "agent_turn_failed"
            summary = _trim_text(handoff.get("summary")) or "后台开发会话已暂停，需要你介入确认。"
            next_action = _trim_text(handoff.get("next_action")) or "查看执行明细定位原因后决定继续或接管修改。"
            return TaskAttention(kind="blocked", code=code, summary=summary, next_action=next_action)
    return None


def _attention_from_autopilot(
    connection: Connection,
    task: Mapping[str, Any],
    latest_run_at: datetime | None,
    latest_check_at: datetime | None,
) -> TaskAttention | None:
    job = connection.execute(select(
        autopilot_jobs.c.state,
        autopilot_jobs.c.reason_code,
        autopilot_jobs.c.finished_at,
    ).where(
        autopilot_jobs.c.subject_kind == "task",
        autopilot_jobs.c.subject_id == task["task_id"],
        autopilot_jobs.c.finished_at.is_not(None),
        autopilot_jobs.c.expected_control_revision == task["control_revision"],
        autopilot_jobs.c.expected_input_validity_revision == task["input_validity_revision"],
    ).order_by(
        autopilot_jobs.c.finished_at.desc().nullslast(), autopilot_jobs.c.created_at.desc(),
    ).limit(1)).mappings().one_or_none()
    if job is None or job["state"] in {"ready", "completed"}:
        return None
    reason = job["reason_code"] or ""
    if job["state"] == "waiting_external" and not reason.endswith(_UNKNOWN_SUFFIXES):
        return None
    # 合并队列只存入队时间，后续的准备、核对和合入时间以对应事件为准。
    latest_merge_at = connection.scalar(
        select(func.greatest(func.max(merge_queue.c.created_at), func.max(event_log.c.created_at)))
        .select_from(merge_queue.outerjoin(event_log, and_(
            event_log.c.project_id == task["project_id"],
            event_log.c.aggregate_kind == "integration",
            event_log.c.aggregate_id == merge_queue.c.entry_id,
            event_log.c.event_type != "integration.withdrawn",
        )))
        .where(merge_queue.c.task_id == task["task_id"], merge_queue.c.state != "withdrawn")
    )
    progress = (latest_run_at, latest_merge_at, latest_check_at)
    latest_progress_at = max((ts for ts in progress if ts is not None), default=None)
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


def _completed_stage(
    connection: Connection,
    task: Mapping[str, Any],
    release_validation: ReleaseValidationRecord | None,
) -> tuple[TaskStage, TaskAttention | None]:
    has_release = connection.scalar(select(releases.c.release_id).where(
        releases.c.project_id == task["project_id"],
        releases.c.task_id == task["task_id"],
        releases.c.revoked_at.is_(None),
    ).limit(1)) is not None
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
    pending, _ = _pending_autopilot(connection, task)
    if pending & {"task.after_completed", "task.after_release_check"}:
        return "preparing_release", None
    delivery_id = connection.scalar(select(project_deliveries.c.delivery_id).where(
        project_deliveries.c.project_id == task["project_id"],
        project_deliveries.c.task_id == task["task_id"],
    ))
    if delivery_id is not None:
        pending_delivery = connection.scalar(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.subject_kind == "delivery",
            autopilot_jobs.c.subject_id == delivery_id,
            autopilot_jobs.c.state.in_(("queued", "running")),
            autopilot_jobs.c.action.in_(("delivery.after_release_validation", "delivery.after_build")),
        ).limit(1))
        if pending_delivery is not None:
            return "preparing_release", None
    latest_release_job = connection.execute(select(
        autopilot_jobs.c.state,
        autopilot_jobs.c.reason_code,
    ).where(
        autopilot_jobs.c.subject_kind == "task",
        autopilot_jobs.c.subject_id == task["task_id"],
        autopilot_jobs.c.action.in_(("task.after_completed", "task.after_release_check")),
        autopilot_jobs.c.finished_at.is_not(None),
        autopilot_jobs.c.expected_control_revision == task["control_revision"],
    ).order_by(autopilot_jobs.c.finished_at.desc().nullslast(), autopilot_jobs.c.created_at.desc()).limit(1)).mappings().one_or_none()
    if latest_release_job is None and delivery_id is not None:
        latest_release_job = connection.execute(select(
            autopilot_jobs.c.state,
            autopilot_jobs.c.reason_code,
        ).where(
            autopilot_jobs.c.subject_kind == "delivery",
            autopilot_jobs.c.subject_id == delivery_id,
            autopilot_jobs.c.action.in_(("delivery.after_release_validation", "delivery.after_build")),
            autopilot_jobs.c.finished_at.is_not(None),
        ).order_by(autopilot_jobs.c.finished_at.desc().nullslast(), autopilot_jobs.c.created_at.desc()).limit(1)).mappings().one_or_none()
    if latest_release_job is not None:
        reason = latest_release_job["reason_code"] or ""
        if latest_release_job["state"] == "failed":
            return "needs_attention", TaskAttention(
                kind="blocked", code=reason or "release_autopilot_failed",
                summary="任务已完成，但自动打包 Release 步骤执行失败。",
                next_action="查看发布验证与构建记录，确认原因后重试创建 Release。",
            )
        if latest_release_job["state"] == "waiting_user":
            return "needs_attention", TaskAttention(
                kind="blocked", code=reason or "release_action_required",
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
    work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker],
    composition: CompositionView | None,
    has_active_human_test: bool,
    *,
    active_roles: set[str],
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
        # 复测结论也是解决返工项的条件。先告诉测试人员该测哪一轮。
        if all_required_delivered and (
            has_active_human_test or blocker_codes & {
                "human_test_required", "human_conclusion_missing", "human_test_gate_unresolved",
                "human_test_not_current", "human_skip_not_authorized_by_policy",
            } or autopilot_attention and autopilot_attention.code == "human_test_required"
        ):
            return "needs_attention", TaskAttention(
                kind="human_test", code="human_test_required",
                summary="代码已合入，等待人工复测。" if "rework_unresolved" in blocker_codes else "代码已合入，等待人工测试。",
                next_action="请测试人员在「验收与测试」检查本次合入的版本并提交结论。",
            )
        if "rework_unresolved" in blocker_codes or not all_required_delivered:
            if autopilot_attention is not None:
                return "needs_attention", autopilot_attention
            if "rework_unresolved" in blocker_codes:
                return "needs_attention", TaskAttention(
                    kind="blocked", code="rework_unresolved",
                    summary="代码已合入目标分支，但仍有未解决的阻塞返工项，暂不能完成任务。",
                    next_action="查看并处理未解决的返工项后再完成任务。",
                )
            return "developing", None

        if pending_completion_autopilot:
            return "completing", None
        environment = next((item for item in blockers if item.environment_id), None)
        if environment:
            return "needs_attention", TaskAttention(
                kind="operation_unknown", code=environment.code,
                summary=f"环境 {environment.environment_id} 仍在使用或等待清理，暂不能完成任务。",
                next_action="停止仍在使用的预览，等待代理确认断开和执行器回收实例。",
            )
        if "writes_unsettled" in blocker_codes:
            return "needs_attention", TaskAttention(
                kind="operation_unknown", code="writes_unsettled",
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
            kind="merge_conflict", code="merge_conflict",
            summary="合并队列检测到代码冲突，无法自动合入目标分支。",
            next_action="查看冲突文件并处理返工，或在工作区解决冲突后重新提交候选。",
        )
    if entry.state in {"applying", "preparing"}:
        if has_unknown_merge_op:
            return "needs_attention", TaskAttention(
                kind="operation_unknown", code="merge_operation_unknown",
                summary="合并队列执行结果尚未确认，后台已停止自动推进。",
                next_action="请到合并队列核对原操作结果，确认后再决定下一步。",
            )
        return "merging", None
    if entry.state == "awaiting_evidence":
        if has_unknown_dev_op:
            return "needs_attention", TaskAttention(
                kind="operation_unknown", code="workspace_development_operation_unknown",
                summary="开发环境销毁或控制操作结果尚未确认，已暂停自动验收。",
                next_action="请到操作核对中确认开发环境状态后再继续。",
            )
        if final_check is not None and final_check.subject_id == entry.attempt_id:
            if final_check.state == "unknown":
                return "needs_attention", TaskAttention(
                    kind="operation_unknown", code=final_check.reason_code or "verification_unknown",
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


def initial_permission_attention(connection: Connection, task: Mapping[str, Any]) -> TaskAttention | None:
    if task["state"] != "active":
        return None
    reason = connection.scalar(select(event_log.c.payload["reason"].astext).where(
        event_log.c.project_id == task["project_id"], event_log.c.aggregate_kind == "task",
        event_log.c.aggregate_id == task["task_id"], event_log.c.aggregate_version == task["version"],
        event_log.c.event_type == "task.initial_permission_denied",
    ))
    if reason is None:
        return None
    return TaskAttention(
        kind="blocked", code=reason,
        summary="发起人的账号已停用，任务未能启动。" if reason == "identity_not_current"
        else "发起人已没有启动任务的权限。",
        next_action="请有权限的项目成员先暂停任务，再恢复任务。",
    )


def derive_task_stage(
    connection: Connection,
    task: Mapping[str, Any],
    work_items: Sequence[WorkItemView],
    blockers: Sequence[TaskBlocker],
    composition: CompositionView | None,
) -> tuple[TaskStage, TaskAttention | None]:
    state = task["state"]
    if state == "cancelled":
        return "done", None
    if state == "failed":
        return "needs_attention", TaskAttention(
            kind="failed", code="task_failed",
            summary="任务执行失败，自动流程已停止。",
            next_action="查看执行明细定位原因后重新发起或清理任务。",
        )
    if task["cancel_requested_at"] is not None:
        return "needs_attention", TaskAttention(
            kind="cancelling", code="cancellation_in_progress",
            summary="已收到取消请求，正在等待后台核对原有操作全部停止。",
            next_action="稍候自动完成取消；若长时间未结束，可在操作核对中查看阻塞项。",
        )
    final_check, release_check, latest_check_at = _latest_checks(connection, task["project_id"], task["task_id"])
    if state == "completed":
        return _completed_stage(connection, task, release_check)
    if state == "paused":
        return "needs_attention", TaskAttention(
            kind="paused", code="task_paused",
            summary="任务已暂停，后台不会继续派发新的自动步骤。",
            next_action="确认无误后点击恢复任务，继续自动推进。",
        )
    if task["input_status"] != "valid":
        return "needs_attention", TaskAttention(
            kind="input_review", code="input_not_current",
            summary="任务输入已变更或尚未确认有效，自动流程已暂停。",
            next_action="核对并确认最新任务输入后再继续推进。",
        )
    if has_active_handoff(connection, task["task_id"]):
        return "needs_attention", TaskAttention(
            kind="human_handoff", code="workspace_handoff_active",
            summary="当前工作区已由人工接管，自动推进已暂停等待交还。",
            next_action="完成本地修改后交还工作区并确认输入，后台将继续推进。",
        )
    if state == "waiting_input":
        return "needs_attention", TaskAttention(
            kind="human_decision", code="task_waiting_input",
            summary="任务正在等待你补充信息或拍板确认。",
            next_action="查看待办说明并提交决定。",
        )
    if state == "draft":
        return "starting", None

    wait = task_wait_conditions.c
    reason = connection.scalar(select(wait.resume_blocked_reason).where(
        wait.task_id == task["task_id"], wait.state == "waiting", wait.resume_blocked_reason.is_not(None),
    ).order_by(wait.wait_condition_id).limit(1))
    if reason:
        action = "请在「开发与会话」查看原因，处理后暂停再恢复任务。"
        if reason in _BUDGET_CODES:
            action = "请核对本轮用量、任务预算和模型定价。"
        elif reason in _MODEL_CONFIG_CODES:
            action = "请在「模型配置」检查原会话使用的模型，修复后暂停再恢复任务。"
        elif reason in _PERMISSION_STOP_CODES:
            action = "请管理员核对原发起人的账号和成员权限，修复后暂停再恢复任务。"
        return "needs_attention", TaskAttention(
            kind="budget_exhausted" if reason in _BUDGET_CODES else "blocked", code=reason,
            summary="已收到操作结果，原会话暂时无法继续。", next_action=action,
        )

    active_roles, latest_runs = _agent_activity(connection, task["task_id"])
    run_attention = _attention_from_run(latest_runs, work_items)
    pending, human_test_rework = _pending_autopilot(connection, task)
    autopilot_attention = None
    if not pending and not human_test_rework:
        latest_run_at = latest_runs[0]["created_at"] if latest_runs else None
        autopilot_attention = _attention_from_autopilot(connection, task, latest_run_at, latest_check_at)

    merge_entry = _latest_merge_entry(connection, task["task_id"])
    if merge_entry is not None:
        return _merge_stage(
            merge_entry, final_check, work_items, blockers, composition,
            merge_entry.state == "merged" and _has_active_human_test(connection, task["task_id"]),
            active_roles=active_roles,
            run_attention=run_attention,
            has_unknown_dev_op=(
                merge_entry.state == "awaiting_evidence" and _has_unknown_dev_operation(connection, task["task_id"])
            ),
            has_unknown_merge_op=_has_unknown_merge_operation(connection, merge_entry),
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
                kind="merge_conflict", code=composition.code,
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
        attention = initial_permission_attention(connection, task)
        if attention is not None:
            return "needs_attention", attention
        return "starting", None
    assigned = [item for item in work_items if item.assignment is not None]
    if task.get("collaboration_mode") == "multi" and not assigned:
        return "planning", None
    integration_item = next((item for item in assigned if item.assignment.key == "integration"), None)
    if integration_item is not None and integration_item.state not in {"submitted", "accepted"}:
        dev_items = [item for item in assigned if item.assignment.key != "integration" and not item.assignment.transferred_to]
        if dev_items and all(item.state in {"submitted", "accepted"} for item in dev_items):
            return "composing", None
    return "developing", None
