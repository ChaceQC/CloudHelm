"""开发任务的 Agent 会话命令、输入队列、时间线、工具 IO 与会话级实时流契约。"""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, StrictBool, field_validator, model_validator

from packages.contracts.agent.model_configs import (
    ApiProtocol,
    BudgetCurrency,
    PricingBasis,
    ReasoningEffort,
    ServiceTier,
)
from packages.contracts.agent.model_usage import SafeIdentifier
from packages.contracts.agent.turns import (
    AgentRunRole,
    AgentSessionKind as AgentSessionKind,
    AgentSessionState as AgentSessionState,
    AgentToolProtocolRevision,
    ToolDisplayKind,
)
from packages.contracts.agent.verification_agent import VerificationSetup
from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp
from packages.contracts.tasks.control import TaskState
from packages.contracts.tasks.requests import BudgetAmount, PublicGoal, StartTaskRequest
from packages.contracts.tasks.results import WorkItemState
from packages.contracts.tasks.work_items import WorkItemCapabilities

TaskAgentAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,12})?$", max_length=29),
]
TaskAgentTotalAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,18})(\.[0-9]{1,12})?$", max_length=32),
]

AgentSessionInputMode = Literal["steer", "queue"]
AgentSessionInputState = Literal["pending", "injected", "consumed", "cancelled"]
AgentSessionTurnKind = Literal[
    "user_message",
    "steer_message",
    "thinking",
    "assistant_text",
    "tool_call",
    "subagent_event",
    "system_notice",
    "status_card",
]


def _normalize_optional_text(value: str | None, error_code: str) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    if not trimmed or "\x00" in trimmed:
        raise ValueError(error_code)
    return trimmed


class StartTaskAgentRequest(StartTaskRequest):
    """启动或续跑开发会话（支持主会话及两类子 Agent）。"""

    work_item_id: Identifier
    role: Literal["developer", "subagent_write", "subagent_readonly"] = "developer"
    session_id: Identifier | None = None
    expected_session_version: Revision = 0
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    human_message: Annotated[str, Field(strict=True, min_length=1, max_length=4096)] | None = Field(
        default=None,
        description="附带给本次会话的补充说明或人工回复文本。",
    )

    @field_validator("human_message")
    @classmethod
    def check_human_message(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("agent_human_message_empty")
        if "\x00" in trimmed:
            raise ValueError("agent_human_message_invalid")
        return trimmed


class CancelAgentRunRequest(StartTaskRequest):
    """取消单次排队中或运行中的 Agent 执行，不取消所属任务。"""

    reason: Annotated[str, Field(strict=True, min_length=1, max_length=256)] | None = None

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "agent_cancel_reason_invalid")


class CancelAgentRunResult(Contract):
    command_id: Identifier
    task_id: Identifier
    session_id: Identifier | None = None
    run_id: Identifier
    code: Identifier
    state: Literal["interrupted", "cancel_requested", "rejected"]


class DeleteAgentSessionRequest(StartTaskRequest):
    """在确认没有运行中执行和未完成等待后，软删除指定空闲或已停止会话。"""

    expected_session_version: Revision


class DeleteAgentSessionResult(Contract):
    command_id: Identifier
    task_id: Identifier
    session_id: Identifier
    code: Identifier
    state: Literal["deleted", "rejected"]


class StartReviewAgentRequest(StartTaskRequest):
    """针对固定候选版本启动或继续只读审查 Agent 会话。"""

    work_item_id: Identifier
    candidate_id: Identifier
    verification_report_id: Identifier | None = None
    session_id: Identifier | None = None
    expected_session_version: Revision = 0
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    human_message: Annotated[str, Field(strict=True, min_length=1, max_length=4096)] | None = None

    @field_validator("human_message")
    @classmethod
    def check_human_message(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "agent_human_message_invalid")


class StartVerificationAgentRequest(StartTaskRequest):
    """针对固定候选版本与验收轮次启动或继续验收 Agent 会话。"""

    work_item_id: Identifier
    candidate_id: Identifier
    round_id: Identifier
    setup: VerificationSetup | None = None
    session_id: Identifier | None = None
    expected_session_version: Revision = 0
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    human_message: Annotated[str, Field(strict=True, min_length=1, max_length=4096)] | None = None

    @field_validator("human_message")
    @classmethod
    def check_human_message(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "agent_human_message_invalid")


