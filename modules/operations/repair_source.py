"""登记经过核对的 Git 提交并构建独立修复任务声明与输入，不依赖原开发任务。"""

from __future__ import annotations

import hashlib

import rfc8785
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.project_inputs import ProjectChecks, REQUIRED_CAPABILITIES
from modules.collaboration.records import _store_reference, contract_digest, read_registered_reference, reference_key
from modules.collaboration.tables import task_fact_sources, task_inputs, task_reference_records
from modules.repositories.producer import source_import_producer_id
from modules.repositories.tables import repositories
from packages.contracts.common.references import EngineeringRef, InputSet, input_set_digest
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    DEFAULT_PROTECTED_GLOBS,
    HumanPolicyMetadata,
    InputSetMetadata,
    RegisteredReference,
    RequirementMetadata,
    ResourcePolicyMetadata,
    SourceMetadata,
    TaskFactSource,
    WEB_READ_CAPABILITY,
)
from packages.contracts.tasks.requests import TaskBudget, TaskDeclaration


def register_task_commit(db, project_id, repository_id, commit, observed_at, auth):
    """调用方已检查提交可读且属于目标仓库。相同项目和提交共用同一条来源记录。"""
    repo = repositories.c
    command = db.scalar(
        select(repo.registered_by_command_id).where(
            repo.project_id == project_id,
            repo.repository_id == repository_id,
        )
    )
    if not command:
        raise TaskBoundaryError("repair_repository_mismatch")
    producer = source_import_producer_id(command)
    metadata = SourceMetadata(commit=commit)
    ref = EngineeringRef(
        kind="source",
        object_id=repository_id,
        revision=commit,
        authority="projects",
        digest=contract_digest(metadata),
        digest_algorithm="sha256",
    )
    key = reference_key(project_id, ref)
    if db.scalar(select(task_reference_records.c.reference_key).where(task_reference_records.c.reference_key == key)):
        if read_registered_reference(db, project_id, ref).source_id != producer:
            raise TaskBoundaryError("repair_repository_mismatch")
        return ref
    identity = "managed-commit-" + key[7:]
    record = RegisteredReference(
        project_id=project_id,
        registration_id=identity,
        source_id=producer,
        source_record_id=identity,
        reference=ref,
        metadata=metadata,
        observed_at_utc=observed_at,
    )
    _store_reference(db, record, ref.digest, auth)
    return ref


def linked_declaration(db, envelope, auth, original, source_ref, *, target_branch, title, goal, budget=None):
    """为回合并或人工测试返工等关联任务登记独立需求，保留独立验收资产。"""
    project_id = envelope.scope.project_id
    previous = read_registered_reference(db, project_id, original.requirement_ref)
    identity = "linked-requirement-" + envelope.command_id
    metadata = RequirementMetadata(statement=goal)
    ref = EngineeringRef(
        kind="requirement",
        object_id=identity,
        revision="linked-requirement-r1",
        authority=previous.reference.authority,
        digest=contract_digest(metadata),
        digest_algorithm="sha256",
    )
    record = RegisteredReference(
        project_id=project_id,
        registration_id=identity,
        source_id=previous.source_id,
        source_record_id=identity,
        reference=ref,
        metadata=metadata,
        observed_at_utc=db.scalar(select(func.clock_timestamp())),
    )
    _store_reference(db, record, ref.digest, auth)
    effective_budget = budget if budget is not None else TaskBudget(amount="0", currency=original.budget.currency)
    return original.model_copy(
        update={
            "title": title[:160],
            "goal": goal,
            "requirement_ref": ref,
            "source_ref": source_ref,
            "budget": effective_budget,
            "target_branch": target_branch,
        }
    )


def _ensure_fact_source(db, source: TaskFactSource, auth) -> str:
    digest = contract_digest(source)
    db.execute(
        pg_insert(task_fact_sources)
        .values(
            project_id=source.project_id,
            source_id=source.source_id,
            source_json=source.model_dump(mode="json"),
            source_digest=digest,
            authorization_decision_id=auth.decision_id,
        )
        .on_conflict_do_nothing()
    )
    existing_digest = db.scalar(
        select(task_fact_sources.c.source_digest).where(
            task_fact_sources.c.project_id == source.project_id,
            task_fact_sources.c.source_id == source.source_id,
        )
    )
    if existing_digest != digest:
        raise TaskBoundaryError("fact_source_conflict", object_ids=(source.source_id,))
    return source.source_id


