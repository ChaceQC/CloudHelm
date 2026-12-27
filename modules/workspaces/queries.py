"""Authorized workspace metadata and original-operation queries."""

from typing import Literal

from sqlalchemy import select

from modules.tasks.command_support import lock_task_access
from modules.tasks.tables import work_items
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.sync.tables import event_log
from modules.workspaces.handoff_tables import workspace_handoffs
from modules.workspaces.operations import (
    WorkspaceError, pending_workspace_operations, read_workspace_operation, read_workspace_row,
)
from modules.workspaces.receipts import RECEIPT_SCHEMA, WorkspaceOperationRegistration, read_workspace_registration
from modules.workspaces.tables import current_workspaces
from packages.contracts.common.primitives import Contract
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.workspaces.git import CandidateSnapshot, WorkspaceReadSpec
from packages.contracts.workspaces.records import (
    PhysicalCandidateRecord,
    WorkspaceRecord,
    workspace_metadata_digest,
)
from packages.contracts.workspaces.requests import WorkspaceCommandResult, WorkspaceView


class WorkspaceOperationView(Contract):
    result: WorkspaceCommandResult
    accepted_at: UtcTimestamp
    state: Literal["accepted", "registered"]
    registration: WorkspaceOperationRegistration | None = None


def workspace_record(row):
    return WorkspaceRecord(
        binding=row["binding_json"], binding_digest=row["binding_digest"],
        files=row["files_json"], files_digest=row["files_digest"],
        created_by_command_id=row["created_by_command_id"], authorization_decision_id=row["authorization_decision_id"],
        created_at=row["created_at"],
    )


def lock_workspace_read(uow, actor, workspace_id):
    initial = read_workspace_row(uow.connection, workspace_id)
    task, _ = lock_task_access(uow, actor, initial["task_id"], "resource.read")
    row = read_workspace_row(uow.connection, workspace_id, for_update=True)
    if row["task_id"] != task["task_id"] or row["project_id"] != task["project_id"]:
        raise WorkspaceError("workspace_task_binding_mismatch")
    return task, row


def query_workspace_in_uow(uow, actor, workspace_id):
    task, row = lock_workspace_read(uow, actor, workspace_id)
    record = workspace_record(row)
    item = uow.connection.execute(select(work_items).where(
        work_items.c.work_item_id == record.binding.work_item_id,
        work_items.c.task_id == task["task_id"],
    )).mappings().one()
    pending = []
    for operation in pending_workspace_operations(uow.connection, task["task_id"]):
        intent, _ = read_workspace_operation(uow.connection, operation.operation_ref.object_id)
        if intent.result.workspace_id == workspace_id:
            pending.append(intent.result.operation_id)
    return WorkspaceView(
        workspace=record, task_version=task["version"], control_revision=task["control_revision"],
        input_validity_revision=task["input_validity_revision"], work_item_revision=item["revision"],
        work_item_state=item["state"], pending_operation_ids=tuple(pending),
    )


def query_workspace_operation_in_uow(uow, actor, workspace_id, operation_id):
    task, _ = lock_workspace_read(uow, actor, workspace_id)
    resource = AuthoritativeResource(task["project_id"], "operation", operation_id, task_id=task["task_id"])
    authorize_current(uow, actor, resource, "operation.query")
    intent, accepted_at = read_workspace_operation(uow.connection, operation_id)
    if intent.result.workspace_id != workspace_id or intent.result.task_id != task["task_id"]:
        raise WorkspaceError("workspace_operation_not_found", status_code=404)
    registration = read_workspace_registration(uow.connection, intent)
    return WorkspaceOperationView(result=intent.result, accepted_at=accepted_at,
                                  state="registered" if registration else "accepted", registration=registration)


def workspace_read_spec_in_uow(uow, actor, workspace_id):
    _, row = lock_workspace_read(uow, actor, workspace_id)
    record = workspace_record(row)
    if record.files is None:
        raise WorkspaceError("workspace_not_materialized")
    return WorkspaceReadSpec(binding=record.binding, materialization_operation_id=record.files.operation_id)


