"""按分支队首执行有界集成准备与原子 Git 发布。"""

from dataclasses import dataclass
import time
from contextlib import contextmanager
from typing import Literal

from sqlalchemy import func, select

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.tasks.autopilot import enqueue_autopilot
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import require_ordinary_progress
from modules.tasks.writable_paths import is_path_allowed, read_writable_policy
from modules.identity.actors import actor_for_command
from modules.identity.tables import users
from modules.integration.composition import latest_composition
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_queue import check_entry_task, finish_entry, record_event, start_head
from modules.integration.merge_records import (
    IN_PROGRESS, entry_for_attempt, queue_head, read_attempt, read_entry, read_review, save_entry,
)
from modules.integration.merge_validity import verified_final, verified_final_build
from modules.integration.workflow_evidence import verified_code_only_merge, workflow_skips_build
from modules.repositories.push import enqueue_auto_push_after_merge_in_uow
from modules.repositories.revisions import (
    register_source_revision_in_uow,
    update_repository_head_in_uow,
)
from modules.sync.tables import event_log
from modules.workflow.hooks import call_hook, require_hook
from modules.workspaces.candidate_view import retain_candidate_manifest
from modules.common.git_objects import GitTreeEntry, read_commit_entries, read_commit_files
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.integration.merge_queue import IntegrationAttempt
from packages.contracts.projects.sources import make_source_revision_id
from packages.contracts.workspaces.git import CandidateSnapshot, MAX_SOURCE_BYTES, content_digest


_CLOSE_APPLY_ON = {
    "merge_inputs_not_current", "input_not_current", "verification_not_applicable",
    "integration_final_evidence_required", "task_progress_closed",
}


class _MergeOutcomeUnknown(Contract):
    entry_id: Identifier
    attempt_id: Identifier
    phase: Literal["prepare", "apply"]
    reason_code: Identifier


@dataclass(frozen=True, slots=True)
class _MergedRevisionInfo:
    source_revision_id: str
    tree_id: str
    file_manifest_digest: str


def _retain_merged_revision(git, source, integrated_commit: str | None) -> _MergedRevisionInfo | None:
    """合入成功后校验提交树并在裸仓写入私有保活引用，供只读源码版本长期复用。"""
    if not integrated_commit:
        return None
    tree = git.inspect_commit(source, integrated_commit, require_branch_ancestor=False)
    source_revision_id = make_source_revision_id(source.source_id, integrated_commit, source.source_prefix)
    git.retain_revision_ref(source, source_revision_id, integrated_commit)
    return _MergedRevisionInfo(
        source_revision_id=source_revision_id,
        tree_id=tree.tree_id,
        file_manifest_digest=tree.manifest_digest,
    )


def _lock_merge_task(uow, entry, command_id):
    actor = actor_for_command(uow, command_id)
    action = "candidate.submit"
    if command_id not in (entry.command_id, entry.apply_command_id):
        # 取消任务只要求 task.cancel，核对不需要获得提交候选的权限。
        action = get_by_id(uow.connection, command_id).envelope.action
        if action not in ("task.cancel", "candidate.submit"):
            raise TaskBoundaryError("merge_operation_invalid")
    task, authorization = lock_task_access(uow, actor, entry.task_id, action)
    return actor, task, authorization