def _ensure_reference(db, project_id: str, source_id: str, ref: EngineeringRef, metadata, observed_at, auth) -> None:
    key = reference_key(project_id, ref)
    if db.scalar(select(task_reference_records.c.reference_key).where(task_reference_records.c.reference_key == key)):
        return
    identity = "repair-input-" + hashlib.sha256(rfc8785.dumps([project_id, key])).hexdigest()
    record = RegisteredReference(
        project_id=project_id,
        registration_id=identity,
        source_id=source_id,
        source_record_id=ref.object_id,
        reference=ref,
        metadata=metadata,
        observed_at_utc=observed_at,
    )
    _store_reference(db, record, ref.digest, auth)


def standalone_repair_declaration_and_inputs(
    db,
    actor,
    envelope,
    auth,
    project,
    source_ref: EngineeringRef,
    checks: ProjectChecks,
    *,
    target_branch: str,
    title: str,
    goal: str,
    budget: TaskBudget | None = None,
    budget_override: TaskBudget | None = None,
    rework_limit: int | None = None,
    delivery_id: str | None = None,
    writable_globs: tuple[str, ...] = (),
    protected_globs: tuple[str, ...] = DEFAULT_PROTECTED_GLOBS,
) -> tuple[TaskDeclaration, EngineeringRef]:
    """基于当前项目策略与线上提交的项目描述构建独立修复任务声明与六项输入，绝不依赖原 Task。"""
    project_id = envelope.scope.project_id
    revision = envelope.command_id
    observed_at = db.scalar(select(func.clock_timestamp()))
    name = f"repair-{checks.name}"

    def _ref(kind: str, object_id: str, authority: str, metadata) -> EngineeringRef:
        return EngineeringRef(
            kind=kind,
            object_id=object_id,
            revision=revision,
            authority=authority,
            digest=contract_digest(metadata),
            digest_algorithm="sha256",
        )

    method_ref = _ref("method", f"{name}-method", "integration", checks.method)
    sources = {}
    for domain in ("projects", "integration", "identity", "collaboration"):
        fact_source = TaskFactSource(
            project_id=project_id,
            source_id=f"{name}-{domain}-{revision}",
            producer_domain=domain,
            authority=domain,
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        )
        sources[domain] = _ensure_fact_source(db, fact_source, auth)

    goal_notes: list[str] = [goal]
    if delivery_id:
        goal_notes.append(f"关联交付：{delivery_id}")
    if rework_limit is not None:
        goal_notes.append(f"自动返工上限：{rework_limit}")
    effective_goal = "\n".join(goal_notes)[:4096]

    requirement = RequirementMetadata(statement=effective_goal)
    assets = AcceptanceMetadata(
        required_check_ids=checks.check_ids,
        method_ref=method_ref,
        acceptance_mode=checks.acceptance_mode,
    )
    capabilities = (
        (*REQUIRED_CAPABILITIES, WEB_READ_CAPABILITY)
        if project.get("web_access_enabled")
        else REQUIRED_CAPABILITIES
    )
    resources = ResourcePolicyMetadata(
        resource_scope_ids=("project-development",),
        allowed_capabilities=capabilities,
        task_mode="develop",
        writable_globs=tuple(writable_globs) if writable_globs else ("**/*",),
        protected_globs=tuple(protected_globs) if protected_globs else DEFAULT_PROTECTED_GLOBS,
    )
    human = HumanPolicyMetadata(
        is_completion_gate=project.get("default_human_test") == "required",
        skip_allowed=bool(project.get("default_human_test_skip_allowed", False)),
    )
    requirement_ref = _ref("requirement", f"{name}-goal", "projects", requirement)
    acceptance_ref = _ref("acceptance_assets", f"{name}-checks", "integration", assets)
    scope_ref = _ref("policy", f"{name}-resources", "identity", resources)
    human_ref = _ref("policy", f"{name}-human", "identity", human)
    refs = (requirement_ref, acceptance_ref, source_ref, scope_ref, human_ref, method_ref)
    digest = input_set_digest(refs)
    input_set = InputSet(input_set_id=f"{name}-{digest[7:]}", references=refs, set_digest=digest)
    input_meta = InputSetMetadata(input_set=input_set)
    input_set_ref = _ref("input_set", input_set.input_set_id, "collaboration", input_meta)

    for ref, metadata in (
        (method_ref, checks.method),
        (requirement_ref, requirement),
        (acceptance_ref, assets),
        (scope_ref, resources),
        (human_ref, human),
        (input_set_ref, input_meta),
    ):
        _ensure_reference(db, project_id, sources[ref.authority], ref, metadata, observed_at, auth)

    effective_budget = (
        budget_override
        if budget_override is not None
        else budget
        if budget is not None
        else TaskBudget(
            amount=project.get("default_budget_amount", "0"),
            currency=project.get("default_budget_currency", "USD"),
        )
    )
    declaration = TaskDeclaration(
        title=title[:160],
        goal=effective_goal,
        budget=effective_budget,
        target_branch=target_branch,
        requirement_ref=requirement_ref,
        acceptance_assets_ref=acceptance_ref,
        source_ref=source_ref,
        resource_scope_ref=scope_ref,
        human_test_policy_ref=human_ref,
    )
    return declaration, input_set_ref


