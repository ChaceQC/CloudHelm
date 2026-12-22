"""故障建单时的只读诊断和用户另行启动的模型调查。"""

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.project_descriptor import ServiceKey
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p2.model_usage import SafeIdentifier

RequestedAction = Literal["request_restart", "request_repair"]


class InvestigationRequest(Contract):
    budget: TaskBudget
    model_config_id: SafeIdentifier | None = None
    model_name: SafeIdentifier | None = None


class DiagnosisReport(Contract):
    generated_at: UtcTimestamp
    release_id: Identifier | None
    evidence: tuple[str, ...]
    inferences: tuple[str, ...]
    unknowns: tuple[str, ...]
    suggestions: tuple[str, ...]
    recommendation: Literal["inspect_entry", "request_restart", "request_repair", "inspect"]


class InvestigationView(Contract):
    incident_id: Identifier
    task_id: Identifier | None
    budget: TaskBudget | None
    report: DiagnosisReport
    run_id: Identifier | None
    run_state: Literal["queued", "running", "succeeded", "failed", "interrupted"] | None
    reason_code: Identifier | None
    agent_summary: str | None
    agent_requested_action: RequestedAction | None
    can_start: bool


class InvestigationRead(Contract):
    """故障和环境由调查任务指定。"""


class EvidenceRead(Contract):
    service: ServiceKey


class OperatorHandoff(Contract):
    """运维 Agent 可提出申请，由有权限的用户核实现场后另行提交。"""

    evidence: str = Field(min_length=1, max_length=512)
    inferences: str = Field(min_length=1, max_length=512)
    unknowns: str = Field(min_length=1, max_length=512)
    suggestions: str = Field(min_length=1, max_length=512)
    requested_action: RequestedAction | None = None
