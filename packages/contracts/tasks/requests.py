"""Public Task declarations and command inputs; trusted facts are never API inputs."""

import re
from typing import Annotated, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import EngineeringRef, expect_kind
from packages.contracts.identity.auth import canonical_decimal
from packages.contracts.projects.sources import normalize_target_branch
from packages.contracts.tasks.facts import WritableGlob

TASK_CREATE_SCHEMA = "task-create-r1"
TASK_EVENT_SCHEMA = "task-event-r1"
PublicTitle = Annotated[str, Field(min_length=1, max_length=160)]
PublicGoal = Annotated[str, Field(min_length=1, max_length=4096)]
BudgetAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$", max_length=25),
]

_FENCE_ONLY_RE = re.compile(r"^(?:`{3,}|~{3,})[A-Za-z0-9_+-]*$")
_RULE_ONLY_RE = re.compile(r"^[-*_]{3,}$")
_MD_PREFIX_PATTERNS = (
    re.compile(r"^`{3,}\s*"),
    re.compile(r"^#{1,6}\s*"),
    re.compile(r"^>+\s*"),
    re.compile(r"^[-*+]\s+(?:\[[ xX]\]\s+)?"),
    re.compile(r"^\d+\.(?!\d)\s*"),
    re.compile(r"^\d+[)）、]\s*"),
)
_SENTENCE_END_PUNCT = frozenset("。！？.!?")
_CLAUSE_PUNCT = frozenset(";；，,")
_TITLE_MAX_AUTO_LEN = 40
_TITLE_PUNCT_MIN = 12
_TITLE_PUNCT_MAX = 44


def _strip_markdown_line(line: str) -> str:
    cleaned = line.strip()
    if not cleaned or _FENCE_ONLY_RE.fullmatch(cleaned) or _RULE_ONLY_RE.fullmatch(cleaned):
        return ""
    while cleaned:
        updated = cleaned
        for pattern in _MD_PREFIX_PATTERNS:
            updated = pattern.sub("", updated, count=1).lstrip()
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if _FENCE_ONLY_RE.fullmatch(cleaned) or _RULE_ONLY_RE.fullmatch(cleaned):
        return ""
    return cleaned


def _truncate_natural_title(text: str) -> str:
    if len(text) <= _TITLE_MAX_AUTO_LEN:
        return text[:160]
    upper = min(len(text), _TITLE_PUNCT_MAX)
    for idx in range(_TITLE_PUNCT_MIN, upper):
        ch = text[idx]
        if ch in _SENTENCE_END_PUNCT:
            if ch == "." and idx + 1 < len(text) and text[idx + 1].isalnum():
                continue
            cut = text[:idx].rstrip(" 。！？.!?;；，,")
            if cut:
                return cut[:160]
    for idx in range(upper - 1, _TITLE_PUNCT_MIN - 1, -1):
        if text[idx] in _CLAUSE_PUNCT:
            cut = text[:idx].rstrip(" 。！？.!?;；，,")
            if cut:
                return cut[:160]
    prefix = text[:_TITLE_MAX_AUTO_LEN].rstrip()
    return ((prefix or text[:_TITLE_MAX_AUTO_LEN]) + "…")[:160]


def derive_task_title_from_goal(goal: str) -> str:
    """从任务目标文本提取简洁标题：去除常见 Markdown 行首标记，并在自然标点处截断。"""
    normalized = (goal or "").replace("\x00", "")
    candidate = ""
    for raw_line in normalized.splitlines():
        stripped = _strip_markdown_line(raw_line)
        if stripped:
            candidate = stripped
            break
    if not candidate:
        candidate = re.sub(r"\s+", " ", normalized).strip()
    if not candidate:
        return "未命名任务"
    return _truncate_natural_title(candidate)


class TaskBudget(Contract):
    """A declared spending ceiling, not a reservation or a known actual charge."""

    amount: BudgetAmount
    currency: Literal["USD", "CNY"]

    @field_validator("amount")
    @classmethod
    def normalize_amount(cls, value: str) -> str:
        return canonical_decimal(value)


TaskWorkflowMode = Literal["full", "code_only"]
TaskAfterCodeAction = Literal["merge", "keep_candidate"]
TaskReleaseMode = Literal["inherit", "manual", "pack_only", "deploy"]
TaskWorkflowStage = Literal["start", "develop", "verify", "merge", "release", "deploy"]


