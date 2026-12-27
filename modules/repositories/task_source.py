"""登记任务选定的源码目录和合入分支，供 Agent、工作区和合并队列共用。"""

from sqlalchemy import select

from modules.common.errors import TaskBoundaryError
from modules.repositories.tables import repositories, source_revisions
from modules.sync.tables import event_log
from modules.tasks.records import read_registered_reference, reference_key
from modules.tasks.tables import task_declarations, task_inputs, task_reference_records, tasks
from modules.workflow.hooks import call_hook
from packages.contracts.tasks.requests import TaskDeclaration
from packages.contracts.workspaces.git import RegisteredGitSource


def bind_task_source(db, project, declaration: TaskDeclaration) -> TaskDeclaration:
    """手工提交任务声明时也在创建事务里确定默认值，不再随仓库或项目设置变化。"""
    repo = repositories.c
    source = db.scalar(select(repo.source_json).where(
        repo.project_id == project["project_id"], repo.repository_id == declaration.source_ref.object_id,
    ))
    if source is None:
        return declaration
    prefix = source["source_prefix"]
    if declaration.source_prefix is not None and declaration.source_prefix != prefix:
        raise TaskBoundaryError("task_source_prefix_mismatch", status_code=422)
    branch = declaration.target_branch or project["delivery_policy"].get("target_branch") or source["target_branch"]
    return declaration.model_copy(update={"source_prefix": prefix, "target_branch": branch})


def task_source(db, task_id, source: RegisteredGitSource) -> RegisteredGitSource:
    """仓库登记决定可用源码，任务声明决定合入位置，故障修复始终限定在维护分支。"""
    declaration = task_declarations.c.declaration_json
    row = db.execute(select(
        declaration["source_ref"]["object_id"].astext.label("source_id"),
        declaration["source_prefix"].astext.label("source_prefix"),
        declaration["target_branch"].astext.label("target_branch"),
    ).select_from(
        tasks.join(task_declarations, tasks.c.declaration_id == task_declarations.c.declaration_id),
    ).where(
        tasks.c.project_id == source.project_id, tasks.c.task_id == task_id,
    )).one_or_none()
    if row is None or row.source_id != source.source_id or row.source_prefix != source.source_prefix:
        raise TaskBoundaryError("task_source_not_allowed")
    repair_info = call_hook("operations.read_task_repair_branch", db, task_id)
    if repair_info is not None and repair_info.get("maintenance_branch") is not None:
        if (repair_info["project_id"], repair_info["repository_id"]) != (source.project_id, source.source_id):
            raise TaskBoundaryError("repair_repository_mismatch")
        if row.target_branch != repair_info["maintenance_branch"]:
            raise TaskBoundaryError("repair_branch_override_forbidden", status_code=422)
    return source.model_copy(update={"target_branch": row.target_branch})


def matches_task_source(db, task_id, registration, source_ref):
    imported = registration.source_ref
    if source_ref.object_id != imported.object_id or source_ref.authority != imported.authority:
        return False
    project_id = registration.source_record.source.project_id
    commit = call_hook(
        "operations.read_task_repair_commit", db, task_id, project_id, imported.object_id,
    )
    if commit is not None:
        return source_ref.revision == commit
    if source_ref == imported:
        return True
    if db.scalar(select(source_revisions.c.source_revision_id).where(
        source_revisions.c.project_id == project_id,
        source_revisions.c.repository_id == imported.object_id,
        source_revisions.c.commit_sha == source_ref.revision,
    ).limit(1)) is not None:
        return True
    initial = db.scalar(select(task_reference_records.c.source_id).join(
        task_inputs, task_inputs.c.source_key == task_reference_records.c.reference_key,
    ).where(task_inputs.c.task_id == task_id, task_inputs.c.input_validity_revision == 1,
            task_inputs.c.source_key == reference_key(project_id, source_ref)))
    if initial and initial == read_registered_reference(db, project_id, imported).source_id:
        return True
    events = event_log.c
    return source_ref.revision == db.scalar(select(events.payload["main_commit"].astext).where(
        events.project_id == project_id, events.event_id == "backmerge-" + task_id,
        events.event_type == "integration.backmerge_created"))
