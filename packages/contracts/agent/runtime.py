"""Internal agent runtime inputs; snapshots do not replace live admission checks."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from packages.contracts.agent.model_configs import ReasoningEffort, ServiceTier
from packages.contracts.agent.review_agent import ReviewContext
from packages.contracts.agent.tool_protocol import AgentRunRole, AgentToolProtocolRevision, NAMED_TOOL_PROTOCOLS
from packages.contracts.agent.turns import RuntimeInput
from packages.contracts.agent.verification_agent import VerificationContext
from packages.contracts.agent.web_tools import WEB_TOOL_ACTIONS
from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.tasks.proposals import InterfaceChangeDecision
from packages.contracts.tasks.work_items import WorkItemRunSpec
from packages.contracts.tasks.work_plan import WorkPlan
from packages.contracts.workspaces.git import workspace_path

Amount = Annotated[Decimal, Field(ge=0, max_digits=24, decimal_places=8, allow_inf_nan=False)]


class ContextSourceRead(Contract):
    """A bounded excerpt in the ContextPackage's exact source commit."""

    path: str
    digest: Digest
    purpose: Literal["repository_rules", "source", "contract", "decision", "unresolved", "acceptance"]
    start_line: int = Field(default=1, strict=True, ge=1)
    max_lines: int = Field(default=120, strict=True, ge=1, le=160)

    @field_validator("path")
    @classmethod
    def check_path(cls, value):
        return workspace_path(value)


class ContextPackage(Contract):
    """Immutable references and snapshots for one Run, without prompt or history contents."""

    schema_revision: Literal["context-r1"] = "context-r1"
    context_id: Identifier
    context_revision: Identifier
    run_id: Identifier
    input_set_ref: EngineeringRef
    work_item_id: Identifier
    work_item_revision: Revision
    requirement_ref: EngineeringRef
    acceptance_assets_ref: EngineeringRef
    source_ref: EngineeringRef
    baseline_commit: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    source_reads: tuple[ContextSourceRead, ...] = Field(default=(), max_length=8)
    contract_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=32)
    decision_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=32)
    unresolved_refs: tuple[EngineeringRef, ...] = Field(default=(), max_length=32)
    starting_history_ref: EngineeringRef
    tool_names: tuple[Identifier, ...] = Field(default=(), max_length=64)
    permission_revision: Revision
    permission_scopes: tuple[Identifier, ...] = Field(default=(), max_length=32)
    budget_limit: Amount
    budget_currency: Literal["USD", "CNY"]
    verification: VerificationContext | None = None
    review: ReviewContext | None = None
    work_item_spec: WorkItemRunSpec | None = Field(default=None, exclude_if=lambda value: value is None)
    human_message: Annotated[str, Field(min_length=1, max_length=4096)] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def check_references(self):
        if self.verification is not None and self.review is not None:
            raise ValueError("agent_context_binding_conflict")
        for ref, kind in (
            (self.input_set_ref, "input_set"),
            (self.requirement_ref, "requirement"),
            (self.acceptance_assets_ref, "acceptance_assets"),
            (self.source_ref, "source"),
            (self.starting_history_ref, "history"),
        ):
            expect_kind(ref, kind)
        for ref in self.contract_refs:
            expect_kind(ref, "contract")
        if self.source_ref.revision != self.baseline_commit:
            raise ValueError("baseline_source_commit_mismatch")
        for refs, purpose in ((self.contract_refs, "contract"), (self.decision_refs, "decision"),
                              (self.unresolved_refs, "unresolved")):
            for ref in refs:
                if ref.authority == "source-files" and not any(
                    item.purpose == purpose and item.path == ref.object_id and item.digest == ref.digest
                    and ref.revision == self.baseline_commit for item in self.source_reads
                ):
                    raise ValueError("context_source_reference_unresolved")
        if len(set(self.tool_names)) != len(self.tool_names):
            raise ValueError("duplicate_tool_name")
        if len(set(self.permission_scopes)) != len(self.permission_scopes):
            raise ValueError("duplicate_permission_scope")
        return self


class RunPolicy(Contract):
    """Run limits; model output token cap remains enforced while per-run duration and per-request reservation caps are removed."""

    model_config_id: Identifier
    model_config_revision: Identifier
    model_name: Identifier
    epoch_id: Identifier
    role: AgentRunRole = "developer"
    instruction_revision: Literal["agent-r2"] = "agent-r2"
    tool_protocol_revision: AgentToolProtocolRevision
    secret_version_ref: EngineeringRef | None = None
    reasoning_effort: ReasoningEffort | None = None
    service_tier: ServiceTier | None = None
    max_duration_seconds: int | None = Field(default=None, strict=True, ge=1, le=86400)
    max_no_progress_calls: int = Field(default=8, strict=True, ge=2, le=16)
    max_output_tokens: int = Field(strict=True, ge=1, le=1000000)
    per_request_cost_upper_bound: Amount | None = None

    @model_validator(mode="after")
    def check_secret_reference(self):
        if self.secret_version_ref is not None:
            expect_kind(self.secret_version_ref, "secret_version")
        return self