class TaskWorkflowPolicy(Contract):
    """单任务流程裁剪策略：控制代码产出后是否合入、是否构建验收及交付终点覆写。"""

    mode: TaskWorkflowMode = "full"
    after_code: TaskAfterCodeAction = "merge"
    run_build: bool = True
    run_acceptance: bool = True
    release_mode: TaskReleaseMode = "inherit"
    deployment_binding_ids: tuple[Identifier, ...] | None = Field(default=None, max_length=32)

    @property
    def skips_build(self) -> bool:
        return not self.run_build and not self.run_acceptance

    @property
    def keeps_candidate(self) -> bool:
        return self.after_code == "keep_candidate"

    @model_validator(mode="after")
    def normalize_and_validate(self):
        fields_set = self.model_fields_set
        if self.mode == "code_only":
            if "run_acceptance" not in fields_set:
                object.__setattr__(self, "run_acceptance", False)
            if "run_build" not in fields_set:
                object.__setattr__(self, "run_build", bool(self.run_acceptance))
            if "release_mode" not in fields_set:
                object.__setattr__(self, "release_mode", "manual")
        if self.after_code == "keep_candidate":
            if "release_mode" not in fields_set:
                object.__setattr__(self, "release_mode", "manual")
            if self.release_mode != "manual":
                raise ValueError("workflow_keep_candidate_forbids_release")
            if "run_acceptance" not in fields_set:
                object.__setattr__(self, "run_acceptance", False)
            if "run_build" not in fields_set:
                object.__setattr__(self, "run_build", False)
        if not self.run_build and "run_acceptance" not in fields_set:
            object.__setattr__(self, "run_acceptance", False)
        if self.run_acceptance and not self.run_build:
            raise ValueError("workflow_acceptance_requires_build")
        if not self.run_build:
            if "release_mode" not in fields_set:
                object.__setattr__(self, "release_mode", "manual")
            elif self.release_mode in {"pack_only", "deploy"}:
                raise ValueError("workflow_release_requires_build")
        if self.deployment_binding_ids is not None:
            if len(set(self.deployment_binding_ids)) != len(self.deployment_binding_ids):
                raise ValueError("duplicate_deployment_binding_ids")
            if self.release_mode != "deploy":
                raise ValueError("workflow_deployment_bindings_require_deploy")
        return self


def resolve_workflow_stages(
    workflow: TaskWorkflowPolicy,
    *,
    policy_release: str | None = None,
    include_deploy: bool = False,
    has_deploy_targets: bool = False,
) -> tuple[TaskWorkflowStage, ...]:
    """根据任务流程策略与交付配置计算本次任务实际包含的阶段顺序。"""
    stages: list[TaskWorkflowStage] = ["start", "develop"]
    if workflow.run_build or workflow.run_acceptance:
        stages.append("verify")
    if workflow.after_code == "merge":
        stages.append("merge")
    auto_release = (
        workflow.after_code == "merge"
        and workflow.run_build
        and workflow.release_mode != "manual"
        and (
            workflow.release_mode in {"pack_only", "deploy"}
            or (policy_release is not None and policy_release != "manual")
            or (policy_release is None and workflow.mode != "code_only")
        )
    )
    if auto_release:
        stages.append("release")
        deploy_enabled = (
            workflow.release_mode == "deploy"
            or (workflow.release_mode == "inherit" and has_deploy_targets)
        )
        if include_deploy and deploy_enabled and (has_deploy_targets or bool(workflow.deployment_binding_ids)):
            stages.append("deploy")
    return tuple(stages)