class TaskAgentCommandResult(Contract):
    command_id: Identifier
    task_id: Identifier
    code: Identifier
    state: Literal["queued", "rejected"]
    session_id: Identifier | None = None
    run_id: Identifier | None = None
    workflow_id: Identifier | None = None


class SessionModelOverride(Contract):
    """单条消息可选的模型配置、模型名称、推理强度或输出上限覆盖。"""

    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)


class SendSessionMessageRequest(StartTaskRequest):
    """向会话发送消息：空闲时立即续聊，运行中按引导（steer）或排队（queue）插入。"""

    content: Annotated[str, Field(strict=True, min_length=1, max_length=16384)]
    mode: AgentSessionInputMode = "queue"
    interrupt_streaming: StrictBool = False
    model_override: SessionModelOverride | None = None

    @field_validator("content")
    @classmethod
    def check_content(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed or "\x00" in trimmed:
            raise ValueError("session_message_content_invalid")
        return trimmed

    @model_validator(mode="after")
    def check_interrupt_mode(self):
        if self.interrupt_streaming and self.mode != "steer":
            raise ValueError("session_message_interrupt_requires_steer")
        return self


class UpdateSessionMessageRequest(StartTaskRequest):
    """修改尚未消费的排队消息内容、切换为引导模式或调整模型覆盖。"""

    content: Annotated[str, Field(strict=True, min_length=1, max_length=16384)] | None = None
    mode: AgentSessionInputMode | None = None
    interrupt_streaming: StrictBool | None = None
    model_override: SessionModelOverride | None = None

    @field_validator("content")
    @classmethod
    def check_content(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "session_message_content_invalid")

    @model_validator(mode="after")
    def check_update_fields(self):
        has_change = (
            self.content is not None
            or self.mode is not None
            or self.interrupt_streaming is not None
            or "model_override" in self.model_fields_set
        )
        if not has_change:
            raise ValueError("session_message_update_empty")
        if self.interrupt_streaming is True and self.mode == "queue":
            raise ValueError("session_message_interrupt_requires_steer")
        return self


class DeleteSessionMessageRequest(StartTaskRequest):
    """撤回尚未被消费的排队消息。"""


class StopAgentSessionRequest(StartTaskRequest):
    """停止指定会话当前正在运行或排队的执行，不影响所属任务状态。"""

    reason: Annotated[str, Field(strict=True, min_length=1, max_length=256)] | None = None

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "agent_stop_reason_invalid")


class AgentSessionInputView(Contract):
    """会话输入队列中的单条用户或父会话消息。"""

    input_id: Identifier
    session_id: Identifier
    sender_kind: Literal["human", "agent", "system"]
    sender_id: Identifier
    mode: AgentSessionInputMode
    interrupt_streaming: StrictBool = False
    content: Annotated[str, Field(min_length=1, max_length=16384)]
    model_override: SessionModelOverride | None = None
    state: AgentSessionInputState
    consumed_by_run_id: Identifier | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    consumed_at: UtcTimestamp | None = None


class AgentSessionMessageResult(Contract):
    """向会话发送、修改或撤回消息的命令结果。"""

    command_id: Identifier
    task_id: Identifier
    session_id: Identifier
    input_id: Identifier | None = None
    code: Identifier
    state: Literal["queued", "injected", "updated", "cancelled", "started", "rejected"]
    run_id: Identifier | None = None
    input: AgentSessionInputView | None = None


class StopAgentSessionResult(Contract):
    """停止会话执行的命令结果。"""

    command_id: Identifier
    task_id: Identifier
    session_id: Identifier
    code: Identifier
    state: Literal["stopped", "stop_requested", "already_idle", "rejected"]
    run_id: Identifier | None = None


