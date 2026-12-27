"""多 Agent 开发中途的接口变更提案、裁决、通知与人工处理契约。"""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.tasks.facts import WritableGlob
from packages.contracts.tasks.work_plan import AssignmentKey, ContractText

WorkItemKey = AssignmentKey
ProposalKey = Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
InterfaceProposalState = Literal["open", "reviewing", "approved", "rejected", "escalated", "superseded"]
InterfaceNoticeState = Literal["pending", "delivered", "acknowledged"]
InterfaceEffectKind = Literal["modify", "recheck", "unchanged"]


class InterfacePathGrant(Contract):
    work_item_key: WorkItemKey
    globs: tuple[WritableGlob, ...] = Field(min_length=1, max_length=8)


class InterfacePathTransfer(Contract):
    from_key: WorkItemKey
    to_key: WorkItemKey
    pattern: WritableGlob

    @model_validator(mode="after")
    def check_distinct_keys(self):
        if self.from_key == self.to_key:
            raise ValueError("interface_path_transfer_same_key")
        return self


class InterfaceWorkItemEffect(Contract):
    key: WorkItemKey
    effect: InterfaceEffectKind
    guidance: str = Field(default="", max_length=1024)


class ProposeInterfaceChange(Contract):
    proposal_key: ProposalKey
    title: str = Field(min_length=1, max_length=160, pattern=r"\S")
    rationale: str = Field(min_length=1, max_length=2048, pattern=r"\S")
    proposed_contract_delta: str = Field(min_length=1, max_length=4096, pattern=r"\S")
    requested_writable_globs: tuple[WritableGlob, ...] = Field(default=(), max_length=8)
    requested_path_transfers: tuple[InterfacePathTransfer, ...] = Field(default=(), max_length=4)
    affected_keys: tuple[WorkItemKey, ...] = Field(default=(), max_length=8)
    breaking_change: bool = False


class AwaitInterfaceProposal(Contract):
    proposal_id: Identifier


class ListInterfaceProposals(Contract):
    state: Literal["all", "open", "decided"] = "all"


class InterfaceChangeDecision(Contract):
    proposal_id: Identifier
    outcome: Literal["approved", "rejected", "human_decision_required"]
    updated_contract: ContractText | None = None
    path_grants: tuple[InterfacePathGrant, ...] = Field(default=(), max_length=8)
    path_transfers: tuple[InterfacePathTransfer, ...] = Field(default=(), max_length=8)
    work_item_effects: tuple[InterfaceWorkItemEffect, ...] = Field(default=(), max_length=8)
    summary: str = Field(min_length=1, max_length=1024, pattern=r"\S")
    next_action: str = Field(min_length=1, max_length=512, pattern=r"\S")

    @model_validator(mode="after")
    def check_decision(self):
        if self.outcome == "approved" and self.updated_contract is None:
            raise ValueError("interface_proposal_updated_contract_required")
        if len({item.work_item_key for item in self.path_grants}) != len(self.path_grants):
            raise ValueError("interface_proposal_duplicate_grant_key")
        if len({item.key for item in self.work_item_effects}) != len(self.work_item_effects):
            raise ValueError("interface_proposal_duplicate_effect_key")
        return self


class InterfaceChangeProposalView(Contract):
    proposal_id: Identifier
    task_id: Identifier
    declaration_id: Identifier
    proposer_work_item_id: Identifier
    proposer_session_id: Identifier
    proposer_run_id: Identifier
    proposer_key: WorkItemKey
    proposal_key: ProposalKey
    base_plan_revision: Revision
    base_contract_revision: Revision
    control_revision: Revision
    input_validity_revision: Revision
    title: str = Field(min_length=1, max_length=160)
    rationale: str = Field(min_length=1, max_length=2048)
    proposed_contract_delta: str = Field(min_length=1, max_length=4096)
    requested_writable_globs: tuple[WritableGlob, ...] = Field(default=(), max_length=8)
    requested_path_transfers: tuple[InterfacePathTransfer, ...] = Field(default=(), max_length=4)
    affected_keys: tuple[WorkItemKey, ...] = Field(default=(), max_length=8)
    breaking_change: bool = False
    state: InterfaceProposalState
    coordinator_run_id: Identifier | None = None
    decision: InterfaceChangeDecision | None = None
    applied_command_id: Identifier | None = None
    decided_at: UtcTimestamp | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class InterfaceChangeNoticeView(Contract):
    notice_id: Identifier
    proposal_id: Identifier
    task_id: Identifier
    recipient_work_item_id: Identifier
    recipient_key: WorkItemKey
    effect: InterfaceEffectKind
    guidance: str = Field(default="", max_length=1024)
    summary: str = Field(min_length=1, max_length=1024)
    next_action: str = Field(min_length=1, max_length=512)
    contract_revision: Revision
    writable_globs_changed: bool = False
    state: InterfaceNoticeState
    delivered_run_id: Identifier | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class InterfaceProposalListView(Contract):
    task_id: Identifier
    proposals: tuple[InterfaceChangeProposalView, ...] = Field(default=(), max_length=64)
    truncated: bool = False


class ResolveInterfaceProposalRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    decision: InterfaceChangeDecision


class InterfaceProposalEvent(Contract):
    proposal_id: Identifier
    task_id: Identifier
    proposer_work_item_id: Identifier
    proposer_key: WorkItemKey
    state: InterfaceProposalState
    base_contract_revision: Revision
    new_contract_revision: Revision | None = None
    outcome: Literal["approved", "rejected", "human_decision_required"] | None = None
    affected_keys: tuple[WorkItemKey, ...] = Field(default=(), max_length=16)
    summary: str | None = Field(default=None, max_length=1024)
    escalation_reason: str | None = Field(default=None, max_length=256)
