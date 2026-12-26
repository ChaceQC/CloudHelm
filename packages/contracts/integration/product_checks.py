"""任务级集成验收契约。发布验证已拆出至 packages.contracts.releases.validations。"""

from typing import Literal

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.releases.compose import ComposeRuntimeInput, ServiceConfigRequirement
from packages.contracts.workspaces.git import GitObjectId


class FinalCheckRequest(Contract):
    expected_version: Revision
    entry_id: Identifier
    attempt_id: Identifier


class CandidateConfiguration(Contract):
    commit: GitObjectId
    compose_path: str
    inputs: tuple[ComposeRuntimeInput, ...]
    config_manifest: tuple[ServiceConfigRequirement, ...] = ()


class ProductCheck(Contract):
    command_id: Identifier
    operation_id: Identifier
    project_id: Identifier
    task_id: Identifier
    subject_id: Identifier
    request: FinalCheckRequest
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


class CheckStatus(Contract):
    run: ProductCheck | None