class AgentToolIoView(Contract):
    """单次工具调用脱敏后的完整入参与输出详情。"""

    session_id: Identifier
    run_id: Identifier
    tool_call_id: Identifier
    tool_name: Identifier
    action: Identifier
    display_kind: ToolDisplayKind
    arguments: dict[str, JsonValue]
    output: JsonValue | None = None
    ok: StrictBool | None = None
    duration_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    truncated: StrictBool = False
    created_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


class AgentSessionTurnItem(Contract):
    """会话时间线里的单条连续对话记录。"""

    session_id: Identifier
    turn_seq: int = Field(strict=True, ge=1)
    run_id: Identifier | None = None
    kind: AgentSessionTurnKind
    input_id: Identifier | None = None
    tool_call_id: Identifier | None = None
    child_session_id: Identifier | None = None
    payload: dict[str, JsonValue]
    created_at: UtcTimestamp


class AgentSessionTimelinePage(Contract):
    """会话对话时间线的分页查询结果，附带当前待消费输入列表、最新游标与流衔接水位。"""

    session_id: Identifier
    task_id: Identifier
    items: tuple[AgentSessionTurnItem, ...] = Field(default=(), max_length=256)
    pending_inputs: tuple[AgentSessionInputView, ...] = Field(default=(), max_length=64)
    next_cursor: int | None = Field(default=None, strict=True, ge=1)
    has_more: StrictBool = False
    prev_cursor: int | None = Field(default=None, strict=True, ge=1)
    has_older: StrictBool = False
    latest_turn_seq: int = Field(default=0, strict=True, ge=0)
    stream_cursor: int = Field(default=0, strict=True, ge=0)


class AgentSessionCumulativeUsage(Contract):
    """会话跨 Run 累计模型请求与 Token 用量统计（缺失用量的请求单独计数，不自行估算）。"""

    request_count: int = Field(default=0, strict=True, ge=0)
    known_usage_request_count: int = Field(default=0, strict=True, ge=0)
    unknown_usage_request_count: int = Field(default=0, strict=True, ge=0)
    input_tokens: int = Field(default=0, strict=True, ge=0)
    cached_input_tokens: int = Field(default=0, strict=True, ge=0)
    cache_write_tokens: int = Field(default=0, strict=True, ge=0)
    output_tokens: int = Field(default=0, strict=True, ge=0)
    total_tokens: int = Field(default=0, strict=True, ge=0)


class AgentSessionMetrics(Contract):
    """会话最新的上下文占用、精确请求用量、流式生成速度及跨 Run 累计用量指标。"""

    live: StrictBool | None = None
    context_tokens: int | None = Field(default=None, strict=True, ge=0)
    context_window_tokens: int | None = Field(default=None, strict=True, ge=1)
    context_usage_ratio: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    input_tokens: int | None = Field(default=None, strict=True, ge=0)
    cached_input_tokens: int | None = Field(default=None, strict=True, ge=0)
    cache_write_tokens: int | None = Field(default=None, strict=True, ge=0)
    output_tokens: int | None = Field(default=None, strict=True, ge=0)
    ttft_ms: int | None = Field(default=None, strict=True, ge=0, le=86_400_000)
    generation_ms: int | None = Field(default=None, strict=True, ge=0, le=86_400_000)
    output_tps: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    session_usage: AgentSessionCumulativeUsage | None = None


class TaskAgentDiff(Contract):
    workspace_id: Identifier | None
    work_item_id: Identifier
    files: tuple[dict[str, JsonValue], ...] = Field(max_length=16)
    truncated: bool


class TaskAgentBudgetSummary(Contract):
    """按工作项、任务、部署分析或故障统计费用，保留已删除会话的请求记录。"""

    currency: BudgetCurrency
    budget_limit: BudgetAmount | None = Field(description="工作项共享任务预算上限时为 null。")
    known_calculated_cost: TaskAgentTotalAmount | None
    known_billed_cost: TaskAgentTotalAmount | None
    effective_budget_cost: TaskAgentTotalAmount
    remaining_budget: TaskAgentAmount = Field(description="可用余额，工作项同时受所属任务余额限制。")
    unknown_request_count: int = Field(strict=True, ge=0)
    unknown_reserved_cost: TaskAgentTotalAmount


