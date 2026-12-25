"""维护分支合入后，以主分支的实际提交创建独立草稿任务。"""

from datetime import UTC, datetime

from sqlalchemy import select

from database.commands import get_by_id
from modules.collaboration.facts import read_declaration
from modules.collaboration.lifecycle_commands import _insert_task
from modules.operations.repair_source import bind_task_inputs, linked_declaration, register_task_commit
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.task_requests import CreateTaskRequest
from packages.contracts.p1.workspace_git import GitObjectId


class BackmergeSource(Contract):
    incident_id: Identifier
    integrated_commit: GitObjectId
    main_branch: str
    main_commit: GitObjectId


class BackmergeLink(BackmergeSource):
    repair_task_id: Identifier
    maintenance_branch: str
    backmerge_task_id: Identifier


def create_backmerge(uow, actor, authorization, task, entry, source):
    """队列项已加锁，合入结果、关联任务和事件一起提交。"""
    db = uow.connection
    envelope = get_by_id(db, actor.command_id).envelope
    project = db.execute(select(projects).where(projects.c.project_id == entry.project_id)).mappings().one()
    reference = register_task_commit(db, entry.project_id, entry.source.source_id, source.main_commit,
                                     datetime.now(UTC), authorization.envelope)
    original = read_declaration(db, task)
    declaration = linked_declaration(db, envelope, authorization.envelope, original, reference,
        target_branch=source.main_branch,
        title="回合并修复：" + original.title,
        goal=(f"将故障 {source.incident_id} 在 {entry.source.target_branch} 上的修复提交 "
              f"{source.integrated_commit} 合入 {source.main_branch}。保留主分支已有改动，"
              f"解决冲突后重新集成、验收和审查。\n修复要求：{original.goal}")[:4096])
    request = CreateTaskRequest(expected_project_revision=project["revision"], declaration=declaration)
    created = _insert_task(uow, envelope, project, request)
    link = BackmergeLink(**source.model_dump(), repair_task_id=entry.task_id,
                         maintenance_branch=entry.source.target_branch, backmerge_task_id=created.task_id)
    append_event(db, command_id=envelope.command_id, project_id=entry.project_id,
        aggregate_kind="integration", aggregate_id=entry.entry_id, aggregate_version=entry.version,
        event_id="backmerge-" + created.task_id, event_type="integration.backmerge_created",
        schema_version="p5-backmerge-r1", payload=link)
    bind_task_inputs(uow, actor, authorization, envelope, entry.task_id, created, declaration)