class DevelopmentHandoff(Contract):
    """开发会话交接结果：候选冻结确认后填 candidate_ready 与 workspace_submit_candidate 返回的 operation_id。"""

    reason: Literal["candidate_ready", "human_decision_required", "no_progress", "continue_required"]
    summary: str = Field(min_length=1, max_length=2048)
    next_action: str = Field(min_length=1, max_length=1024)
    candidate_operation_id: Identifier | None = Field(
        default=None,
        description="仅 reason='candidate_ready' 时填写 workspace_submit_candidate 返回的 operation_id（如 workspace-candidate-...）。",
    )

    @model_validator(mode="after")
    def check_candidate(self):
        if (self.reason == "candidate_ready") != (self.candidate_operation_id is not None):
            raise ValueError("agent_handoff_candidate_required")
        return self


class CoordinatorHandoff(Contract):
    """协调者交接结果：初始分工填 plan，复核提案填 proposal_decision，其余留空。"""

    reason: Literal["plan_ready", "human_decision_required", "rework_suggested", "proposal_decided"]
    summary: str = Field(min_length=1, max_length=2048)
    next_action: str = Field(min_length=1, max_length=1024)
    plan: WorkPlan | None = None
    proposal_decision: InterfaceChangeDecision | None = None

    @model_validator(mode="after")
    def check_plan(self):
        if (self.reason == "plan_ready") != (self.plan is not None):
            raise ValueError("coordinator_handoff_plan_required")
        if (self.reason == "proposal_decided") != (self.proposal_decision is not None):
            raise ValueError("coordinator_handoff_proposal_decision_required")
        return self


class ReadonlyRuntimeInput(Contract):
    """每次分析或调查创建独立会话，崩溃恢复沿用同一 Run。"""

    analysis_id: Identifier | None = None
    incident_id: Identifier | None = None
    session_id: Identifier
    run_id: Identifier
    expected_session_version: Literal[0] = 0
    committed_history: EngineeringRef

    @model_validator(mode="after")
    def check_owner(self):
        if (self.analysis_id is None) == (self.incident_id is None):
            raise ValueError("readonly_owner_required")
        expect_kind(self.committed_history, "history")
        if self.committed_history.object_id != self.session_id or self.committed_history.revision != "0":
            raise ValueError("agent_history_boundary_mismatch")
        return self


class ReadonlyContext(Contract):
    project_id: Identifier
    input_digest: Digest
    tool_names: tuple[Identifier, ...]
    permission_revision: Revision
    budget_limit: Amount
    budget_currency: Literal["USD", "CNY"]


class RuntimeStartRequest(Contract):
    """Internal registration input; durable workflow parameters use RuntimeInput refs."""

    runtime_input: RuntimeInput | ReadonlyRuntimeInput
    context: ContextPackage | ReadonlyContext
    policy: RunPolicy

    @property
    def owner_ids(self):
        incoming = self.runtime_input
        if isinstance(incoming, ReadonlyRuntimeInput):
            return {"analysis_id": incoming.analysis_id, "incident_id": incoming.incident_id}
        return {"task_id": incoming.task_id}

    @model_validator(mode="after")
    def check_binding(self):
        runtime_input, context = self.runtime_input, self.context
        declarations = NAMED_TOOL_PROTOCOLS[self.policy.tool_protocol_revision]
        if isinstance(runtime_input, ReadonlyRuntimeInput):
            role = "deployment_planner" if runtime_input.analysis_id else "operator"
            if (not isinstance(context, ReadonlyContext) or self.policy.role != role
                    or any(tool.role != role or not tool.read_only for tool in declarations)
                    or context.tool_names != tuple(tool.action for tool in declarations)):
                raise ValueError("readonly_tool_protocol_binding_invalid")
            return self
        if not isinstance(context, ContextPackage) or self.policy.role in {"deployment_planner", "operator"}:
            raise ValueError("agent_owner_mismatch")
        if (runtime_input.run_id != context.run_id
                or runtime_input.context_package.object_id != context.context_id
                or runtime_input.context_package.revision != context.context_revision
                or runtime_input.input_set != context.input_set_ref
                or runtime_input.committed_history != context.starting_history_ref):
            raise ValueError("runtime_context_binding_mismatch")
        declared_actions = tuple(tool.action for tool in declarations)
        required_actions = tuple(action for action in declared_actions if action not in WEB_TOOL_ACTIONS)
        actual_required = tuple(action for action in context.tool_names if action not in WEB_TOOL_ACTIONS)
        if (any(self.policy.role != tool.role for tool in declarations)
                or actual_required != required_actions
                or any(action not in declared_actions for action in context.tool_names)):
            raise ValueError("agent_tool_protocol_binding_invalid")
        if (context.verification is not None) != (self.policy.role == "verifier"):
            raise ValueError("verification_context_binding_invalid" if context.verification is not None
                             else "verification_context_required")
        if (context.review is not None) != (self.policy.role == "reviewer"):
            raise ValueError("review_context_binding_invalid" if context.review is not None
                             else "review_context_required")
        return self
