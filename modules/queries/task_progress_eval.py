"""纯内存任务进度判定逻辑与错误、等待原因分类表。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from modules.queries.project_operation_support import format_release_validation_reason
from packages.contracts.integration.composition import CompositionView
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.integration.product_checks import ProductCheck
from packages.contracts.releases.validations import ReleaseValidationRecord
from packages.contracts.tasks.results import TaskAttention, TaskBlocker, TaskStage

BUDGET_REASON_CODES = frozenset({
    "agent_budget_exceeded", "agent_budget_unknown_blocked", "agent_request_limit_reached",
    "model_budget_exhausted", "agent_budget_currency_unsupported", "model_pricing_unavailable",
})
MODEL_CONFIG_REASON_CODES = frozenset({
    "agent_model_configuration_not_configured", "agent_model_configuration_disabled",
    "agent_model_configuration_not_found", "agent_model_configuration_unsupported",
    "agent_model_secret_unavailable",
})
PERMISSION_STOP_REASON_CODES = frozenset({
    "permission_denied", "permission_revision_changed", "identity_not_current",
})
HUMAN_DECISION_REASON_CODES = frozenset({"agent_human_decision_required"})
MANUAL_RUN_REASON_CODES = frozenset({
    "agent_no_progress", "agent_wait_cycle", "agent_result_requires_review",
    "agent_history_limit",
})
CONTINUE_RUN_CODES = frozenset({
    "agent_candidate_ready",
    "agent_continue_required", "turn_limit_reached", "agent_run_deadline_exceeded",
    "agent_workspace_preparing", "agent_reply_waiting", "agent_operation_waiting",
    "agent_diagnosis_ready", "agent_verification_report_ready", "agent_review_feedback_ready",
    "agent_turn_committed",
})
UNKNOWN_REASON_SUFFIXES = (
    "_unknown", "_unconfirmed", "_reconciliation_required", "_requires_reconciliation",
)
MERGE_UNKNOWN_EVENTS = ("integration.apply_unknown", "integration.prepare_unknown")

_PIPELINE_WAIT_BLOCK_REASONS = frozenset({"work_item_dependencies_pending", "work_item_integration_pending"})
_HUMAN_TEST_BLOCKER_CODES = frozenset({
    "human_test_required", "human_conclusion_missing", "human_test_gate_unresolved",
    "human_test_not_current", "human_skip_not_authorized_by_policy", "human_conclusion_not_authorized",
})
_DEVELOPMENT_ACTIVE_ROLES = frozenset({"developer", "subagent_write", "subagent_readonly"})
_SUBAGENT_ROLES = frozenset({"subagent_write", "subagent_readonly"})
_SUBMITTED_DEV_ATTENTION_CATEGORIES = frozenset({
    "failed", "budget_exhausted", "operation_unknown", "manual_attention",
})

_JOB_REASON_ATTENTION: dict[str, tuple[str, str, str]] = {
    "auto_continue_limit_reached": (
        "blocked",
        "开发会话已达到自动续跑轮次上限，后台已停止继续推进。",
        "查看当前改动与执行记录，按需手动继续会话、调高续跑上限或接管修改。",
    ),
    "auto_rework_limit_reached": (
        "rework_limit",
        "自动返工已达到次数上限，后台已停止继续尝试。",
        "查看最近的冲突或验收失败明细，补充指导、调高返工上限或接管修改。",
    ),
    "verification_product_source_required": (
        "blocked",
        "当前发起人与项目验收资产登记人不一致，未能自动启动正式验收。",
        "由具备项目管理与验收权限的成员发起正式验收。",
    ),
    "auto_rework_target_unavailable": (
        "blocked",
        "自动返工前置条件未满足，后台已暂停继续推进。",
        "核对开发会话和合并队列状态后，手动决定后续处理。",
    ),
    "merge_withdraw_failed": (
        "blocked",
        "自动返工前置条件未满足，后台已暂停继续推进。",
        "核对开发会话和合并队列状态后，手动决定后续处理。",
    ),
    "candidate_kept_for_review": (
        "human_decision",
        "代码候选已冻结就绪，按当前流程策略未自动加入合并队列。",
        "查看代码改动后可继续对话调整、手动加入合并队列或直接确认完成任务。",
    ),
}

_STATE_PRECONDITION_ATTENTION: dict[str, tuple[str, str, str, str]] = {
    "failed": ("failed", "task_failed", "任务执行失败，自动流程已停止。", "查看执行明细定位原因后重新发起或清理任务。"),
    "paused": ("paused", "task_paused", "任务已暂停，后台不会继续派发新的自动步骤。", "确认无误后点击恢复任务，继续自动推进。"),
    "waiting_input": ("human_decision", "task_waiting_input", "任务正在等待你补充信息或拍板确认。", "查看待办说明并提交决定。"),
}

_FINAL_CHECK_FAILURE_MESSAGES: dict[str, tuple[str, str]] = {
    "project_descriptor_required": (
        "仓库根目录缺少 cloudhelm.project.json，无法解析镜像构建与验收配置（project_descriptor_required）。",
        "在仓库根目录补充 cloudhelm.project.json、compose.yaml 和对应 Dockerfile（也可先在代码源运行 AI 部署分析生成），提交新候选后再重新验收。",
    ),
    "workspace_project_descriptor_invalid": (
        "cloudhelm.project.json 格式或字段校验未通过，无法继续构建（workspace_project_descriptor_invalid）。",
        "核对 cloudhelm.project.json 的 schema_revision、services、compose_path 等字段，修正后重新提交候选。",
    ),
    "build_dockerfile_missing": (
        "compose.yaml 声明的 Dockerfile 不存在，无法构建镜像（build_dockerfile_missing）。",
        "补齐缺失的 Dockerfile 或修正 compose.yaml 中的 build.context / dockerfile 路径后重新提交候选。",
    ),
    "final_build_failed": (
        "合并前镜像构建失败（final_build_failed），无法完成正式验收。",
        "打开对应构建操作查看失败日志，修复代码、依赖或 Dockerfile 后重新提交候选。",
    ),
}


@dataclass(frozen=True, slots=True)
class TaskStageInputs:
    """纯内存推导任务进度与待处理提示所需的全部只读数据。"""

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
    latest_release_validation_summary: str | None = None
    latest_check_at: datetime | None = None
    has_active_human_test: bool = False
    has_unknown_dev_op: bool = False
    has_unknown_merge_op: bool = False
    initial_permission_denied_reason: str | None = None
    has_release: bool = False
    has_pending_delivery_release_job: bool = False
    latest_release_job: Mapping[str, Any] | None = None
    has_waiting_input_main_session: bool = False
    superseded_by_newer_release: bool = False


def _trim_text(value: str | None, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def extract_run_reason(result_json: Mapping[str, Any] | Any) -> tuple[str | None, Mapping[str, Any]]:
    """统一读取单轮运行的终止原因码，缺失时回退到 handoff.reason。"""
    result = result_json if isinstance(result_json, Mapping) else {}
    turn = result.get("turn") if isinstance(result.get("turn"), Mapping) else {}
    handoff = result.get("handoff") if isinstance(result.get("handoff"), Mapping) else {}
    raw_reason = turn.get("reason_code") or handoff.get("reason")
    return (raw_reason if isinstance(raw_reason, str) and raw_reason else None), handoff


def classify_agent_run_outcome(
    state: str | None, result_json: Mapping[str, Any] | Any = None, *, reason: str | None = None,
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
    for key in ("state", "stage", "revoked_at", "revoked_reason", "created_at", "updated_at", "finished_at"):
        if key in row:
            value = row[key]
            payload[key] = value.astimezone(UTC) if isinstance(value, datetime) else value
    return ReleaseValidationRecord.model_validate(payload)


def initial_permission_attention_from_reason(reason: str | None) -> TaskAttention | None:
    if reason is None:
        return None
    summary = "发起人的账号已停用，任务未能启动。" if reason == "identity_not_current" else "发起人已没有启动任务的权限。"
    return TaskAttention(kind="blocked", code=reason, summary=summary, next_action="请有权限的项目成员先暂停任务，再恢复任务。")


def _work_item_attention(work_items: Sequence[Any]) -> TaskAttention | None:
    required_items = [item for item in work_items if item.required]
    if any(item.state == "blocked" and item.blocked_reason == "rework_needs_decision" for item in required_items):
        return TaskAttention(
            kind="rework_limit", code="rework_needs_decision",
            summary="自动返工已达到次数上限，需要你决定后续方案。",
            next_action="查看返工问题明细，决定补充指导、接管修改或调整方案。",
        )
    for item in required_items:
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


def _attention_from_run(
    latest_runs: Sequence[Mapping[str, Any]],
    work_items: Sequence[Any],
    *,
    has_merge_entry: bool = False,
) -> TaskAttention | None:
    by_item = {item.work_item_id: item for item in work_items}
    seen_submitted_dev_items: set[str] = set()
    for row in latest_runs:
        item = by_item.get(row["work_item_id"])
        is_submitted_dev = item is not None and item.state == "submitted" and row["role"] == "developer"
        if is_submitted_dev:
            if row["work_item_id"] in seen_submitted_dev_items:
                continue
            seen_submitted_dev_items.add(row["work_item_id"])
        if row["state"] in {"queued", "running"}:
            continue
        if item is not None and row["role"] == "developer":
            if item.state == "accepted":
                continue
            if item.state == "submitted" and has_merge_entry:
                continue
        reason, handoff = extract_run_reason(row["result_json"])
        category, code = classify_agent_run_outcome(row["state"], row["result_json"], reason=reason)
        if category == "continue":
            continue
        if is_submitted_dev and row["state"] == "succeeded" and category not in _SUBMITTED_DEV_ATTENTION_CATEGORIES:
            continue
        if row["role"] in _SUBAGENT_ROLES:
            # 子 Agent 停在 waiting_input 或局部失败由主会话接管处理，只上报任务级预算或未知操作问题。
            if category == "budget_exhausted":
                return _attention("budget_exhausted", code or "agent_budget_exceeded", "任务预算或模型请求次数已达到上限，后台已停止继续调用模型。", "核对当前费用与产出后，按需调整预算或接管继续处理。")
            if category == "operation_unknown":
                return _attention("operation_unknown", code or "operation_unknown", "有外部执行操作的结果尚未确认，后台已暂停自动推进。", "请到操作核对中查询原操作结果，确认后再继续。")
            continue
        if category == "human_decision":
            return _attention(
                "human_decision", code or "agent_human_decision_required",
                _trim_text(handoff.get("summary"), limit=512) or "需求存在歧义或待确认事项，需要你决定后再继续。",
                _trim_text(handoff.get("next_action"), limit=512) or "查看会话说明并回复确认方案。",
            )
        if category == "budget_exhausted":
            return _attention("budget_exhausted", code or "agent_budget_exceeded", "任务预算或模型请求次数已达到上限，后台已停止继续调用模型。", "核对当前费用与产出后，按需调整预算或接管继续处理。")
        if category == "operation_unknown":
            return _attention("operation_unknown", code or "operation_unknown", "有外部执行操作的结果尚未确认，后台已暂停自动推进。", "请到操作核对中查询原操作结果，确认后再继续。")
        if category == "rework_suggested":
            return _attention(
                "blocked", code or "agent_rework_suggested",
                _trim_text(handoff.get("summary")) or "后台会话建议返工调整，需要你介入确认。",
                _trim_text(handoff.get("next_action")) or "查看执行明细并在开发会话中回复或接管修改。",
            )
        if category in {"manual_attention", "failed"}:
            return _attention(
                "blocked", code or "agent_turn_failed",
                _trim_text(handoff.get("summary")) or "后台开发会话已暂停，需要你介入确认。",
                _trim_text(handoff.get("next_action")) or "查看执行明细定位原因后决定继续或接管修改。",
            )
    return None


def _latest_developer_run_waiting_input(
    latest_runs: Sequence[Mapping[str, Any]],
    work_items: Sequence[Any],
) -> bool:
    by_item = {item.work_item_id: item for item in work_items}
    seen_items: set[str | None] = set()
    for row in latest_runs:
        if row.get("role") != "developer":
            continue
        work_item_id = row.get("work_item_id")
        if work_item_id in seen_items:
            continue
        seen_items.add(work_item_id)
        item = by_item.get(work_item_id)
        if item is not None and item.state in {"submitted", "accepted"}:
            continue
        if row.get("state") != "succeeded":
            continue
        reason, _ = extract_run_reason(row.get("result_json"))
        if reason == "agent_waiting_input":
            return True
    return False


def _attention(kind: str, code: str, summary: str, next_action: str) -> TaskAttention:
    return TaskAttention(kind=kind, code=code, summary=summary, next_action=next_action)


def _evaluate_job_attention(job: Mapping[str, Any] | None, latest_progress_at: datetime | None) -> TaskAttention | None:
    if job is None or job["state"] in {"ready", "completed"}:
        return None
    reason = job["reason_code"] or ""
    if job["state"] == "waiting_external" and not reason.endswith(UNKNOWN_REASON_SUFFIXES):
        return None
    if latest_progress_at is not None and job["finished_at"] is not None and latest_progress_at > job["finished_at"]:
        return None
    if reason in _JOB_REASON_ATTENTION:
        kind, summary, next_action = _JOB_REASON_ATTENTION[reason]
        return _attention(kind, reason, summary, next_action)
    if reason.endswith(UNKNOWN_REASON_SUFFIXES):
        return _attention("operation_unknown", reason, "有外部执行操作的结果尚未确认，后台已暂停自动推进。", "请到操作核对中查询原操作结果，确认后再继续。")
    if reason in BUDGET_REASON_CODES:
        return _attention("budget_exhausted", reason, "任务预算不足或当前模型计费配置不匹配，后台已停止继续调用模型。", "核对费用与模型定价后，调整预算或模型配置再继续。")
    if reason in MODEL_CONFIG_REASON_CODES:
        return _attention("blocked", reason, "项目未配置可用的默认模型，或模型密钥不可用，无法自动启动会话。", "在模型配置中启用默认模型并核对密钥后，再继续任务。")
    if reason in PERMISSION_STOP_REASON_CODES:
        return _attention("blocked", reason, "原发起人的权限已变更或不足，后台已停止自动推进。", "确认项目成员权限后，由有权限的成员继续操作。")
    if job["state"] == "failed":
        return _attention("blocked", reason or "autopilot_execution_failed", "后台自动推进步骤执行失败，已暂停继续调度。", "查看执行明细定位原因后决定重试或接管处理。")
    if job["state"] == "waiting_user":
        if reason == "agent_waiting_input":
            return None
        return _attention("blocked", reason or "task_action_required", "任务正在等待你处理。", "查看当前工作项和最近的执行记录，处理待办后继续。")
    return None


def _evaluate_completed_progress(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None]:
    if inputs.has_release:
        return "done", None
    rv = inputs.latest_release_validation
    if rv is not None:
        if rv.state == "queued" or (rv.state == "running" and rv.stage != "cleanup"):
            return "preparing_release", None
        if rv.state == "running" and rv.stage == "cleanup":
            return "needs_attention", _attention(
                "operation_unknown", rv.reason_code or "release_validation_cleanup_unconfirmed",
                "发布前运行验证清理结果尚未确认，已停止自动打包 Release。",
                "请核对原验证操作结果，确认无残留后再决定是否重跑发布验证。",
            )
    if (inputs.pending_autopilot_actions & {"task.after_completed", "task.after_release_check"}) or inputs.has_pending_delivery_release_job:
        return "preparing_release", None
    if rv is not None:
        if rv.state == "failed":
            if inputs.superseded_by_newer_release:
                return "done", None
            raw_reason = (
                _trim_text(inputs.latest_release_validation_summary, limit=360)
                or format_release_validation_reason(rv.reason_code)
            )
            reason_text = raw_reason.rstrip("。.") or raw_reason
            summary_text = (
                _trim_text(f"发布前运行验证未通过（{reason_text}），未能自动生成 Release。", limit=512)
                or "发布前运行验证未通过，未能自动生成 Release。"
            )
            return "needs_attention", _attention(
                "blocked",
                rv.reason_code or "release_validation_failed",
                summary_text,
                "点击「查看验证失败原因」查看具体步骤与容器日志，修复后重新发起发布验证。",
            )
        if rv.state == "revoked":
            if inputs.superseded_by_newer_release:
                return "done", None
            return "needs_attention", _attention(
                "blocked", rv.revoked_reason or "release_validation_revoked",
                "发布前运行验证已被撤销，需要重新验证后才能创建 Release。", "核对最新构建与验收依据后重新发起发布验证。",
            )
    job = inputs.latest_release_job
    if job is not None:
        reason = job["reason_code"] or ""
        if job["state"] == "failed":
            if inputs.superseded_by_newer_release:
                return "done", None
            return "needs_attention", _attention(
                "blocked", reason or "release_autopilot_failed",
                "任务已完成，但自动打包 Release 步骤执行失败。", "查看发布验证与构建记录，确认原因后重试创建 Release。",
            )
        if job["state"] == "waiting_user":
            if inputs.superseded_by_newer_release:
                return "done", None
            return "needs_attention", _attention(
                "blocked", reason or "release_action_required",
                "任务已完成，打包 Release 还需要你处理。", "核对发起人权限与发布条件后，手动完成发布打包。",
            )
    return "done", None


def _final_check_failure_attention(reason_code: str | None) -> TaskAttention:
    code = reason_code or "verification_failed"
    if code in _FINAL_CHECK_FAILURE_MESSAGES:
        summary, next_action = _FINAL_CHECK_FAILURE_MESSAGES[code]
        return TaskAttention(kind="blocked", code=code, summary=summary, next_action=next_action)
    if code in {"build_context_path_invalid", "build_dockerfile_path_invalid"}:
        return TaskAttention(
            kind="blocked", code=code,
            summary=f"compose.yaml 中的构建上下文或 Dockerfile 路径不合法（{code}）。",
            next_action="请使用仓库内相对路径配置 build.context 和 dockerfile 后重新提交候选。",
        )
    if code.startswith("compose_") or code in {"service_count_out_of_bounds", "undeclared_controlled_variable"}:
        return TaskAttention(
            kind="blocked", code=code,
            summary=f"Compose 编排配置校验未通过（{code}），无法构建镜像。",
            next_action="请核对 compose.yaml 的服务、端口、变量和 x-cloudhelm 声明，修正后重新提交候选。",
        )
    return TaskAttention(
        kind="blocked", code=code,
        summary=f"正式验收未通过（{code}），等待返工修复或人工排查。",
        next_action="查看下方报错代码或「验收与测试 / 合入与资源」明细，等待自动返工或手动接管修复。",
    )


def _evaluate_merged_progress(
    work_items: Sequence[Any], blockers: Sequence[TaskBlocker], composition: CompositionView | None,
    has_active_human_test: bool, *, active_roles: frozenset[str] | set[str],
    run_attention: TaskAttention | None, pending_rework_job: bool,
    pending_completion_job: bool, job_attention: TaskAttention | None,
    awaiting_reply: bool = False,
) -> tuple[TaskStage, TaskAttention | None]:
    if active_roles & _DEVELOPMENT_ACTIVE_ROLES:
        return "developing", None
    item_attention = _work_item_attention(work_items)
    if item_attention is not None and item_attention.kind == "rework_limit":
        return "needs_attention", item_attention
    if pending_rework_job:
        return "developing", None
    if composition is not None and composition.state == "queued":
        return "composing", None
    if job_attention is not None and job_attention.kind == "rework_limit":
        return "needs_attention", job_attention
    if item_attention is not None:
        return "needs_attention", item_attention
    if run_attention is not None:
        return "needs_attention", run_attention

    blocker_codes = {blocker.code for blocker in blockers}
    all_required_delivered = all(item.state in {"submitted", "accepted"} for item in work_items if item.required)
    # 复测结论也是解决返工项的条件，先提示测试人员检查当前合入的版本。
    if all_required_delivered and (
        has_active_human_test or bool(blocker_codes & _HUMAN_TEST_BLOCKER_CODES)
        or (job_attention is not None and job_attention.code == "human_test_required")
    ):
        return "needs_attention", TaskAttention(
            kind="human_test", code="human_test_required",
            summary="代码已合入，等待人工复测。" if "rework_unresolved" in blocker_codes else "代码已合入，等待人工测试。",
            next_action="请测试人员在「验收与测试」检查本次合入的版本并提交结论。",
        )
    if "rework_unresolved" in blocker_codes or not all_required_delivered:
        if job_attention is not None:
            return "needs_attention", job_attention
        if "rework_unresolved" in blocker_codes:
            return "needs_attention", TaskAttention(
                kind="blocked", code="rework_unresolved",
                summary="代码已合入目标分支，但仍有未解决的阻塞返工项，暂不能完成任务。",
                next_action="查看并处理未解决的返工项后再完成任务。",
            )
        if not active_roles and awaiting_reply:
            return "awaiting_reply", None
        return "developing", None

    if pending_completion_job:
        return "completing", None
    if environment := next((item for item in blockers if item.environment_id), None):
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
    return ("needs_attention", job_attention) if job_attention is not None else ("completing", None)


def _evaluate_merge_progress(
    entry: MergeQueueEntry, final_check: ProductCheck | None, work_items: Sequence[Any],
    blockers: Sequence[TaskBlocker], composition: CompositionView | None, has_active_human_test: bool, *,
    active_roles: frozenset[str] | set[str], run_attention: TaskAttention | None = None,
    has_unknown_dev_op: bool = False, has_unknown_merge_op: bool = False,
    pending_rework_job: bool = False, pending_merge_job: bool = False,
    pending_check_job: bool = False, pending_completion_job: bool = False,
    job_attention: TaskAttention | None = None,
    awaiting_reply: bool = False,
) -> tuple[TaskStage, TaskAttention | None]:
    if entry.state == "merged":
        return _evaluate_merged_progress(
            work_items, blockers, composition, has_active_human_test, active_roles=active_roles,
            run_attention=run_attention, pending_rework_job=pending_rework_job,
            pending_completion_job=pending_completion_job, job_attention=job_attention,
            awaiting_reply=awaiting_reply,
        )
    if entry.state == "conflict":
        if pending_merge_job:
            return "merging", None
        return "needs_attention", _attention("merge_conflict", "merge_conflict", "合并队列检测到代码冲突，无法自动合入目标分支。", "查看冲突文件并处理返工，或在工作区解决冲突后重新提交候选。")
    if entry.state in {"applying", "preparing"}:
        if has_unknown_merge_op:
            return "needs_attention", _attention("operation_unknown", "merge_operation_unknown", "合并队列执行结果尚未确认，后台已停止自动推进。", "请到合并队列核对原操作结果，确认后再决定下一步。")
        return "merging", None
    if entry.state == "awaiting_evidence":
        if has_unknown_dev_op:
            return "needs_attention", _attention("operation_unknown", "workspace_development_operation_unknown", "开发环境销毁或控制操作结果尚未确认，已暂停自动验收。", "请到操作核对中确认开发环境状态后再继续。")
        if final_check is not None and final_check.subject_id == entry.attempt_id:
            if final_check.state == "unknown":
                return "needs_attention", _attention("operation_unknown", final_check.reason_code or "verification_unknown", "正式验收执行结果尚未确认，已暂停自动合入。", "请先核对构建与验收操作状态，确认后再处理。")
            if final_check.state == "failed":
                return ("verifying", None) if pending_check_job else ("needs_attention", _final_check_failure_attention(final_check.reason_code))
            if final_check.state == "succeeded" and final_check.reason_code == "code_only_build_skipped":
                return ("needs_attention", job_attention) if job_attention is not None else ("merging", None)
        return ("needs_attention", job_attention) if job_attention is not None else ("verifying", None)
    return "merging", None


def _evaluate_precondition_progress(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None] | None:
    task, state = inputs.task, inputs.task["state"]
    if state == "cancelled":
        return "done", None
    if state == "failed":
        return "needs_attention", _attention(*_STATE_PRECONDITION_ATTENTION["failed"])
    if task["cancel_requested_at"] is not None:
        return "needs_attention", _attention(
            "cancelling", "cancellation_in_progress",
            "已收到取消请求，正在等待后台核对原有操作全部停止。",
            "稍候自动完成取消；若长时间未结束，可在操作核对中查看阻塞项。",
        )
    if state == "completed":
        return _evaluate_completed_progress(inputs)
    if state == "paused":
        return "needs_attention", _attention(*_STATE_PRECONDITION_ATTENTION["paused"])
    if task["input_status"] != "valid":
        return "needs_attention", _attention(
            "input_review", "input_not_current",
            "任务输入已变更或尚未确认有效，自动流程已暂停。", "核对并确认最新任务输入后再继续推进。",
        )
    if inputs.has_active_handoff:
        return "needs_attention", _attention(
            "human_handoff", "workspace_handoff_active",
            "当前工作区已由人工接管，自动推进已暂停等待交还。", "完成本地修改后交还工作区并确认输入，后台将继续推进。",
        )
    if state == "waiting_input":
        return "needs_attention", _attention(*_STATE_PRECONDITION_ATTENTION["waiting_input"])
    return ("starting", None) if state == "draft" else None


def _evaluate_wait_block(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None] | None:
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
            code=reason, summary="已收到操作结果，原会话暂时无法继续。", next_action=action,
        )
    return None


def _evaluate_composition_progress(
    composition: CompositionView, active_roles: frozenset[str], pending_actions: frozenset[str],
    run_attention: TaskAttention | None, job_attention: TaskAttention | None,
) -> tuple[TaskStage, TaskAttention | None] | None:
    if composition.state == "queued":
        return "composing", None
    if composition.state == "blocked":
        if active_roles:
            return "developing", None
        if pending_actions & {"task.after_composition", "task.after_agent_run"}:
            return "composing", None
        if job_attention is not None and job_attention.kind == "rework_limit":
            return "needs_attention", job_attention
        if run_attention is not None:
            return "needs_attention", run_attention
        path_hint = f"（冲突文件：{composition.conflict_path}）" if composition.conflict_path else ""
        return "needs_attention", TaskAttention(
            kind="merge_conflict", code=composition.code,
            summary=f"多工作项候选组合时发现冲突或输入不一致{path_hint}，已暂停自动推进。",
            next_action="查看冲突路径并处理返工或调整候选后重新组合。",
        )
    return None


def evaluate_task_progress(inputs: TaskStageInputs) -> tuple[TaskStage, TaskAttention | None]:
    """根据预加载的只读数据在内存中判定任务进度与待处理提示。"""
    if (precondition := _evaluate_precondition_progress(inputs)) is not None:
        return precondition
    if (blocked := _evaluate_wait_block(inputs)) is not None:
        return blocked

    task, work_items, active_roles = inputs.task, inputs.work_items, inputs.active_roles
    run_attention = _attention_from_run(
        inputs.latest_runs,
        work_items,
        has_merge_entry=inputs.latest_merge_entry is not None,
    )
    pending, human_test_rework = inputs.pending_autopilot_actions, inputs.has_human_test_rework_job
    job_attention = None
    if not pending and not human_test_rework:
        latest_run_at = inputs.latest_runs[0]["created_at"] if inputs.latest_runs else None
        latest_progress_at = max((ts for ts in (latest_run_at, inputs.latest_merge_at, inputs.latest_check_at) if ts is not None), default=None)
        job_attention = _evaluate_job_attention(inputs.latest_finished_job, latest_progress_at)

    main_awaiting_reply = (
        not active_roles
        and not (pending - {"task.start_initial"})
        and not human_test_rework
        and (
            inputs.has_waiting_input_main_session
            or _latest_developer_run_waiting_input(inputs.latest_runs, work_items)
        )
    )

    merge_entry, composition = inputs.latest_merge_entry, inputs.composition
    if merge_entry is not None:
        return _evaluate_merge_progress(
            merge_entry, inputs.latest_final_check, work_items, inputs.blockers, composition,
            merge_entry.state == "merged" and inputs.has_active_human_test,
            active_roles=active_roles, run_attention=run_attention,
            has_unknown_dev_op=(merge_entry.state == "awaiting_evidence" and inputs.has_unknown_dev_op),
            has_unknown_merge_op=inputs.has_unknown_merge_op,
            pending_rework_job=human_test_rework or bool(pending & {"task.resume_progress", "task.after_agent_run", "task.after_composition"}),
            pending_merge_job="task.after_merge_prepared" in pending,
            pending_check_job="task.after_final_check" in pending,
            pending_completion_job=bool(pending & {"task.after_merge_applied", "task.after_human_test"}),
            job_attention=job_attention,
            awaiting_reply=main_awaiting_reply,
        )

    if composition is not None and (comp_result := _evaluate_composition_progress(
        composition, active_roles, pending, run_attention, job_attention,
    )) is not None:
        return comp_result
    if (item_attention := _work_item_attention(work_items)) is not None:
        return "needs_attention", item_attention
    if active_roles:
        return "developing", None
    if run_attention is not None:
        return "needs_attention", run_attention
    if job_attention is not None:
        return "needs_attention", job_attention

    required_items = [item for item in work_items if item.required]
    if not required_items or all(item.state == "pending" for item in required_items):
        attention = initial_permission_attention_from_reason(inputs.initial_permission_denied_reason)
        return ("needs_attention", attention) if attention is not None else ("starting", None)

    if main_awaiting_reply:
        return "awaiting_reply", None

    return "developing", None
