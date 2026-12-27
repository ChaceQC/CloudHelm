"""开发任务的 Agent 命令，以及开发、部署分析和故障调查的运行详情。"""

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
from packages.contracts.agent.turns import AgentRunRole, AgentToolProtocolRevision
from packages.contracts.agent.verification_agent import VerificationSetup
from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, UtcTimestamp
from packages.contracts.tasks.control import TaskState
from packages.contracts.tasks.messages import MessageView
from packages.contracts.tasks.proposals import InterfaceChangeDecision, InterfaceChangeProposalView
from packages.contracts.tasks.requests import BudgetAmount, PublicGoal, StartTaskRequest
from packages.contracts.tasks.results import WorkItemState
from packages.contracts.tasks.work_items import WorkItemCapabilities
from packages.contracts.tasks.work_plan import WorkPlan

TaskAgentAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,12})?$", max_length=29),
]
# Aggregate amounts at storage precision across Runs.
TaskAgentTotalAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,18})(\.[0-9]{1,12})?$", max_length=32),
]


class StartTaskAgentRequest(StartTaskRequest):
    work_item_id: Identifier
    role: Literal["developer", "coordinator"] = "developer"
    session_id: Identifier | None = None
    expected_session_version: Revision = 0
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)
    human_message: Annotated[str, Field(strict=True, min_length=1, max_length=4096)] | None = Field(
        default=None,
        description="Optional human decision or follow-up guidance delivered to this Run as data only.",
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
    """Cancel one queued or running Agent Run without cancelling the owning Task."""

    reason: Annotated[str, Field(strict=True, min_length=1, max_length=256)] | None = None

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed or "\x00" in trimmed:
            raise ValueError("agent_cancel_reason_invalid")
        return trimmed


class CancelAgentRunResult(Contract):
    command_id: Identifier
    task_id: Identifier
    session_id: Identifier | None = None
    run_id: Identifier
    code: Identifier
    state: Literal["interrupted", "cancel_requested", "rejected"]


class DeleteAgentSessionRequest(StartTaskRequest):
    """Soft-delete one idle or stopped Agent Session after checking no active Run or pending wait exists."""

    expected_session_version: Revision


class DeleteAgentSessionResult(Contract):
    command_id: Identifier
    task_id: Identifier
    session_id: Identifier
    code: Identifier
    state: Literal["deleted", "rejected"]


class StartReviewAgentRequest(StartTaskRequest):
    """Start or continue a read-only Reviewer Agent Session bound to a fixed candidate."""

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
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed or "\x00" in trimmed:
            raise ValueError("agent_human_message_invalid")
        return trimmed


class StartVerificationAgentRequest(StartTaskRequest):
    """Start or continue a Verifier Agent Session bound to a fixed candidate and controlled round."""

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
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed or "\x00" in trimmed:
            raise ValueError("agent_human_message_invalid")
        return trimmed


class TaskAgentCommandResult(Contract):
    command_id: Identifier
    task_id: Identifier
    code: Identifier
    state: Literal["queued", "rejected"]
    session_id: Identifier | None = None
    run_id: Identifier | None = None
    workflow_id: Identifier | None = None


class TaskAgentDiff(Contract):
    workspace_id: Identifier | None
    work_item_id: Identifier
    files: tuple[dict[str, JsonValue], ...] = Field(max_length=16)
    truncated: bool


class TaskAgentBudgetSummary(Contract):
    """按工作项、任务、部署分析或故障统计费用，保留已删除会话的请求。"""

    currency: BudgetCurrency
    budget_limit: BudgetAmount | None = Field(description="Null for a WorkItem sharing the Task ceiling.")
    known_calculated_cost: TaskAgentTotalAmount | None
    known_billed_cost: TaskAgentTotalAmount | None
    effective_budget_cost: TaskAgentTotalAmount
    remaining_budget: TaskAgentAmount = Field(description="可用余额。工作项还受所属任务余额限制。")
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
        description="Original preparation operation only after its verified file receipt has been registered.",
    )
    capabilities: WorkItemCapabilities
    budget: TaskAgentBudgetSummary


class TaskAgentPolicySummary(Contract):
    """Public limits and non-secret model binding from the latest Run policy."""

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
    session_id: Identifier
    version: Revision
    state: Literal["idle", "queued", "running", "paused", "failed", "completed"]
    work_item_id: Identifier | None
    policy: TaskAgentPolicySummary | None
    runs: tuple[TaskAgentRunSummary, ...] = Field(max_length=8)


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
    """Latest usage calculations, same-currency supplier bills, and conservative budget total for listed Runs."""

    scope: Literal["listed_runs"]
    currency: Literal["USD", "CNY"]
    known_calculated_cost: TaskAgentTotalAmount | None = Field(
        description="Sum of known calculated amounts; null when none are known.",
    )
    known_billed_cost: TaskAgentTotalAmount | None = Field(
        default=None,
        description="Sum of recorded supplier billed amounts in the Task currency; null when none are known.",
    )
    unknown_request_count: int = Field(strict=True, ge=0)
    unknown_reserved_cost: TaskAgentTotalAmount = Field(
        description="Total reserved cost for requests whose calculated cost is unknown.",
    )
    effective_budget_cost: TaskAgentTotalAmount = Field(
        default="0",
        description="Conservative budget charge matching admission accounting: sum of greatest(calculated or reserved, same-currency billed).",
    )


