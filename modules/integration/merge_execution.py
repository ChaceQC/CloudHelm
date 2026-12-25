"""按分支队首执行有界集成准备与原子 Git 发布。"""

import time
from contextlib import contextmanager
from typing import Literal

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.collaboration.autopilot import enqueue_autopilot
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import require_ordinary_progress
from modules.collaboration.writable_paths import is_path_allowed, read_writable_policy
from modules.identity.actors import actor_for_command
from modules.identity.tables import users
from modules.integration.composition import latest_composition
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_queue import check_entry_task, record_event
from modules.integration.merge_records import (
    entry_for_attempt, queue_head, read_attempt, read_entry, read_review, save_entry,
)
from modules.integration.merge_validity import verified_final, verified_final_build
from modules.operations.backmerge import BackmergeSource, create_backmerge
from modules.operations.repair_source import register_task_commit
from modules.operations.repair_tables import incident_repairs
from modules.projects.source_push import enqueue_auto_push_after_merge_in_uow
from modules.sync.tables import event_log
from modules.workspaces.candidate_view import retain_candidate_manifest
from modules.workspaces.git_objects import GitTreeEntry, read_commit_entries, read_commit_files
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.workspace_git import CandidateSnapshot, MAX_SOURCE_BYTES, content_digest
from packages.contracts.p2.merge_queue import IntegrationAttempt


_CLOSE_APPLY_ON = {
    "merge_inputs_not_current", "input_not_current", "verification_not_applicable",
    "integration_final_evidence_required", "task_progress_closed",
}


class _MergeOutcomeUnknown(Contract):
    entry_id: Identifier
    attempt_id: Identifier
    phase: Literal["prepare", "apply"]
    reason_code: Identifier


