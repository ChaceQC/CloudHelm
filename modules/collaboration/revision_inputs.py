"""登记用户确认的通用需求修订，沿用任务原有验收资产与方法生成新输入集合。"""

from __future__ import annotations

from modules.collaboration.command_support import TaskCommandContext
from modules.collaboration.facts import read_declaration
from modules.collaboration.project_inputs import RegisteredTaskInputs, _archive, _identity, _ref
from modules.collaboration.records import register_fact_source, validate_declaration_references
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from packages.contracts.p0.engineering_contracts import InputSet, input_set_digest
from packages.contracts.p1.task_facts import InputSetMetadata, RequirementMetadata, TaskFactSource
from packages.contracts.p1.task_requests import TaskDeclaration
from packages.contracts.p2.work_plan import RequirementRevision


def register_revision_inputs(
    context: TaskCommandContext,
    *,
    revision: RequirementRevision | None = None,
    goal: str | None = None,
) -> RegisteredTaskInputs:
    """在调用方事务内登记新一版 RequirementMetadata 与 InputSetMetadata。"""
    uow, actor, task = context.uow, context.actor, context.task
    statement = revision.goal if revision is not None else (goal or "")
    project_id = task["project_id"]
    resource = AuthoritativeResource(project_id, "project", project_id)
    management = authorize_current(uow, actor, resource, "project.manage")
    archive = authorize_current(uow, actor, resource, "fact.archive")

    previous = read_declaration(uow.connection, task)
    records = validate_declaration_references(uow.connection, project_id, previous)
    method_ref = records["acceptance_assets_ref"].metadata.method_ref

    revision_key = _identity(task["task_id"], context.envelope.command_id, statement)
    requirement = RequirementMetadata(statement=statement)
    requirement_ref = _ref("requirement", f"task-{task['task_id']}-requirement", revision_key, "projects", requirement)
    declaration = TaskDeclaration(
        title=previous.title,
        goal=statement,
        budget=previous.budget,
        requirement_ref=requirement_ref,
        acceptance_assets_ref=previous.acceptance_assets_ref,
        source_ref=previous.source_ref,
        resource_scope_ref=previous.resource_scope_ref,
        human_test_policy_ref=previous.human_test_policy_ref,
    )
    refs = (
        requirement_ref,
        previous.acceptance_assets_ref,
        previous.source_ref,
        previous.resource_scope_ref,
        previous.human_test_policy_ref,
        method_ref,
    )
    digest = input_set_digest(refs)
    inputs = InputSet(input_set_id="revision-input-" + digest[7:], references=refs, set_digest=digest)
    metadata = InputSetMetadata(input_set=inputs)
    input_ref = _ref("input_set", inputs.input_set_id, revision_key, "collaboration", metadata)

    sources = {}
    for domain in ("projects", "collaboration"):
        source = TaskFactSource(
            project_id=project_id,
            source_id=f"revision-{domain}-{revision_key}",
            producer_domain=domain,
            authority=domain,
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        )
        sources[domain] = register_fact_source(uow.connection, source, authorization=management.envelope)

    for ref, data, record_id in (
        (requirement_ref, requirement, requirement_ref.digest),
        (input_ref, metadata, digest),
    ):
        _archive(uow, project_id, sources[ref.authority], ref, data, record_id, archive)

    scope = records["resource_scope_ref"].metadata.resource_scope_ids[0]
    return RegisteredTaskInputs(declaration, input_ref, scope)