def _record_unknown(application, original, command_id, reason_code=None):
    phase = "apply" if original.state == "applying" else "prepare"
    event_type = f"integration.{phase}_unknown"
    result = {"entry_id": original.entry_id, "state": "unknown"}
    with UnitOfWork(application.engine) as uow:
        _lock_merge_task(uow, original, command_id)
        entry = read_entry(uow.connection, original.entry_id, for_update=True)
        if entry.attempt_id != original.attempt_id or entry.state != original.state:
            return {"entry_id": entry.entry_id, "state": entry.state}
        latest = uow.connection.execute(select(event_log.c.event_type, event_log.c.payload).where(
            event_log.c.project_id == entry.project_id,
            event_log.c.aggregate_kind == "integration",
            event_log.c.aggregate_id == entry.entry_id,
        ).order_by(event_log.c.created_at.desc(), event_log.c.aggregate_version.desc()).limit(1)).mappings().one_or_none()
        if (latest is not None and latest["event_type"] == event_type
                and isinstance(latest["payload"], dict)
                and latest["payload"].get("attempt_id") == entry.attempt_id):
            return result
        record_event(
            uow, entry, None, event_type,
            _MergeOutcomeUnknown(
                entry_id=entry.entry_id, attempt_id=entry.attempt_id,
                phase=phase, reason_code=reason_code or f"merge_{phase}_unknown",
            ),
            command_id,
        )
    return result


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
    actor, task, _ = _lock_merge_task(uow, entry, command_id)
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
            elif (
                entry.verification_report_id is None
                and entry.build_operation_id is None
                and entry.acceptance_mode == "none"
                and workflow_skips_build(uow.connection, task)
            ):
                attempt = verified_code_only_merge(uow.connection, task, entry)
            else:
                raise TaskBoundaryError("integration_final_evidence_required")
            review = read_review(uow.connection, entry.review_id)
            if review is not None and attempt is not None and review.attempt_id == attempt.attempt_id and review.conclusion != "approved":
                raise TaskBoundaryError("integration_review_required")
        require_ordinary_progress(uow.connection, task["task_id"], expected_version=task["version"],
            expected_control_revision=entry.control_revision,
            expected_input_validity_revision=entry.input_validity_revision)
    return entry, actor, task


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
        entry, actor, task = _access(uow, attempt_id, phase, command_id=reconcile_command_id)
        cancelled = task["cancel_requested_at"] is not None
        if entry.state not in IN_PROGRESS:
            return {"entry_id": entry.entry_id, "state": entry.state}
        author_name, author_email = _merge_author(uow.connection, actor)
        incident_id = None
        if entry.state == "applying" and not cancelled:
            incident_id = call_hook("operations.read_task_repair_incident_id", uow.connection, entry.task_id)
    if reconciling:
        phase = "apply" if entry.state == "applying" else "prepare"
    command_id = reconcile_command_id or entry.apply_command_id or entry.command_id
    with runtime.registry.admit(MAX_SOURCE_BYTES) as storage:
        with runtime._git(storage, entry.project_id, entry.task_id, source_id=entry.source.source_id) as reg_git:
            registered = reg_git.resolve_source(entry.project_id, entry.source.source_id, entry.source.source_revision)
            if registered != entry.source:
                raise TaskBoundaryError("merge_source_changed")
        with runtime._git_for_source(storage, entry.source) as git:
            source = entry.source
            store = MergeGitStore(git)
            try:
                fixed = store.query(source, attempt_id)
            except WorkspaceFileError as error:
                return _record_unknown(application, entry, command_id, error.code)
            if cancelled:
                if fixed is not None and fixed.state == "prepared":
                    outcome = store.close_apply(source, attempt_id)
                elif entry.state == "preparing":
                    # Git 已确认没有写分支的记录。准备中断可能只留下意图，没有结果。
                    outcome = "closed"
                else:
                    outcome = "unknown"
                merged_revision = (
                    _retain_merged_revision(git, source, fixed.integrated_commit)
                    if outcome == "merged" and fixed is not None else None
                )
                return _finish_apply(
                    application, entry, outcome, command_id,
                    integrated_commit=fixed.integrated_commit if fixed else None,
                    merged_revision=merged_revision,
                )
            if phase == "prepare":
                if fixed is None:
                    if reconciling:
                        return _record_unknown(application, entry, command_id)
                    with UnitOfWork(application.control_engine) as uow:
                        _access(uow, attempt_id, phase, starting=True)
                    fixed = store.prepare(
                        source, attempt_id, entry.candidate.candidate_commit,
                        author_name=author_name, author_email=author_email,
                        timestamp=int(entry.created_at.timestamp()),
                    )
                if fixed.state == "pending":
                    return _record_unknown(application, entry, command_id)
                return _finish_prepare(application, entry, _integration_attempt(git, entry, fixed), command_id)
            return _execute_apply(runtime, entry, fixed, store, storage, git, reconcile_command_id, incident_id)


