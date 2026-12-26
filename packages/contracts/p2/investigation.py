"""故障页展示初诊报告和当前调查的运行详情。"""

from typing import Literal

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.investigation import DiagnosisReport, RequestedAction
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p2.task_agent import ReadonlyAgentRunDetail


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