def _record_unknown(application, original, phase: Literal["prepare", "apply"], command_id: str, reason_code: str) -> None:
    expected_state = "applying" if phase == "apply" else "preparing"
    event_type = f"integration.{phase}_unknown"
    with UnitOfWork(application.engine) as uow:
        actor = actor_for_command(uow, command_id)
        lock_task_access(uow, actor, original.task_id, "candidate.submit")
        entry = read_entry(uow.connection, original.entry_id, for_update=True)
        if entry.attempt_id != original.attempt_id or entry.state != expected_state:
            return
        latest = uow.connection.execute(select(event_log.c.event_type, event_log.c.payload).where(
            event_log.c.project_id == entry.project_id,
            event_log.c.aggregate_kind == "integration",
            event_log.c.aggregate_id == entry.entry_id,
        ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(1)).mappings().one_or_none()
        if (latest is not None and latest["event_type"] == event_type
                and isinstance(latest["payload"], dict)
                and latest["payload"].get("attempt_id") == entry.attempt_id):
            return
        record_event(
            uow, entry, None, event_type,
            _MergeOutcomeUnknown(
                entry_id=entry.entry_id, attempt_id=entry.attempt_id,
                phase=phase, reason_code=reason_code,
            ),
            command_id,
        )


def _merge_author(connection, actor) -> tuple[str, str]:
    principal = actor.principal
    if principal.kind == "human":
        display_name = connection.scalar(select(users.c.display_name).where(
            users.c.user_id == principal.subject_id,
        ))
        name = display_name or principal.subject_id
        email = f"{principal.subject_id}@users.cloudhelm.local"
        return name, email
    return f"CloudHelm {principal.subject_id}", f"{principal.subject_id}@agents.cloudhelm.local"


def _access(uow, attempt_id, phase, *, starting=False, command_id=None):
    entry = entry_for_attempt(uow.connection, attempt_id)
    command_id = command_id or (entry.apply_command_id if phase == "apply" else entry.command_id)
    actor = actor_for_command(uow, command_id)
    task, _ = lock_task_access(uow, actor, entry.task_id, "candidate.submit")
    entry = read_entry(uow.connection, entry.entry_id)
    if entry.attempt_id != attempt_id:
        raise TaskBoundaryError("integration_attempt_not_current")
    if starting:
        head = queue_head(
            uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
        )
        expected_state = "applying" if phase == "apply" else "preparing"
        if head is None or head.entry_id != entry.entry_id or entry.state != expected_state:
            raise TaskBoundaryError("merge_entry_not_head")
        check_entry_task(uow.connection, task, entry)
        if phase == "apply":
            if entry.verification_report_id is not None:
                attempt, view = verified_final(uow.connection, task, entry, entry.verification_report_id)
                if not view.usable or len(view.report.failed_check_ids) != 0:
                    raise TaskBoundaryError("verification_not_applicable")
            elif entry.acceptance_mode == "none" and entry.build_operation_id is not None:
                verified_final_build(uow.connection, task, entry, entry.build_operation_id)
                attempt = read_attempt(uow.connection, entry.attempt_id)
            else:
                raise TaskBoundaryError("integration_final_evidence_required")
            review = read_review(uow.connection, entry.review_id)
            if review is not None and attempt is not None and review.attempt_id == attempt.attempt_id and review.conclusion != "approved":
                raise TaskBoundaryError("integration_review_required")
        require_ordinary_progress(uow.connection, task["task_id"], expected_version=task["version"],
            expected_control_revision=entry.control_revision,
            expected_input_validity_revision=entry.input_validity_revision)
    return entry


def execute_merge(runtime, operation_id):
    """按原始 Git 合并尝试编号执行准备、发布或核对。"""
    reconciling = operation_id.startswith("merge-reconcile-")
    reconcile_command_id = None
    if reconciling:
        reconcile_command_id, _, attempt_id = operation_id.removeprefix("merge-reconcile-").partition("-")
        phase = None
    else:
        phase = "prepare" if operation_id.startswith("merge-prepare-") else "apply"
        prefix = "merge-" + phase + "-"
        if not operation_id.startswith(prefix):
            raise TaskBoundaryError("merge_operation_invalid")
        attempt_id = operation_id[len(prefix):]
    application = runtime.merges
    with UnitOfWork(application.control_engine) as uow:
        entry = _access(uow, attempt_id, phase, command_id=reconcile_command_id)
        actor = actor_for_command(uow, reconcile_command_id or entry.command_id)
        author_name, author_email = _merge_author(uow.connection, actor)
        repair_branch = uow.connection.scalar(select(incident_repairs.c.maintenance_branch).where(
            incident_repairs.c.task_id == entry.task_id,
        ))
        incident_id = None
        if entry.state == "applying":
            incident_id = uow.connection.scalar(select(incident_repairs.c.incident_id).where(
                incident_repairs.c.task_id == entry.task_id))
    if entry.state in {"merged", "withdrawn"}:
        return {"entry_id": entry.entry_id, "state": entry.state}
    if reconciling:
        phase = "apply" if entry.state == "applying" else "prepare"
    with runtime.registry.admit(MAX_SOURCE_BYTES) as storage:
        with runtime._git(storage, entry.project_id, entry.task_id, source_id=entry.source.source_id) as reg_git:
            registered = reg_git.resolve_source(entry.project_id, entry.source.source_id, entry.source.source_revision)
            if repair_branch is not None:
                source_ok = registered == entry.source
            else:
                source_ok = registered.model_copy(update={"target_branch": entry.source.target_branch}) == entry.source
            if not source_ok:
                raise TaskBoundaryError("merge_source_changed")
        with runtime._git_for_source(storage, entry.source) as git:
            source = entry.source
            store = MergeGitStore(git)
            fixed = store.query(source, attempt_id)
            if phase == "prepare":
                if fixed is None:
                    if reconciling:
                        _record_unknown(
                            application, entry, "prepare",
                            reconcile_command_id or entry.command_id, "merge_prepare_unknown",
                        )
                        return {"entry_id": entry.entry_id, "state": "unknown"}
                    with UnitOfWork(application.control_engine) as uow:
                        _access(uow, attempt_id, phase, starting=True)
                    fixed = store.prepare(
                        source, attempt_id, entry.candidate.candidate_commit,
                        author_name=author_name, author_email=author_email,
                        timestamp=int(entry.created_at.timestamp()),
                    )
                if fixed.state == "pending":
                    _record_unknown(
                        application, entry, "prepare",
                        reconcile_command_id or entry.command_id, "merge_prepare_unknown",
                    )
                    return {"entry_id": entry.entry_id, "state": "unknown"}
                snapshot = None
                changed = ()
                if fixed.state == "prepared":
                    with git.integration_repository(source) as directory:
                        # 目标分支可能已经重命名文件，只核对本次合并相对目标分支新增的差异。
                        deadline = time.monotonic() + 60
                        before = read_commit_entries(directory, fixed.base_commit, source.source_prefix, deadline)
                        _, files = read_commit_files(directory, fixed.integrated_commit, source.source_prefix, deadline)
                        after = {item.path: GitTreeEntry(item.path, item.mode, item.blob_id) for item in files}
                        changed = tuple(sorted(path for path in before.keys() | after.keys()
                                               if before.get(path) != after.get(path)))
                        manifest_digest = retain_candidate_manifest(directory, files)
                    suffix = content_digest(attempt_id.encode("utf-8"))[7:]
                    snapshot = CandidateSnapshot(binding=entry.candidate.binding,
                        candidate_id="integration-candidate-" + suffix, candidate_commit=fixed.integrated_commit,
                        parent_commit=fixed.base_commit, freeze_operation_id=attempt_id,
                        storage_id="candidate-" + suffix, manifest_digest=manifest_digest)
                attempt = IntegrationAttempt(attempt_id=attempt_id, entry_id=entry.entry_id,
                    project_id=entry.project_id, task_id=entry.task_id, base_commit=fixed.base_commit,
                    candidate_commit=fixed.candidate_commit, state=fixed.state, snapshot=snapshot, changed_paths=changed,
                    conflict_paths=fixed.conflict_paths, conflict_paths_truncated=fixed.conflict_paths_truncated,
                    reason_code=fixed.reason_code)
                return _finish_prepare(application, entry, attempt, reconcile_command_id or entry.command_id)
            return _execute_apply(runtime, entry, fixed, store, storage, reconcile_command_id, incident_id)


def _execute_apply(runtime, entry, fixed, store, storage, reconcile_command_id, incident_id):
    if fixed is None or fixed.state != "prepared":
        raise TaskBoundaryError("integration_final_candidate_required")
    application, source = runtime.merges, entry.source
    command_id = reconcile_command_id or entry.apply_command_id

    @contextmanager
    def start_gate():
        with UnitOfWork(application.control_engine) as uow:
            _access(uow, entry.attempt_id, "apply", starting=True, command_id=command_id)
            # 保持证据有效性检查与有界 Git 引用更新有序。
            yield

    outcome = {"applied": "merged", "closed": "closed", "unknown": "unknown"}.get(fixed.apply_state)
    if outcome is None:
        try:
            if reconcile_command_id is not None:
                with start_gate():
                    outcome = "unknown"
            else:
                storage.observe()
                outcome = store.apply(source, entry.attempt_id, fixed.base_commit, fixed.integrated_commit,
                                      start_gate=start_gate)
        except TaskBoundaryError as error:
            if error.code not in _CLOSE_APPLY_ON:
                raise
            outcome = store.close_apply(source, entry.attempt_id)
    tip = store.current_tip(source) if outcome == "baseline_changed" else None
    backmerge = None
    if outcome == "merged" and incident_id:
        # 只有回合并任务从项目主分支取起点，维护分支的所有操作都用入队时登记的来源。
        with runtime._git(storage, entry.project_id, source_id=source.source_id) as git:
            main = git.resolve_source(entry.project_id, source.source_id, source.source_revision)
            backmerge = BackmergeSource(incident_id=incident_id, main_commit=MergeGitStore(git).current_tip(main),
                main_branch=main.target_branch, integrated_commit=fixed.integrated_commit)
    return _finish_apply(
        application, entry, outcome, command_id, tip, backmerge,
        integrated_commit=fixed.integrated_commit,
    )


def _finish_prepare(application, original, attempt, command_id):
    with UnitOfWork(application.engine) as uow:
        actor = actor_for_command(uow, command_id)
        task, _ = lock_task_access(uow, actor, original.task_id, "candidate.submit")
        entry = read_entry(uow.connection, original.entry_id, for_update=True)
        if entry.attempt_id != attempt.attempt_id:
            raise TaskBoundaryError("integration_attempt_not_current")
        saved = read_attempt(uow.connection, attempt.attempt_id)
        if saved is not None:
            attempt = saved
        else:
            if attempt.changed_paths:
                writable_globs, protected_globs = read_writable_policy(
                    uow.connection, entry.project_id, read_declaration(uow.connection, task),
                )
                composition = latest_composition(uow.connection, task, candidate_id=entry.candidate.candidate_id)
                if composition is not None:
                    source_globs = tuple(glob for src in composition.sources for glob in src.writable_globs)
                    denied = [
                        path for path in attempt.changed_paths
                        if not is_path_allowed(path, writable_globs, protected_globs)
                        or not is_path_allowed(path, source_globs, protected_globs)
                    ]
                else:
                    denied = [
                        path for path in attempt.changed_paths
                        if not is_path_allowed(path, writable_globs, protected_globs)
                    ]
                if denied:
                    attempt = attempt.model_copy(update={
                        "state": "conflict", "snapshot": None, "changed_paths": (),
                        "reason_code": "candidate_path_not_allowed",
                        "conflict_paths": tuple(denied[:128]), "conflict_paths_truncated": len(denied) > 128,
                    })
            record_event(uow, entry, attempt.attempt_id, "integration.prepared", attempt, original.command_id)
        if entry.state == "preparing":
            entry = save_entry(uow.connection, entry,
                state="awaiting_evidence" if attempt.state == "prepared" else "conflict")
        if (application.client is not None and not task["is_internal"]
                and task["state"] == "active" and task["cancel_requested_at"] is None
                and not task["ordinary_progress_closed"]
                and entry.state in {"awaiting_evidence", "conflict"}):
            enqueue_autopilot(
                uow, application.client, "task.after_merge_prepared",
                entry.task_id, original.command_id, f"auto-merge-prepared-{attempt.attempt_id}",
            )
        return {"entry_id": entry.entry_id, "state": entry.state}


def _finish_apply(application, original, outcome, command_id, tip, backmerge, *, integrated_commit: str | None = None):
    if outcome == "unknown":
        _record_unknown(application, original, "apply", command_id, "merge_apply_unknown")
        return {"entry_id": original.entry_id, "state": "unknown"}
    with UnitOfWork(application.engine) as uow:
        actor = actor_for_command(uow, command_id)
        task, authorization = lock_task_access(uow, actor, original.task_id, "candidate.submit")
        entry = read_entry(uow.connection, original.entry_id, for_update=True)
        if entry.attempt_id != original.attempt_id:
            raise TaskBoundaryError("integration_attempt_not_current")
        if entry.state in {"merged", "withdrawn"}:
            return {"entry_id": entry.entry_id, "state": entry.state}
        if outcome in {"merged", "closed"}:
            state = "merged" if outcome == "merged" else "withdrawn"
            entry = save_entry(uow.connection, entry, state=state)
            if outcome == "merged" and integrated_commit:
                observed_at = uow.connection.scalar(select(func.clock_timestamp()))
                register_task_commit(
                    uow.connection, entry.project_id, entry.source.source_id,
                    integrated_commit, observed_at, authorization.envelope,
                )
                enqueue_auto_push_after_merge_in_uow(
                    uow, application.client,
                    project_id=entry.project_id,
                    source=entry.source,
                    attempt_id=original.attempt_id,
                    merge_command_id=command_id,
                )
            record_event(uow, entry, "merge-completed-" + original.attempt_id, "integration." + state,
                         entry, command_id)
            if backmerge:
                create_backmerge(uow, actor, authorization, task, entry, backmerge)
            if (outcome == "merged" and application.client is not None
                    and not task["is_internal"] and task["state"] == "active"
                    and task["cancel_requested_at"] is None and not task["ordinary_progress_closed"]):
                enqueue_autopilot(
                    uow, application.client, "task.after_merge_applied",
                    entry.task_id, command_id, f"auto-after-merge-{original.attempt_id}",
                )
        else:
            suffix = content_digest((original.attempt_id + ":" + tip).encode("utf-8"))[7:]
            entry = save_entry(
                uow.connection, entry, state="queued", attempt_id="merge-attempt-" + suffix,
                command_id=original.apply_command_id, review_id=None,
                verification_report_id=None, build_operation_id=None, apply_command_id=None,
            )
            record_event(uow, entry, "merge-requeued-" + suffix, "integration.baseline_changed",
                         entry, original.apply_command_id)
        application.start_head(uow, entry.project_id, entry.source.source_id, entry.source.target_branch)
        entry = read_entry(uow.connection, entry.entry_id)
        return {"entry_id": entry.entry_id, "state": entry.state, "attempt_id": entry.attempt_id}
