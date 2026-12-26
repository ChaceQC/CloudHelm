"""将构建和源码读取绑定到当前的不可变集成尝试快照。"""

import time

from pydantic import ValidationError
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.records import reference_key
from modules.collaboration.tables import task_inputs
from modules.collaboration.task_source import task_source
from modules.integration.merge_records import read_attempt, read_entry
from modules.repositories.revisions import read_source_revision
from modules.repositories.tables import repositories
from modules.sync.tables import event_log
from packages.contracts.integration.merge_queue import IntegrationAttempt, MergeQueueEntry
from packages.contracts.workspaces.git import (
    CandidateSnapshot,
    RegisteredGitSource,
    WorkspaceBinding,
    content_digest,
)
from packages.contracts.workspaces.records import workspace_metadata_digest


def is_integration_build(record) -> bool:
    candidate = record.fixed_inputs.candidate
    if candidate is None:
        return False
    candidate_id = candidate.candidate_id
    input_set = record.fixed_inputs.input_set
    return (
        candidate.candidate_kind == "integration_candidate"
        or (
            input_set is not None
            and any(
                ref.kind == "candidate" and ref.object_id == candidate_id and ref.authority == "integration"
                for ref in input_set.references
            )
        )
        or candidate.freeze_operation_id.startswith("merge-attempt-")
    )


def integration_candidate(connection, task, candidate_id):
    attempt_id = connection.scalar(select(event_log.c.event_id).where(
        event_log.c.project_id == task["project_id"], event_log.c.event_type == "integration.prepared",
        event_log.c.payload["snapshot"]["candidate_id"].astext == candidate_id,
    ))
    attempt = read_attempt(connection, attempt_id) if attempt_id is not None else None
    if attempt is None or attempt.snapshot is None:
        raise TaskBoundaryError("integration_candidate_not_found")
    verify_integration_snapshot(connection, task, attempt.snapshot)
    return attempt.snapshot


def candidate_source_input_is_current(connection, task, reference):
    return task["input_status"] == "valid" and connection.scalar(select(task_inputs.c.input_set_key).where(
        task_inputs.c.task_id == task["task_id"],
        task_inputs.c.input_validity_revision == task["input_validity_revision"],
    )) == reference_key(task["project_id"], reference)


def read_registered_candidate_source(connection, binding: WorkspaceBinding) -> RegisteredGitSource:
    try:
        resolved = read_source_revision(connection, binding.project_id, binding.source_revision_id)
    except TaskBoundaryError:
        raise TaskBoundaryError("candidate_read_git_source_unregistered") from None
    if (
        resolved.record.repository_id != binding.source_id
        or resolved.record.commit_sha != binding.base_commit
    ):
        raise TaskBoundaryError("candidate_read_git_source_unregistered")
    row = connection.execute(select(repositories.c.source_json, repositories.c.source_digest).where(
        repositories.c.project_id == binding.project_id,
        repositories.c.repository_id == binding.source_id,
        repositories.c.source_revision == binding.source_revision,
    )).mappings().one_or_none()
    if row is not None:
        try:
            source = RegisteredGitSource.model_validate(row["source_json"])
        except ValidationError:
            raise TaskBoundaryError("candidate_read_git_source_unregistered") from None
        if (source.kind == "managed_bare"
                and row["source_json"] == source.model_dump(mode="json")
                and row["source_digest"] == workspace_metadata_digest(source)
                and source.source_prefix == resolved.record.subdirectory):
            return task_source(connection, binding.task_id, source)
    raise TaskBoundaryError("candidate_read_git_source_unregistered")


