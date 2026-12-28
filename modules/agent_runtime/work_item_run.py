"""解析已登记的工作项输入，并生成当前 Run 使用的工作项规格。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import Connection

from modules.common.errors import TaskBoundaryError
from modules.sandboxes.preview_environments import work_item_environment_ready
from modules.tasks.guards import read_declaration
from modules.tasks.records import read_registered_reference, reference_key
from modules.tasks.tables import task_inputs
from modules.tasks.work_dependencies import require_current_dependencies
from modules.tasks.writable_paths import (
    DEFAULT_PROTECTED_GLOBS,
    assigned_paths,
    is_glob_allowed,
    read_writable_policy,
)
from modules.workspaces.handoff_gates import read_returned_handoff_spec
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.facts import AcceptanceMetadata, EvidenceMetadata, InputSetMetadata
from packages.contracts.tasks.requests import TaskDeclaration
from packages.contracts.tasks.work_items import WorkItemRequirements, WorkItemRunSpec
from packages.contracts.workspaces.git import WorkspaceBinding

@dataclass(frozen=True, slots=True)
class WorkItemRunInputs:
    declaration: TaskDeclaration
    input_set_ref: EngineeringRef
    acceptance: AcceptanceMetadata
    requirements: WorkItemRequirements


def _validate_work_item_requirements(raw: Any) -> WorkItemRequirements:
    try:
        return WorkItemRequirements.model_validate(raw)
    except ValidationError:
        raise TaskBoundaryError("agent_work_item_requirements_invalid") from None


def _requested_writable_globs(raw_requirements: Any) -> Sequence[Any] | None:
    if not isinstance(raw_requirements, Mapping):
        return None
    globs = raw_requirements.get("writable_globs")
    if globs is None and isinstance(raw_requirements.get("subagent"), Mapping):
        globs = raw_requirements["subagent"].get("writable_globs")
    if globs is None:
        return None
    if not isinstance(globs, Sequence) or isinstance(globs, (str, bytes)):
        raise TaskBoundaryError("workspace_path_not_assigned")
    return globs or None


def _constrain_writable_globs(
    requested: Sequence[Any],
    project_globs: tuple[str, ...],
    protected_globs: tuple[str, ...],
) -> tuple[str, ...]:
    validated: list[str] = []
    seen: set[str] = set()
    for pattern in requested:
        if not isinstance(pattern, str) or not is_glob_allowed(pattern, project_globs, protected_globs):
            raise TaskBoundaryError("workspace_path_not_assigned")
        key = pattern.casefold()
        if key not in seen:
            seen.add(key)
            validated.append(pattern)
    return tuple(validated)


def read_work_item_run_inputs(
    connection: Connection, task: Mapping[str, Any], item: Mapping[str, Any], *, role="developer",
) -> WorkItemRunInputs:
    """解析当前任务输入并统一核对工作项声明的前置依赖。"""
    _ = role
    current = connection.execute(select(task_inputs.c.input_set_key, task_inputs.c.source_key).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )).one_or_none()
    if current is None:
        raise TaskBoundaryError("agent_input_not_current")
    project_id = task["project_id"]
    declaration = read_declaration(connection, task)
    inputs = read_registered_reference(connection, project_id, current.input_set_key)
    if not isinstance(inputs.metadata, InputSetMetadata):
        raise TaskBoundaryError("registered_input_set_required")
    refs = inputs.metadata.input_set.references
    if (current.source_key != reference_key(project_id, declaration.source_ref)
            or any(ref not in refs for ref in (
                declaration.requirement_ref, declaration.acceptance_assets_ref, declaration.source_ref))):
        raise TaskBoundaryError("agent_context_input_mismatch")

    read_registered_reference(connection, project_id, declaration.requirement_ref)
    read_registered_reference(connection, project_id, declaration.source_ref)
    acceptance = read_registered_reference(connection, project_id, declaration.acceptance_assets_ref).metadata
    if not isinstance(acceptance, AcceptanceMetadata) or acceptance.method_ref not in refs:
        raise TaskBoundaryError("agent_context_input_mismatch")
    read_registered_reference(connection, project_id, acceptance.method_ref)

    requirements = _validate_work_item_requirements(item["run_requirements_json"])
    require_current_dependencies(connection, task["task_id"], requirements)
    for prerequisite in requirements.prerequisites:
        try:
            metadata = read_registered_reference(connection, project_id, prerequisite.evidence_ref).metadata
        except TaskBoundaryError:
            metadata = None
        if (not isinstance(metadata, EvidenceMetadata) or metadata.role != "work_item_dependency"
                or metadata.evidence.result != "passed" or metadata.evidence.subject_ref != prerequisite.subject_ref
                or metadata.evidence.input_set_ref != inputs.reference
                or prerequisite.kind == "environment" and not work_item_environment_ready(
                    connection, task, prerequisite.subject_ref)):
            raise TaskBoundaryError(
                "agent_work_item_dependency_unsatisfied",
                object_ids=(prerequisite.subject_ref.object_id,),
            )
    return WorkItemRunInputs(declaration, inputs.reference, acceptance, requirements)


def build_work_item_run_spec(
    connection: Connection, item: Mapping[str, Any], inputs: WorkItemRunInputs, workspace: WorkspaceBinding | None,
) -> WorkItemRunSpec:
    """按已登记策略与子 Agent 可写范围约束生成当前 Run 的工作项规格。"""
    writable_globs: tuple[str, ...] = ()
    protected_globs = DEFAULT_PROTECTED_GLOBS
    raw_requirements = item.get("run_requirements_json")
    is_subagent = isinstance(raw_requirements, Mapping) and bool(raw_requirements.get("subagent"))
    if workspace is not None:
        project_globs, protected_globs = read_writable_policy(connection, workspace.project_id, inputs.declaration)
        requested = _requested_writable_globs(raw_requirements)
        writable_globs = (
            _constrain_writable_globs(requested, project_globs, protected_globs)
            if requested is not None
            else assigned_paths(project_globs, None)
        )
    handoff = (
        None if (workspace is None or is_subagent)
        else read_returned_handoff_spec(connection, workspace)
    )
    return WorkItemRunSpec(
        goal=item["goal"],
        acceptance_method_ref=inputs.acceptance.method_ref,
        required_check_ids=inputs.acceptance.required_check_ids,
        prerequisites=inputs.requirements.prerequisites,
        workspace=workspace,
        writable_globs=writable_globs,
        protected_globs=protected_globs,
        dependency_candidates=inputs.requirements.dependency_candidates,
        handoff=handoff,
    )