def _integration_attempt(git, entry, fixed):
    source, attempt_id = entry.source, entry.attempt_id
    snapshot = None
    changed = ()
    if fixed.state == "prepared":
        with git.integration_repository(source) as directory:
            # 目标分支可能已经重命名文件，只核对本次合并相对目标分支新增的差异。
            deadline = time.monotonic() + 60
            before = read_commit_entries(directory, fixed.base_commit, source.source_prefix, deadline)
            _, files = read_commit_files(directory, fixed.integrated_commit, source.source_prefix, deadline)
            after = {item.path: GitTreeEntry(item.path, item.mode, item.blob_id) for item in files}
            changed = tuple(sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path)))
            manifest_digest = retain_candidate_manifest(directory, files)
        suffix = content_digest(attempt_id.encode("utf-8"))[7:]
        snapshot = CandidateSnapshot(
            binding=entry.candidate.binding,
            source_revision_id=entry.candidate.binding.source_revision_id,
            candidate_kind="integration_candidate",
            candidate_id="integration-candidate-" + suffix,
            candidate_commit=fixed.integrated_commit,
            parent_commit=fixed.base_commit,
            freeze_operation_id=attempt_id,
            storage_id="candidate-" + suffix,
            manifest_digest=manifest_digest,
        )
    return IntegrationAttempt(attempt_id=attempt_id, entry_id=entry.entry_id,
        project_id=entry.project_id, task_id=entry.task_id, base_commit=fixed.base_commit,
        candidate_commit=fixed.candidate_commit, state=fixed.state, snapshot=snapshot, changed_paths=changed,
        conflict_paths=fixed.conflict_paths, conflict_paths_truncated=fixed.conflict_paths_truncated,
        reason_code=fixed.reason_code)


def _execute_apply(runtime, entry, fixed, store, storage, git, reconcile_command_id, incident_id):
    application, source = runtime.merges, entry.source
    command_id = reconcile_command_id or entry.apply_command_id
    if fixed is None or fixed.state != "prepared":
        return _record_unknown(application, entry, command_id)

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
    merged_revision = _retain_merged_revision(git, source, fixed.integrated_commit) if outcome == "merged" else None
    backmerge = None
    if outcome == "merged" and incident_id:
        # 只有回合并任务从项目主分支取起点，维护分支的所有操作都用入队时登记的来源。
        with runtime._git(storage, entry.project_id, source_id=source.source_id) as main_git:
            main = main_git.resolve_source(entry.project_id, source.source_id, source.source_revision)
            backmerge = {
                "incident_id": incident_id,
                "main_commit": MergeGitStore(main_git).current_tip(main),
                "main_branch": main.target_branch,
                "integrated_commit": fixed.integrated_commit,
            }
    return _finish_apply(
        application, entry, outcome, command_id, tip, backmerge,
        integrated_commit=fixed.integrated_commit,
        merged_revision=merged_revision,
    )


def _finish_prepare(application, original, attempt, command_id):
    with UnitOfWork(application.engine) as uow:
        _, task, _ = _lock_merge_task(uow, original, command_id)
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
            if task["cancel_requested_at"] is not None:
                entry = finish_entry(uow, entry, "withdrawn", command_id, task["version"])
                start_head(uow, application.enqueue_operation, entry)
                call_hook("collaboration.enqueue_cancellation_if_ready", uow, application.client, task)
            else:
                entry = save_entry(uow.connection, entry,
                    state="awaiting_evidence" if attempt.state == "prepared" else "conflict")
        if (application.client is not None
                and task["state"] == "active" and task["cancel_requested_at"] is None
                and not task["ordinary_progress_closed"]
                and entry.state in {"awaiting_evidence", "conflict"}):
            enqueue_autopilot(
                uow,
                application.client,
                "task.after_merge_prepared",
                entry.task_id,
                original.command_id,
                f"auto-merge-prepared-{attempt.attempt_id}",
                trigger_kind="merge_prepared",
                related_object_kind="merge_attempt",
                related_object_id=attempt.attempt_id,
            )
        return {"entry_id": entry.entry_id, "state": entry.state}


