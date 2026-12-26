"""故障建单时的只读诊断和用户另行启动的模型调查。"""

from typing import Literal

from pydantic import Field

from packages.contracts.agent.model_usage import SafeIdentifier
from packages.contracts.agent.sessions import ReadonlyAgentRunDetail
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.projects.descriptor import ServiceKey
from packages.contracts.tasks.requests import TaskBudget

RequestedAction = Literal["request_restart", "request_rollback", "request_repair"]


class InvestigationRequest(Contract):
    budget: TaskBudget
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, ge=1, le=1_000_000)


class InvestigationStarted(Contract):
    incident_id: Identifier
    run_id: Identifier
    response_id: Identifier | None = None


class DiagnosisReport(Contract):
    generated_at: UtcTimestamp
    release_id: Identifier | None
    evidence: tuple[str, ...]
    inferences: tuple[str, ...]
    unknowns: tuple[str, ...]
    suggestions: tuple[str, ...]
    recommendation: Literal["inspect_entry", "request_restart", "request_rollback", "request_repair", "inspect"]


class InvestigationRead(Contract):
    """调查只能读取已授权的故障和环境。"""


class EvidenceRead(Contract):
    service: ServiceKey


class OperatorHandoff(Contract):
    """运维 Agent 可提出申请，由有权限的用户核实现场后另行提交。"""

    evidence: str = Field(min_length=1, max_length=512)
    inferences: str = Field(min_length=1, max_length=512)
    unknowns: str = Field(min_length=1, max_length=512)
    suggestions: str = Field(min_length=1, max_length=512)
    requested_action: RequestedAction | None = None


class InvestigationRunItem(Contract):
    """单次故障调查运行的记录与实时结果摘要。"""

    response_id: Identifier
    command_id: Identifier
    origin: Literal["manual", "automatic"] = "manual"
    run_id: Identifier
    session_id: Identifier | None = None
    release_id: Identifier | None = None
    observation_id: Identifier | None = None
    budget: TaskBudget
    created_by: Identifier | None = None
    created_at: UtcTimestamp
    run: ReadonlyAgentRunDetail | None = None
    run_state: Literal["queued", "running", "succeeded", "failed", "interrupted"] | None = None
    reason_code: Identifier | None = None
    agent_summary: str | None = None
    agent_requested_action: RequestedAction | None = None


class InvestigationView(Contract):
    incident_id: Identifier
    report: DiagnosisReport
    can_start: bool
    budget: TaskBudget | None = None
    run: ReadonlyAgentRunDetail | None = None
    run_id: Identifier | None = None
    run_state: Literal["queued", "running", "succeeded", "failed", "interrupted"] | None = None
    reason_code: Identifier | None = None
    agent_summary: str | None = None
    agent_requested_action: RequestedAction | None = None
    latest_response_id: Identifier | None = None
    items: tuple[InvestigationRunItem, ...] = Field(default=(), max_length=64)