class TaskDeclaration(Contract):
    title: PublicTitle
    goal: PublicGoal
    requirement_ref: EngineeringRef
    acceptance_assets_ref: EngineeringRef
    source_ref: EngineeringRef
    source_prefix: str | None = Field(default=None, max_length=1024)
    target_branch: str | None = Field(default=None, max_length=200)
    budget: TaskBudget
    resource_scope_ref: EngineeringRef
    human_test_policy_ref: EngineeringRef
    workflow: TaskWorkflowPolicy = Field(default_factory=TaskWorkflowPolicy)

    @field_validator("target_branch")
    @classmethod
    def check_branch(cls, value):
        return normalize_target_branch(value) if value is not None else None

    @model_validator(mode="after")
    def check_references(self):
        for field, kind in (
            ("requirement_ref", "requirement"),
            ("acceptance_assets_ref", "acceptance_assets"),
            ("source_ref", "source"),
            ("resource_scope_ref", "policy"),
            ("human_test_policy_ref", "policy"),
        ):
            expect_kind(getattr(self, field), kind)
        commit = self.source_ref.revision
        if len(commit) not in {40, 64} or any(char not in "0123456789abcdef" for char in commit):
            raise ValueError("full_source_commit_required")
        if not self.title.strip() or not self.goal.strip():
            raise ValueError("task_goal_required")
        return self


class CreateTaskRequest(Contract):
    expected_project_revision: Revision
    declaration: TaskDeclaration


class StartTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class PauseTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class ResumeTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class CompleteTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class AcceptWorkItemResultRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision
    work_item_id: Identifier
    expected_work_item_revision: Revision
    expected_candidate_id: Identifier
    report_id: Identifier | None = None
    build_operation_id: Identifier | None = None
    merge_attempt_id: Identifier | None = None
    candidate_only: StrictBool = False
    input_set_ref: EngineeringRef

    @model_validator(mode="after")
    def check_input_set(self):
        expect_kind(self.input_set_ref, "input_set")
        if (
            self.report_id is None
            and self.build_operation_id is None
            and self.merge_attempt_id is None
            and not self.candidate_only
        ):
            raise ValueError("work_item_acceptance_evidence_required")
        if self.candidate_only and (
            self.report_id is not None
            or self.build_operation_id is not None
            or self.merge_attempt_id is not None
        ):
            raise ValueError("work_item_acceptance_evidence_conflict")
        return self


class CancelTaskRequest(Contract):
    expected_version: Revision
    expected_control_revision: Revision
    cancel_reason: Identifier


class ReconcileTaskRequest(Contract):
    """Reinspect existing facts; this does not authorize new physical operations."""

    expected_version: Revision
    expected_control_revision: Revision
    purpose: Literal["completion", "cancellation"]


class DeleteTaskRequest(Contract):
    """Soft-delete a Task once no active Run, environment, reservation, or Release dependency remains."""

    expected_version: Revision
    expected_control_revision: Revision
    expected_input_validity_revision: Revision


class UpdateTaskMetadataRequest(Contract):
    """更新任务展示标题或置顶状态，不修改任务运行状态与控制修订。"""

    expected_version: Revision
    title: PublicTitle | None = None
    pinned: StrictBool | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value or not value.strip():
            raise ValueError("task_title_required")
        return value.strip()

    @model_validator(mode="after")
    def check_nonempty_update(self):
        if self.title is None and self.pinned is None:
            raise ValueError("task_metadata_update_empty")
        return self


TaskCommandRequest = (
    CreateTaskRequest | StartTaskRequest | PauseTaskRequest | ResumeTaskRequest | CompleteTaskRequest
    | AcceptWorkItemResultRequest | CancelTaskRequest | ReconcileTaskRequest | DeleteTaskRequest
    | UpdateTaskMetadataRequest
)


class ProjectDevelopment(Contract):
    title: PublicTitle | None = None
    goal: PublicGoal
    budget: TaskBudget
    resource_policy: Literal["project-development"]
    human_test: Literal["required", "disabled"]
    skip_allowed: bool = False
    workflow: TaskWorkflowPolicy = Field(default_factory=TaskWorkflowPolicy)

    @field_validator("title", mode="before")
    @classmethod
    def normalize_blank_title(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def fill_default_title(self):
        if not self.goal.strip():
            raise ValueError("task_goal_required")
        if self.title is None or not self.title.strip():
            object.__setattr__(self, "title", derive_task_title_from_goal(self.goal))
        else:
            object.__setattr__(self, "title", self.title.strip())
        return self


class CreateProjectTask(ProjectDevelopment):
    expected_project_revision: Revision
    source_ref: EngineeringRef
    follow_latest: bool = Field(default=False, strict=True)
    writable_globs: tuple[WritableGlob, ...] = Field(default=("**/*",), min_length=1, max_length=128)
    target_branch: str | None = Field(default=None, min_length=1, max_length=200)