class TaskAgentWorkItemSummary(Contract):
    work_item_id: Identifier
    revision: Revision
    state: WorkItemState
    required: bool
    goal: PublicGoal
    owner_session_id: Identifier | None
    blocked_reason: Identifier | None
    workspace_id: Identifier | None
    handoff_id: Identifier | None
    handoff_state: Literal["handoff_pending", "human_owned", "return_pending", "agent_owned"] | None
    materialization_operation_id: Identifier | None = Field(
        description="初始工作区物化核对完成后记录的原始操作编号。",
    )
    capabilities: WorkItemCapabilities
    budget: TaskAgentBudgetSummary


class TaskAgentPolicySummary(Contract):
    """最近一次执行策略里的公开限额与模型绑定信息（不含密钥）。"""

    role: AgentRunRole
    model_config_id: Identifier
    model_config_revision: Identifier
    model_name: SafeIdentifier
    api_protocol: ApiProtocol
    pricing_basis: PricingBasis
    pricing_currency: BudgetCurrency | None
    reasoning_effort: ReasoningEffort | None
    service_tier: ServiceTier | None
    max_output_tokens: int = Field(strict=True, ge=1, le=1000000)


class _RunSummary(Contract):
    run_id: Identifier
    state: Literal["queued", "running", "succeeded", "failed", "interrupted"]
    request_count: int = Field(strict=True, ge=0)
    reserved_cost: TaskAgentAmount
    created_at: UtcTimestamp
    started_at: UtcTimestamp | None
    deadline_at: UtcTimestamp | None
    tool_protocol_revision: AgentToolProtocolRevision
    reason_code: Identifier | None
    handoff_summary: Annotated[str, Field(max_length=280)] | None = None


class TaskAgentRunSummary(_RunSummary):
    work_item_id: Identifier
    work_item_revision: Revision


class TaskAgentSessionSummary(Contract):
    """任务内的单个 Agent 会话摘要，支持主会话与子 Agent 会话树展示。"""

    session_id: Identifier
    version: Revision
    state: AgentSessionState
    parent_session_id: Identifier | None = None
    session_kind: AgentSessionKind = "primary"
    title: Annotated[str, Field(max_length=160)] | None = None
    work_item_id: Identifier | None
    policy: TaskAgentPolicySummary | None
    last_activity_at: UtcTimestamp | None = None
    last_context_tokens: int | None = Field(default=None, strict=True, ge=0)
    last_context_window_tokens: int | None = Field(default=None, strict=True, ge=1)
    last_output_tps: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    last_metrics: AgentSessionMetrics | None = None
    cumulative_usage: AgentSessionCumulativeUsage | None = None
    runs: tuple[TaskAgentRunSummary, ...] = Field(default=(), max_length=8)


class TaskAgentWait(Contract):
    wait_condition_id: Identifier
    from_run_id: Identifier
    tool_call_id: Identifier
    operation_id: Identifier
    state: Literal["waiting", "satisfied", "closed"]
    continuation_run_id: Identifier | None
    resume_blocked_reason: Identifier | None
    required_for_completion: bool
    reply_deadline: UtcTimestamp | None
    timed_out_at: UtcTimestamp | None


class TaskAgentFeeSummary(Contract):
    """已列出执行的估算费用、同币种账单金额和保守计费总额。"""

    scope: Literal["listed_runs"]
    currency: Literal["USD", "CNY"]
    known_calculated_cost: TaskAgentTotalAmount | None = Field(
        description="已知估算费用之和，全部未知时为 null。",
    )
    known_billed_cost: TaskAgentTotalAmount | None = Field(
        default=None,
        description="任务币种下已知供应商账单之和，全部未知时为 null。",
    )
    unknown_request_count: int = Field(strict=True, ge=0)
    unknown_reserved_cost: TaskAgentTotalAmount = Field(
        description="估算费用未知的请求所占预留金额合计。",
    )
    effective_budget_cost: TaskAgentTotalAmount = Field(
        default="0",
        description="按预算核对规则取估算（或预留）与同币种账单较大值后的总额。",
    )