def bind_standalone_task_inputs(uow, actor, authorization, envelope, created, input_set_ref: EngineeringRef):
    """为独立修复任务绑定初始输入集合。"""
    from modules.collaboration.command_support import TaskCommandContext
    from modules.collaboration.guards import read_task
    from modules.collaboration.input_commands import bind_initial_input
    from packages.contracts.tasks.results import BindInitialTaskInputRequest

    task = read_task(uow.connection, created.task_id)
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    bind_initial_input(
        context,
        BindInitialTaskInputRequest(
            expected_version=created.version,
            expected_control_revision=created.control_revision,
            expected_input_validity_revision=created.input_validity_revision,
            input_set_ref=input_set_ref,
        ),
    )
    return input_set_ref


def bind_task_inputs(uow, actor, authorization, envelope, original_task_id, created, declaration):
    """在创建关联草稿的事务里绑定新任务的六项输入，不沿用原任务的验收结果。"""
    from modules.collaboration.command_support import TaskCommandContext
    from modules.collaboration.guards import read_task
    from modules.collaboration.input_commands import bind_initial_input
    from packages.contracts.tasks.results import BindInitialTaskInputRequest

    db = uow.connection
    task = read_task(db, created.task_id)
    project_id = task["project_id"]
    previous = db.scalar(
        select(task_inputs.c.input_set_key)
        .where(task_inputs.c.task_id == original_task_id)
        .order_by(task_inputs.c.input_validity_revision.desc())
        .limit(1)
    )
    if previous is None:
        raise TaskBoundaryError("repair_original_inputs_missing")
    producer = read_registered_reference(db, project_id, previous)
    acceptance = read_registered_reference(db, project_id, declaration.acceptance_assets_ref)
    refs = (
        declaration.requirement_ref,
        declaration.acceptance_assets_ref,
        declaration.source_ref,
        declaration.resource_scope_ref,
        declaration.human_test_policy_ref,
        acceptance.metadata.method_ref,
    )
    identity = "linked-input-" + created.task_id
    inputs = InputSet(input_set_id=identity, references=refs, set_digest=input_set_digest(refs))
    metadata = InputSetMetadata(input_set=inputs)
    ref = EngineeringRef(
        kind="input_set",
        object_id=identity,
        revision="linked-input-r1",
        authority=producer.reference.authority,
        digest=contract_digest(metadata),
        digest_algorithm="sha256",
    )
    record = RegisteredReference(
        project_id=project_id,
        registration_id=identity,
        source_id=producer.source_id,
        source_record_id=identity,
        reference=ref,
        metadata=metadata,
        observed_at_utc=db.scalar(select(func.clock_timestamp())),
    )
    _store_reference(db, record, ref.digest, authorization.envelope)
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    bind_initial_input(
        context,
        BindInitialTaskInputRequest(
            expected_version=created.version,
            expected_control_revision=created.control_revision,
            expected_input_validity_revision=created.input_validity_revision,
            input_set_ref=ref,
        ),
    )
    return ref
