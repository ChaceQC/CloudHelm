"""维护分支合入后，以主分支实际提交创建独立回合并任务，并在故障处置账本中自动留痕。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from database.commands import get_by_id
from modules.collaboration.facts import read_declaration
from modules.collaboration.lifecycle_commands import insert_task_in_uow
from modules.operations.repair_source import bind_task_inputs, linked_declaration, register_task_commit
from modules.operations.repair_tables import incident_repairs
from modules.operations.responses import record_incident_response
from modules.operations.tables import incidents
from modules.projects.tables import projects
from modules.sync.events import append_event
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.tasks.requests import CreateTaskRequest
from packages.contracts.workspaces.git import GitObjectId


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
    """队列项已加锁，合入结果、回合并任务、处置记录和事件一起提交。"""
    db = uow.connection
    envelope = get_by_id(db, actor.command_id).envelope
    project = db.execute(select(projects).where(projects.c.project_id == entry.project_id)).mappings().one()
    reference = register_task_commit(
        db,
        entry.project_id,
        entry.source.source_id,
        source.main_commit,
        datetime.now(UTC),
        authorization.envelope,
    )
    original = read_declaration(db, task)
    declaration = linked_declaration(
        db,
        envelope,
        authorization.envelope,
        original,
        reference,
        target_branch=source.main_branch,
        title="回合并修复：" + original.title,
        goal=(
            f"将故障 {source.incident_id} 在 {entry.source.target_branch} 上的修复提交 "
            f"{source.integrated_commit} 合入 {source.main_branch}。保留主分支已有改动，"
            f"解决冲突后重新集成、验收和审查。\n修复要求：{original.goal}"
        )[:4096],
    )
    request = CreateTaskRequest(expected_project_revision=project["revision"], declaration=declaration)
    created = insert_task_in_uow(uow, envelope, project, request)
    link = BackmergeLink(
        **source.model_dump(),
        repair_task_id=entry.task_id,
        maintenance_branch=entry.source.target_branch,
        backmerge_task_id=created.task_id,
    )
    append_event(
        db,
        command_id=envelope.command_id,
        project_id=entry.project_id,
        aggregate_kind="integration",
        aggregate_id=entry.entry_id,
        aggregate_version=entry.version,
        event_id="backmerge-" + created.task_id,
        event_type="integration.backmerge_created",
        schema_version="backmerge-r1",
        payload=link,
    )
    bind_task_inputs(uow, actor, authorization, envelope, entry.task_id, created, declaration)

    repair_row = db.execute(
        select(
            incident_repairs.c.response_id,
            incident_repairs.c.incident_id,
            incident_repairs.c.project_id,
            incident_repairs.c.delivery_id,
            incidents.c.binding_id,
        )
        .select_from(incident_repairs.join(incidents, incidents.c.incident_id == incident_repairs.c.incident_id))
        .where(incident_repairs.c.task_id == entry.task_id)
    ).mappings().one_or_none()
    if repair_row is not None:
        metadata = {
            "repair_task_id": entry.task_id,
            "repair_response_id": repair_row["response_id"],
            "integrated_commit": source.integrated_commit,
            "main_branch": source.main_branch,
        }
        if repair_row["delivery_id"] is not None:
            metadata["delivery_id"] = repair_row["delivery_id"]
        record_incident_response(
            db,
            incident_id=repair_row["incident_id"],
            project_id=repair_row["project_id"],
            binding_id=repair_row["binding_id"],
            kind="backmerge",
            origin="automatic",
            target_kind="task",
            target_id=created.task_id,
            created_by=authorization.envelope.caller.subject_id,
            command_id=envelope.command_id,
            metadata=metadata,
        )