class TaskAgentSummary(Contract):
    """任务当前状态、工作项与会话树摘要。"""

    task_id: Identifier
    project_id: Identifier
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    input_status: Literal["valid", "needs_review", "superseded"]
    ordinary_progress_closed: bool
    work_items: tuple[TaskAgentWorkItemSummary, ...] = Field(max_length=32)
    sessions: tuple[TaskAgentSessionSummary, ...] = Field(max_length=32)
    waits: tuple[TaskAgentWait, ...] = Field(max_length=8)
    budget: TaskAgentBudgetSummary
    fees: TaskAgentFeeSummary
    truncated: bool


class TaskAgentToolEvent(Contract):
    kind: Literal["call", "return", "retry"]
    tool_call_id: Identifier
    tool_name: Identifier
    call_run_id: Identifier = Field(description="发起该工具调用的运行编号。")
    operation_id: Identifier | None
    summary: Annotated[str, Field(max_length=512)] | None = Field(
        description="脱敏后的工具调用摘要文本。",
    )
    arguments_summary: Annotated[str, Field(max_length=512)] | None = None
    output_summary: Annotated[str, Field(max_length=1024)] | None = None
    duration_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    ok: StrictBool | None = None


class TaskAgentRequestSummary(Contract):
    request_record_id: Identifier
    state: Literal["observed", "unknown"] = Field(
        description="是否已收到供应商返回记录，估算费用在缺少定价或用量时仍可能未知。",
    )
    service_tier: ServiceTier | None
    reserved_cost: TaskAgentAmount
    calculated_cost: TaskAgentAmount | None
    billed_amount: TaskAgentAmount | None
    billed_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None
    observation_revision: Annotated[Revision, Field(ge=1)] | None
    reconciliation_evidence_ref: Identifier | None
    model_name: SafeIdentifier | None = None
    input_tokens: Annotated[int, Field(strict=True, ge=0)] | None = None
    cached_input_tokens: Annotated[int, Field(strict=True, ge=0)] | None = None
    output_tokens: Annotated[int, Field(strict=True, ge=0)] | None = None
    latency_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    created_at: UtcTimestamp | None = None


class TaskAgentHandoffFinding(Contract):
    severity: Literal["blocking", "advisory"]
    path: Annotated[str, Field(min_length=1, max_length=512)]
    line: int = Field(strict=True, ge=1)
    title: Annotated[str, Field(min_length=1, max_length=160)]
    reason: Annotated[str, Field(min_length=1, max_length=1024)]


class TaskAgentHandoffSummary(Contract):
    """专员角色（审查、验收等）的结构化结论摘要。"""

    reason: Identifier
    summary: Annotated[str, Field(min_length=1, max_length=2048)]
    next_action: Annotated[str, Field(min_length=1, max_length=1024)]
    candidate_operation_id: Identifier | None = None
    report_id: Identifier | None = None
    tool_calls: int | None = Field(default=None, strict=True, ge=0)
    repeated_feedback_calls: int | None = Field(default=None, strict=True, ge=0)
    max_no_progress_calls: int | None = Field(default=None, strict=True, ge=1)
    findings: tuple[TaskAgentHandoffFinding, ...] = Field(default=(), max_length=32)
    uncovered: tuple[Annotated[str, Field(max_length=256)], ...] = Field(default=(), max_length=16)


class _RunDetail(_RunSummary):
    """运行详情展示请求明细、工具调用摘要和结果引用。"""

    session_id: Identifier
    outcome: Literal["tool_requests", "waiting_condition", "submitted", "continue_required"] | None
    tool_timeline: tuple[TaskAgentToolEvent, ...] = Field(max_length=256)
    requests: tuple[TaskAgentRequestSummary, ...] = Field(max_length=128)
    evidence_refs: tuple[EngineeringRef, ...] = Field(
        max_length=64, description="本轮执行登记的产物或报告引用。",
    )
    handoff: TaskAgentHandoffSummary | None = None
    truncated: bool


class TaskAgentRunDetail(_RunDetail, TaskAgentRunSummary):
    task_id: Identifier
    workspace_id: Identifier | None
    input_set_ref: EngineeringRef
    waits: tuple[TaskAgentWait, ...] = Field(max_length=64)
    operation_ids: tuple[Identifier, ...] = Field(max_length=128)
    verification_report_id: Identifier | None