class TaskAgentSummary(Contract):
    """Current Task facts, visible WorkItems, and bounded Agent activity."""

    task_id: Identifier
    project_id: Identifier
    state: TaskState
    version: Revision
    control_revision: Revision
    input_validity_revision: Revision
    input_status: Literal["valid", "needs_review", "superseded"]
    ordinary_progress_closed: bool
    work_items: tuple[TaskAgentWorkItemSummary, ...] = Field(max_length=32)
    sessions: tuple[TaskAgentSessionSummary, ...] = Field(max_length=8)
    waits: tuple[TaskAgentWait, ...] = Field(max_length=8)
    messages: tuple[MessageView, ...] = Field(max_length=32)
    interface_proposals: tuple[InterfaceChangeProposalView, ...] = Field(default=(), max_length=32)
    budget: TaskAgentBudgetSummary
    fees: TaskAgentFeeSummary
    truncated: bool


class TaskAgentToolEvent(Contract):
    kind: Literal["call", "return", "retry"]
    tool_call_id: Identifier
    tool_name: Identifier
    call_run_id: Identifier = Field(description="Run containing the original tool call.")
    operation_id: Identifier | None
    summary: Annotated[str, Field(max_length=512)] | None = Field(
        description="Redacted display text, without tool arguments or raw tool results.",
    )
    arguments_summary: Annotated[str, Field(max_length=512)] | None = None
    output_summary: Annotated[str, Field(max_length=1024)] | None = None
    duration_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    ok: StrictBool | None = None


class TaskAgentRequestSummary(Contract):
    request_record_id: Identifier
    state: Literal["observed", "unknown"] = Field(
        description="Whether a supplier observation exists; calculated cost may still be unknown.",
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
    """Bounded, redacted projection of the Run's structured handoff for human review."""

    reason: Identifier
    plan: WorkPlan | None = None
    proposal_decision: InterfaceChangeDecision | None = None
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
    """运行详情只展示请求、工具调用摘要和结果引用。"""

    session_id: Identifier
    outcome: Literal["tool_requests", "waiting_condition", "submitted", "continue_required"] | None
    tool_timeline: tuple[TaskAgentToolEvent, ...] = Field(max_length=256)
    requests: tuple[TaskAgentRequestSummary, ...] = Field(max_length=128)
    evidence_refs: tuple[EngineeringRef, ...] = Field(
        max_length=64, description="Registered delivery references from the Run's turn result.",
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
    """Metadata-only public event payload for one Agent Run transition."""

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
AGENT_RUN_STREAM_SCHEMA_REVISION = "agent-stream-r1"

AgentRunStreamChunkKind = Literal[
    "request_started",
    "thinking_delta",
    "text_delta",
    "tool_call",
    "tool_result",
    "handoff_started",
    "truncated",
]


class AgentRunStreamChunk(Contract):
    """Bounded, redacted ephemeral display chunk from an Agent Run SSE stream (non-authoritative)."""

    schema_revision: Literal["agent-stream-r1"] = AGENT_RUN_STREAM_SCHEMA_REVISION
    run_id: Identifier
    seq: int = Field(strict=True, ge=1, le=4096)
    kind: AgentRunStreamChunkKind
    created_at: UtcTimestamp
    request_sequence: int | None = Field(default=None, strict=True, ge=1)
    request_record_id: Identifier | None = None
    model_name: SafeIdentifier | None = None
    api_protocol: ApiProtocol | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    text: Annotated[str, Field(max_length=2048)] | None = None
    tool_call_id: Identifier | None = None
    tool_name: Identifier | None = None
    tool_status: Literal["streaming", "executing", "returned", "retry", "deferred"] | None = None
    operation_id: Identifier | None = None
    summary: Annotated[str, Field(max_length=512)] | None = None
    arguments_summary: Annotated[str, Field(max_length=512)] | None = None
    output_summary: Annotated[str, Field(max_length=1024)] | None = None
    duration_ms: Annotated[int, Field(strict=True, ge=0, le=86_400_000)] | None = None
    ok: StrictBool | None = None


class AgentRunStreamStatus(Contract):
    """Live state heartbeat or terminal close frame on the Agent Run display SSE stream."""

    schema_revision: Literal["agent-stream-r1"] = AGENT_RUN_STREAM_SCHEMA_REVISION
    run_id: Identifier
    state: Literal["queued", "running", "succeeded", "failed", "interrupted"]
    request_count: int = Field(strict=True, ge=0)
    cursor: int = Field(strict=True, ge=0, le=4096)
