"""登记分析或外部开发的六项输入，在调用方的事务内创建并绑定任务。"""

from dataclasses import dataclass
from pathlib import Path

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.input_commands import bind_initial_input_in_uow
from modules.collaboration.lifecycle_commands import create_task, start_task_in_uow
from modules.collaboration.records import register_fact_source
from modules.collaboration.reference_inputs import _archive, _ref, REQUIRED_CAPABILITIES
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.site_acceptance import load_handbook_assets
from modules.integration.node_acceptance import load_node_assets
from modules.projects.reference_assets import load_reference_assets
from packages.contracts.p0.engineering_contracts import InputSet, input_set_digest
from packages.contracts.p1.reference_requests import ReferenceTaskResult
from packages.contracts.p1.task_facts import (
    AcceptanceMetadata, HumanPolicyMetadata, InputSetMetadata, MethodMetadata, RequirementMetadata,
    ResourcePolicyMetadata, TaskFactSource,
)
from packages.contracts.p1.task_internal import BindInitialTaskInputRequest
from packages.contracts.p1.task_requests import CreateTaskRequest, StartTaskRequest, TaskDeclaration


@dataclass(frozen=True)
class ProjectChecks:
    name: str
    method: MethodMetadata
    check_ids: tuple[str, ...]


ANALYSIS_CHECKS = ProjectChecks("deployment-analysis", MethodMetadata(description=(
    "Hub 按登记提交核对每条发现的文件与行号、缺少的部署声明、建议文件范围和原文件差异。仅检查分析输出。"
)), ("deployment.structure", "deployment.sources", "deployment.missing", "deployment.changes"))


def project_checks(profile: str) -> ProjectChecks:
    root = Path(__file__).resolve().parents[2]
    if profile == "reference-notes":
        assets = load_reference_assets(root)
    else:
        load = load_node_assets if profile.startswith("node-pair-") else load_handbook_assets
        assets = load(profile, root)
    return ProjectChecks(profile, assets.method, assets.required_check_ids)


def register_project_inputs(uow, actor, project_id, revision, source_ref, checks, goal, paths, human_test):
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    archive = authorize_current(uow, actor, project, "fact.archive")
    name = checks.name
    method = _ref("method", name + "-method", revision, "integration", checks.method)
    sources = {}
    for domain in ("projects", "integration", "identity", "collaboration"):
        source = TaskFactSource(project_id=project_id, source_id=f"{name}-{domain}-{revision}",
            producer_domain=domain, authority=domain, principal=actor.principal, purpose="product", method_ref=method)
        sources[domain] = register_fact_source(uow.connection, source, authorization=manage.envelope)
    readonly = checks is ANALYSIS_CHECKS
    requirement = RequirementMetadata(statement=goal)
    assets = AcceptanceMetadata(required_check_ids=checks.check_ids, method_ref=method)
    resources = ResourcePolicyMetadata(resource_scope_ids=("deployment-read" if readonly else "project-development",),
        allowed_capabilities=("resource.read", "operation.query") if readonly else REQUIRED_CAPABILITIES,
        writable_paths=paths)
    human = HumanPolicyMetadata(is_completion_gate=human_test == "required", skip_allowed=False)
    requirement_ref = _ref("requirement", name + "-goal", revision, "projects", requirement)
    acceptance_id = "reference-acceptance-r1" if name == "reference-notes" else name + "-checks"
    acceptance_ref = _ref("acceptance_assets", acceptance_id, revision, "integration", assets)
    scope_ref = _ref("policy", name + "-resources", revision, "identity", resources)
    human_ref = _ref("policy", name + "-human", revision, "identity", human)
    refs = (requirement_ref, acceptance_ref, source_ref, scope_ref, human_ref, method)
    digest = input_set_digest(refs)
    value = InputSet(input_set_id=name + "-" + digest[7:], references=refs, set_digest=digest)
    metadata = InputSetMetadata(input_set=value)
    input_ref = _ref("input_set", value.input_set_id, revision, "collaboration", metadata)
    for ref, record in ((method, checks.method), (requirement_ref, requirement), (acceptance_ref, assets),
                        (scope_ref, resources), (human_ref, human), (input_ref, metadata)):
        _archive(uow, project_id, sources[ref.authority], ref, record, ref.object_id, archive)
    return input_ref, dict(requirement_ref=requirement_ref, acceptance_assets_ref=acceptance_ref,
                           source_ref=source_ref, resource_scope_ref=scope_ref, human_test_policy_ref=human_ref)


def create_bound_task(uow, actor, project_id, project_revision, command_id, source_ref, checks,
                      *, title, goal, budget, paths=(), human_test="disabled", mode="single", client=None):
    input_ref, refs = register_project_inputs(uow, actor, project_id, command_id, source_ref, checks, goal,
                                             paths, human_test)
    declaration = TaskDeclaration(title=title, goal=goal, budget=budget, **refs)
    result = create_task(uow, actor, project_id, CreateTaskRequest(expected_project_revision=project_revision,
        declaration=declaration, collaboration_mode=mode), "project-task-" + command_id, is_internal=checks is ANALYSIS_CHECKS)
    if result.status_code != 201:
        raise TaskBoundaryError(result.body.code, status_code=result.status_code)
    task = result.body
    bound = bind_initial_input_in_uow(uow, actor, task.task_id, BindInitialTaskInputRequest(
        expected_version=task.version, expected_input_validity_revision=task.input_validity_revision,
        expected_control_revision=task.control_revision, input_set_ref=input_ref), idempotency_key="bind-" + command_id)
    if bound.status_code != 200:
        raise TaskBoundaryError(bound.body.code, status_code=bound.status_code)
    task = bound.body
    if client is not None:
        started = start_task_in_uow(uow, actor, task.task_id, StartTaskRequest(
            expected_version=task.version, expected_input_validity_revision=task.input_validity_revision,
            expected_control_revision=task.control_revision), client, idempotency_key="start-" + command_id)
        if started.status_code != 202:
            raise TaskBoundaryError(started.body.code, status_code=started.status_code)
        task = started.body
    return ReferenceTaskResult(task=task, input_set_ref=input_ref)