def read_current_integration_snapshot(
    connection, task, snapshot: CandidateSnapshot,
) -> tuple[IntegrationAttempt, MergeQueueEntry]:
    """解析当前集成尝试快照，不在此处批准新构建。"""
    binding = snapshot.binding
    if (binding.project_id, binding.task_id) != (task["project_id"], task["task_id"]):
        raise TaskBoundaryError("candidate_read_binding_mismatch")
    attempt = read_attempt(connection, snapshot.freeze_operation_id)
    if attempt is None:
        raise TaskBoundaryError("candidate_read_integration_attempt_not_found", status_code=404)
    if (attempt.state != "prepared" or attempt.snapshot != snapshot
            or attempt.attempt_id != snapshot.freeze_operation_id
            or (attempt.project_id, attempt.task_id) != (binding.project_id, binding.task_id)):
        raise TaskBoundaryError("candidate_read_binding_mismatch")
    entry = read_entry(connection, attempt.entry_id)
    if (entry.project_id, entry.task_id, entry.entry_id) != (binding.project_id, binding.task_id, attempt.entry_id):
        raise TaskBoundaryError("candidate_read_binding_mismatch")
    if entry.attempt_id != attempt.attempt_id:
        raise TaskBoundaryError("integration_attempt_not_current")

    source = entry.source
    suffix = content_digest(attempt.attempt_id.encode("utf-8"))[7:]
    if (entry.state not in {"awaiting_evidence", "applying", "merged"}
            or entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]
            or snapshot.candidate_kind != "integration_candidate"
            or snapshot.source_revision_id != binding.source_revision_id
            or not attempt.attempt_id.startswith("merge-attempt-")
            or snapshot.candidate_id != "integration-candidate-" + suffix
            or snapshot.storage_id != "candidate-" + suffix
            or snapshot.parent_commit != attempt.base_commit
            or attempt.candidate_commit != entry.candidate.candidate_commit
            or binding != entry.candidate.binding
            or source.project_id != binding.project_id
            or source.source_id != binding.source_id or source.source_revision != binding.source_revision
            or not candidate_source_input_is_current(connection, task, entry.source_input_set_ref)):
        raise TaskBoundaryError("candidate_read_binding_mismatch")
    registered = read_registered_candidate_source(connection, binding)
    if registered != source:
        raise TaskBoundaryError("candidate_read_git_source_unregistered")
    return attempt, entry


def verify_integration_snapshot(connection, task, snapshot):
    """保持构建准入检查与原有拒绝错误码一致。"""
    from modules.integration.merge_validity import current_merge_candidates

    try:
        attempt, entry = read_current_integration_snapshot(connection, task, snapshot)
    except TaskBoundaryError as error:
        if error.code == "integration_attempt_not_current":
            raise
        if error.code == "merge_entry_not_found":
            raise TaskBoundaryError("integration_attempt_not_current") from None
        raise TaskBoundaryError("integration_candidate_not_current") from None
    if task["state"] != "active" or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None:
        raise TaskBoundaryError("integration_candidate_not_current")
    current_merge_candidates(connection, task, entry.candidate)
    return attempt, entry


def read_integration_bytes(runtime, storage, record):
    candidate = record.fixed_inputs.candidate
    with UnitOfWork(runtime.control_engine) as uow:
        task = read_task(uow.connection, record.task_id)
        _, entry = verify_integration_snapshot(uow.connection, task, candidate)
        if (record.project_id != task["project_id"]
                or record.control_revision != task["control_revision"]
                or record.input_validity_revision != task["input_validity_revision"]
                or record.fixed_inputs.source_input_set_ref != entry.source_input_set_ref):
            raise TaskBoundaryError("integration_build_input_stale")
    return read_snapshot_bytes(runtime, storage, entry, candidate)


def read_snapshot_bytes(runtime, storage, entry, candidate):
    from modules.workspaces.git_objects import _OPERATION_SECONDS, _read_object, read_commit_files
    from modules.workspaces.safe_paths import WorkspaceFileError
    from packages.contracts.workspaces.git import MAX_FILE_BYTES, WorkspaceManifest, manifest_bytes

    with runtime._git_for_source(storage, entry.source) as git:
        with git.integration_repository(entry.source) as metadata:
            deadline = time.monotonic() + _OPERATION_SECONDS
            _, files = read_commit_files(metadata, candidate.candidate_commit, entry.source.source_prefix, deadline)
            try:
                WorkspaceManifest(files=files)
            except ValueError:
                raise WorkspaceFileError("git_source_paths_unsupported") from None
            if content_digest(manifest_bytes(files)) != candidate.manifest_digest:
                raise WorkspaceFileError("build_candidate_content_mismatch")
            contents = {item.path: _read_object(metadata, "blob", item.blob_id, MAX_FILE_BYTES, deadline)
                        for item in files}
            if any(len(contents[item.path]) != item.size_bytes
                   or content_digest(contents[item.path]) != item.content_digest for item in files):
                raise WorkspaceFileError("build_candidate_content_mismatch")
            return contents