class ReadonlyAgentRunDetail(_RunDetail):
    """请求明细属于当前 Run，预算包括同一故障此前所有调查的费用。"""

    analysis_id: Identifier | None
    incident_id: Identifier | None
    budget: TaskAgentBudgetSummary


class AgentRunEventPayload(Contract):
    """单次 Agent 执行状态变更的公开事件载荷。"""

    run_id: Identifier
    session_id: Identifier
    task_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    analysis_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    incident_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    state: Literal["queued", "running", "succeeded", "failed", "interrupted"]
    outcome: Literal["tool_requests", "waiting_condition", "submitted", "continue_required"] | None = None
    reason_code: Identifier | None = None

    @model_validator(mode="after")
    def check_owner(self):
        if sum(value is not None for value in (self.task_id, self.analysis_id, self.incident_id)) != 1:
            raise ValueError("agent_owner_mismatch")
        return self


TASK_AGENT_EVENT_SCHEMA = "task-agent-event-r1"
AGENT_RUN_EVENT_SCHEMA = "agent-run-event-r1"
AGENT_SESSION_EVENT_SCHEMA = "agent-session-event-r1"
AGENT_SESSION_STREAM_SCHEMA_REVISION = "agent-session-stream-r1"

AgentSessionStreamFrameKind = Literal[
    "request_started",
    "thinking_delta",
    "text_delta",
    "tool_call",
    "tool_result",
    "user_message",
    "input_queue",
    "subagent",
    "metrics",
    "status",
    "truncated",
]


class AgentSessionStreamFrame(Contract):
    """会话级 SSE 流推送的单帧增量数据，涵盖对话文本、工具、子 Agent、输入队列与实时指标。"""

    schema_revision: Literal["agent-session-stream-r1"] = AGENT_SESSION_STREAM_SCHEMA_REVISION
    session_id: Identifier
    run_id: Identifier | None = None
    seq: int = Field(strict=True, ge=1)
    kind: AgentSessionStreamFrameKind
    created_at: UtcTimestamp
    request_sequence: int | None = Field(default=None, strict=True, ge=1)
    part_index: int | None = Field(default=None, strict=True, ge=0)
    request_record_id: Identifier | None = None
    model_name: SafeIdentifier | None = None
    api_protocol: ApiProtocol | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    text: Annotated[str, Field(max_length=4096)] | None = None
    input_id: Identifier | None = None
    input_mode: AgentSessionInputMode | None = None
    input_state: AgentSessionInputState | None = None
    pending_inputs: tuple[AgentSessionInputView, ...] | None = None
    tool_call_id: Identifier | None = None
    tool_name: Identifier | None = None
    action: Identifier | None = None
    display_kind: ToolDisplayKind | None = None
    tool_status: Literal["streaming", "executing", "returned", "retry", "deferred"] | None = None
    operation_id: Identifier | None = None
    summary: Annotated[str, Field(max_length=512)] | None = None
    arguments_summary: Annotated[str, Field(max_length=2048)] | None = None
    output_summary: Annotated[str, Field(max_length=4096)] | None = None
    has_full_io: StrictBool | None = None
    duration_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    ok: StrictBool | None = None
    child_session_id: Identifier | None = None
    child_title: Annotated[str, Field(max_length=160)] | None = None
    child_state: AgentSessionState | None = None
    session_state: AgentSessionState | None = None
    metrics: AgentSessionMetrics | None = None


class AgentSessionStreamStatus(Contract):
    """会话级 SSE 流的状态心跳帧，同步当前会话状态、游标和最新指标。"""

    schema_revision: Literal["agent-session-stream-r1"] = AGENT_SESSION_STREAM_SCHEMA_REVISION
    session_id: Identifier
    run_id: Identifier | None = None
    state: AgentSessionState
    request_count: int = Field(strict=True, ge=0)
    cursor: int = Field(strict=True, ge=0)
    pending_input_count: int = Field(default=0, strict=True, ge=0)
    pending_inputs: tuple[AgentSessionInputView, ...] = Field(default=(), max_length=64)
    metrics: AgentSessionMetrics | None = None