def batch_task_workspace_read_specs_in_uow(
    uow, actor, task_id: str, *, work_item_id: str | None = None,
) -> list[tuple[str, WorkspaceReadSpec]]:
    """一次锁定并校验任务读取权限后，批量读取该任务下已物化工作区的读取规格。"""
    task, _ = lock_task_access(uow, actor, task_id, "resource.read")
    cw = current_workspaces.c
    stmt = select(
        cw.workspace_id,
        cw.project_id,
        cw.task_id,
        cw.work_item_id,
        cw.binding_json,
        cw.binding_digest,
        cw.files_json,
        cw.files_digest,
        cw.created_by_command_id,
        cw.authorization_decision_id,
        cw.created_at,
    ).where(
        cw.task_id == task["task_id"],
        cw.project_id == task["project_id"],
        cw.materialization_operation_id.is_not(None),
    )
    if work_item_id is not None:
        stmt = stmt.where(cw.work_item_id == work_item_id)
    rows = uow.connection.execute(stmt.order_by(cw.workspace_id).limit(32)).mappings().all()
    specs: list[tuple[str, WorkspaceReadSpec]] = []
    for row in rows:
        if row["task_id"] != task["task_id"] or row["project_id"] != task["project_id"]:
            raise WorkspaceError("workspace_task_binding_mismatch")
        record = workspace_record(row)
        if record.files is None:
            continue
        specs.append((
            row["work_item_id"],
            WorkspaceReadSpec(binding=record.binding, materialization_operation_id=record.files.operation_id),
        ))
    return specs


def read_physical_candidate_in_uow(uow, actor, workspace_id, candidate_id):
    from modules.workspaces.tables import workspace_candidates

    lock_workspace_read(uow, actor, workspace_id)
    row = uow.connection.execute(select(workspace_candidates).where(
        workspace_candidates.c.workspace_id == workspace_id, workspace_candidates.c.candidate_id == candidate_id,
    )).mappings().one_or_none()
    if row is None:
        raise WorkspaceError("workspace_candidate_not_found", status_code=404)
    return PhysicalCandidateRecord(
        snapshot=row["snapshot_json"], snapshot_digest=row["snapshot_digest"],
        created_by_command_id=row["created_by_command_id"], authorization_decision_id=row["authorization_decision_id"],
        created_at=row["created_at"],
    )


def read_task_candidate_snapshot(connection, task, candidate_id: str, *, allow_integration: bool = False) -> CandidateSnapshot:
    """按任务读取并核验工作区候选快照；需要时可回退查询当前集成候选。"""
    from modules.common.errors import TaskBoundaryError
    from modules.workspaces.tables import workspace_candidates

    row = connection.execute(select(workspace_candidates).where(
        workspace_candidates.c.candidate_id == candidate_id,
        workspace_candidates.c.project_id == task["project_id"],
        workspace_candidates.c.task_id == task["task_id"],
    )).mappings().one_or_none()
    if row is None:
        if allow_integration:
            from modules.workflow.hooks import require_hook

            try:
                return require_hook("integration.read_integration_candidate")(connection, task, candidate_id)
            except TaskBoundaryError as error:
                if error.code == "integration_candidate_not_found":
                    raise WorkspaceError("build_candidate_not_found") from None
                raise
        raise WorkspaceError("build_candidate_not_found")
    try:
        snapshot = CandidateSnapshot.model_validate(row["snapshot_json"])
        if (
            snapshot.candidate_id != candidate_id
            or workspace_metadata_digest(snapshot) != row["snapshot_digest"]
            or snapshot.candidate_kind != "workspace_candidate"
            or snapshot.source_revision_id != row["source_revision_id"]
            or any(getattr(snapshot.binding, key) != row[key] for key in (
                "workspace_id", "project_id", "task_id", "work_item_id", "owner_user_id", "source_id",
                "source_revision", "source_revision_id", "workspace_revision", "write_generation",
            ))
            or any(getattr(snapshot, key) != row[key] for key in (
                "candidate_commit", "parent_commit", "freeze_operation_id", "storage_id",
            ))
        ):
            raise ValueError
        return snapshot
    except ValueError:
        raise WorkspaceError("build_candidate_invalid") from None


def written_paths(connection, workspace_id: str) -> tuple[str, ...]:
    """统计工作区中曾经实际写入或通过人工交还修改过的全部路径。"""
    receipt = event_log.c.payload["receipt"]
    path = receipt["path"].astext
    paths = set(connection.scalars(select(path).where(
        event_log.c.aggregate_id == workspace_id,
        event_log.c.schema_version == RECEIPT_SCHEMA,
        receipt["outcome"].astext == "applied",
        path.is_not(None),
    ).distinct()))
    returned = connection.scalars(select(workspace_handoffs.c.record_json["changes"]).where(
        workspace_handoffs.c.workspace_id == workspace_id,
        workspace_handoffs.c.state == "agent_owned",
    ))
    paths.update(change["path"] for changes in returned for change in changes)
    return tuple(sorted(paths))
