"""桌面端提交已选输入。构建参数、验证结论和发布证据只能由执行端产生。"""

from typing import Literal

from packages.contracts.p0.decision_common import Contract, Identifier, Revision
from packages.contracts.p1.compose_contracts import RuntimeInput
from packages.contracts.p1.delivery_requests import CreateReleaseRequest
from packages.contracts.p1.workspace_git import GitObjectId


class FinalCheckRequest(Contract):
    expected_version: Revision
    entry_id: Identifier
    attempt_id: Identifier


class ReleaseCheckRequest(Contract):
    expected_version: Revision
    report_id: Identifier
    resource_task_id: Identifier | None
    expected_project_revision: Revision


class CandidateConfiguration(Contract):
    commit: GitObjectId
    compose_path: str
    inputs: tuple[RuntimeInput, ...]


class ProductCheck(Contract):
    command_id: Identifier
    project_id: Identifier
    task_id: Identifier
    subject_id: Identifier
    request: FinalCheckRequest | ReleaseCheckRequest
    sequence: Revision = 1
    state: Literal["queued", "running", "succeeded", "failed", "unknown"] = "queued"
    stage: Identifier = "queued"
    build_operation_id: Identifier | None = None
    configuration: CandidateConfiguration | None = None
    reservation_id: Identifier | None = None
    report_id: Identifier | None = None
    reason_code: Identifier | None = None
    passed_count: Revision | None = None
    failed_count: Revision | None = None
    release_request: CreateReleaseRequest | None = None
    resource_task_id: Identifier | None = None


class CheckStatus(Contract):
    run: ProductCheck | None
