"""只给关联任务选用经过核对的 Git 提交，不改写项目导入记录。"""

from sqlalchemy import func, select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.records import _store_reference, contract_digest, read_registered_reference, reference_key
from modules.collaboration.tables import task_inputs, task_reference_records
from modules.operations.repair_tables import incident_repairs
from modules.projects.source_producer import source_import_producer_id
from modules.projects.source_tables import project_git_sources
from modules.sync.tables import event_log
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p1.task_facts import InputSetMetadata, RegisteredReference, RequirementMetadata, SourceMetadata
from packages.contracts.p1.task_requests import TaskBudget
from packages.contracts.p1.workspace_git import RegisteredGitSource


def task_source(db, task_id, source: RegisteredGitSource) -> RegisteredGitSource:
    """合并、工作区与 Agent 只接受服务端为该任务创建的维护分支。"""
    repair = incident_repairs.c
    row = db.execute(select(repair.project_id, repair.repository_id, repair.maintenance_branch)
                     .where(repair.task_id == task_id)).one_or_none()
    if row is None:
        return source
    if (row.project_id, row.repository_id) != (source.project_id, source.source_id):
        raise TaskBoundaryError("repair_repository_mismatch")
    return source.model_copy(update={"target_branch": row.maintenance_branch})


def matches_task_source(db, task_id, registration, source_ref):
    imported = registration.source_ref
    if source_ref.object_id != imported.object_id or source_ref.authority != imported.authority:
        return False
    project_id = registration.source_record.source.project_id
    repair = incident_repairs.c
    commit = db.scalar(select(repair.source_commit).where(repair.task_id == task_id,
        repair.project_id == project_id, repair.repository_id == imported.object_id))
    if commit is not None:
        return source_ref.revision == commit
    if source_ref == imported:
        return True
    # 项目开发可从导入后登记的提交开始。核对原仓库的登记来源和创建任务时绑定的提交。
    initial = db.scalar(select(task_reference_records.c.source_id).join(
        task_inputs, task_inputs.c.source_key == task_reference_records.c.reference_key,
    ).where(task_inputs.c.task_id == task_id, task_inputs.c.input_validity_revision == 1,
            task_inputs.c.source_key == reference_key(project_id, source_ref)))
    if initial and initial == read_registered_reference(db, project_id, imported).source_id:
        return True
    # 回合并任务还可以按创建事件核对当时的主线。
    events = event_log.c
    return source_ref.revision == db.scalar(select(events.payload["main_commit"].astext).where(
        events.project_id == project_id, events.event_id == "backmerge-" + task_id,
        events.event_type == "integration.backmerge_created"))


def register_task_commit(db, project_id, repository_id, commit, observed_at, auth):
    """调用方已检查提交可读且属于目标仓库。相同项目和提交共用同一条来源记录。"""
    source = project_git_sources.c
    command = db.scalar(select(source.registered_by_command_id).where(
        source.project_id == project_id, source.source_id == repository_id))
    if not command:
        raise TaskBoundaryError("repair_repository_mismatch")
    producer = source_import_producer_id(command)
    metadata = SourceMetadata(commit=commit)
    ref = EngineeringRef(kind="source", object_id=repository_id, revision=commit,
                         authority="projects", digest=contract_digest(metadata), digest_algorithm="sha256")
    key = reference_key(project_id, ref)
    if db.scalar(select(task_reference_records.c.reference_key).where(task_reference_records.c.reference_key == key)):
        if read_registered_reference(db, project_id, ref).source_id != producer:
            raise TaskBoundaryError("repair_repository_mismatch")
        return ref
    identity = "managed-commit-" + key[7:]
    record = RegisteredReference(project_id=project_id, registration_id=identity, source_id=producer,
        source_record_id=identity, reference=ref, metadata=metadata, observed_at_utc=observed_at)
    _store_reference(db, record, ref.digest, auth)
    return ref


def linked_declaration(db, envelope, auth, original, source_ref, *, title, goal, budget=None):
    """Agent 从需求引用读取正文。给新任务登记自己的要求，保留独立验收资产。"""
    project_id = envelope.scope.project_id
    previous = read_registered_reference(db, project_id, original.requirement_ref)
    identity = "linked-requirement-" + envelope.command_id
    metadata = RequirementMetadata(statement=goal)
    ref = EngineeringRef(kind="requirement", object_id=identity, revision="p5-linked-requirement-r1",
        authority=previous.reference.authority, digest=contract_digest(metadata), digest_algorithm="sha256")
    record = RegisteredReference(project_id=project_id, registration_id=identity, source_id=previous.source_id,
        source_record_id=identity, reference=ref, metadata=metadata, observed_at_utc=db.scalar(select(func.clock_timestamp())))
    _store_reference(db, record, ref.digest, auth)
    effective_budget = budget if budget is not None else TaskBudget(amount="0", currency=original.budget.currency)
    return original.model_copy(update={
        "title": title[:160], "goal": goal, "requirement_ref": ref, "source_ref": source_ref,
        "budget": effective_budget,
    })


def bind_task_inputs(uow, actor, authorization, envelope, original_task_id, created, declaration):
    """在创建草稿的事务里绑定新任务的六项输入，不沿用原任务的验收结果。"""
    from modules.collaboration.command_support import TaskCommandContext
    from modules.collaboration.guards import read_task
    from modules.collaboration.input_commands import bind_initial_input
    from packages.contracts.p1.task_internal import BindInitialTaskInputRequest

    db = uow.connection
    task = read_task(db, created.task_id)
    project_id = task["project_id"]
    previous = db.scalar(select(task_inputs.c.input_set_key).where(task_inputs.c.task_id == original_task_id)
                         .order_by(task_inputs.c.input_validity_revision.desc()).limit(1))
    if previous is None:
        raise TaskBoundaryError("repair_original_inputs_missing")
    producer = read_registered_reference(db, project_id, previous)
    acceptance = read_registered_reference(db, project_id, declaration.acceptance_assets_ref)
    refs = (declaration.requirement_ref, declaration.acceptance_assets_ref, declaration.source_ref,
            declaration.resource_scope_ref, declaration.human_test_policy_ref, acceptance.metadata.method_ref)
    identity = "linked-input-" + created.task_id
    inputs = InputSet(input_set_id=identity, references=refs, set_digest=input_set_digest(refs))
    metadata = InputSetMetadata(input_set=inputs)
    ref = EngineeringRef(kind="input_set", object_id=identity, revision="p5-linked-input-r1",
        authority=producer.reference.authority, digest=contract_digest(metadata), digest_algorithm="sha256")
    record = RegisteredReference(project_id=project_id, registration_id=identity, source_id=producer.source_id,
        source_record_id=identity, reference=ref, metadata=metadata, observed_at_utc=db.scalar(select(func.clock_timestamp())))
    _store_reference(db, record, ref.digest, authorization.envelope)
    context = TaskCommandContext(uow, actor, task, authorization, envelope)
    bind_initial_input(context, BindInitialTaskInputRequest(expected_version=created.version,
        expected_control_revision=created.control_revision, expected_input_validity_revision=created.input_validity_revision,
        input_set_ref=ref))
    return ref