def _finish_apply(
    application,
    original,
    outcome,
    command_id,
    tip=None,
    backmerge=None,
    *,
    integrated_commit=None,
    merged_revision: _MergedRevisionInfo | None = None,
):
    if outcome == "unknown":
        return _record_unknown(application, original, command_id)
    with UnitOfWork(application.engine) as uow:
        actor, task, authorization = _lock_merge_task(uow, original, command_id)
        entry = read_entry(uow.connection, original.entry_id, for_update=True)
        if entry.attempt_id != original.attempt_id:
            raise TaskBoundaryError("integration_attempt_not_current")
        if entry.state in {"merged", "withdrawn"}:
            return {"entry_id": entry.entry_id, "state": entry.state}
        cancelled = task["cancel_requested_at"] is not None
        if outcome in {"merged", "closed"} or cancelled:
            state = "merged" if outcome == "merged" else "withdrawn"
            entry = finish_entry(uow, entry, state, command_id, task["version"])
            if outcome == "merged" and integrated_commit:
                observed_at = uow.connection.scalar(select(func.clock_timestamp()))
                if merged_revision is not None:
                    revision_record = register_source_revision_in_uow(
                        uow.connection,
                        project_id=entry.project_id,
                        repository_id=entry.source.source_id,
                        branch=entry.source.target_branch,
                        commit_sha=integrated_commit,
                        subdirectory=entry.source.source_prefix,
                        tree_id=merged_revision.tree_id,
                        file_manifest_digest=merged_revision.file_manifest_digest,
                        origin_kind="merge",
                        origin_operation_id=original.attempt_id,
                        command_id=command_id,
                        authorization_decision_id=authorization.envelope.decision_id,
                        created_at=observed_at,
                    )
                    # 仅当合入的是仓库默认主分支时刷新仓库的最新版本指针，维护分支不覆盖主分支。
                    update_repository_head_in_uow(
                        uow.connection,
                        project_id=entry.project_id,
                        repository_id=entry.source.source_id,
                        target_branch=entry.source.target_branch,
                        latest_source_revision_id=revision_record.source_revision_id,
                        latest_commit=integrated_commit,
                    )
                require_hook("collaboration.register_task_commit")(
                    uow.connection, entry.project_id, entry.source.source_id,
                    integrated_commit, observed_at, authorization.envelope,
                )
                if not cancelled:
                    enqueue_auto_push_after_merge_in_uow(
                        uow, application.client,
                        project_id=entry.project_id,
                        task_id=entry.task_id,
                        source=entry.source,
                        integrated_commit=integrated_commit,
                        attempt_id=original.attempt_id,
                        merge_command_id=command_id,
                    )
            if backmerge and not cancelled:
                require_hook("operations.create_backmerge")(uow, actor, authorization, task, entry, backmerge)
            if (outcome == "merged" and application.client is not None
                    and task["state"] == "active"
                    and task["cancel_requested_at"] is None and not task["ordinary_progress_closed"]):
                enqueue_autopilot(
                    uow,
                    application.client,
                    "task.after_merge_applied",
                    entry.task_id,
                    command_id,
                    f"auto-after-merge-{original.attempt_id}",
                    trigger_kind="merge_applied",
                    related_object_kind="merge_attempt",
                    related_object_id=original.attempt_id,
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
        start_head(uow, application.enqueue_operation, entry)
        if cancelled:
            call_hook("collaboration.enqueue_cancellation_if_ready", uow, application.client, task)
        entry = read_entry(uow.connection, entry.entry_id)
        return {"entry_id": entry.entry_id, "state": entry.state, "attempt_id": entry.attempt_id}
