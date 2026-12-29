"""按 (project_id, source_id, target_branch) 分队列集成与人工审查命令。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import insert, select

from database.commands import get_by_id, lock_and_get, save_result
from database.uow import UnitOfWork
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import check_task_revisions, require_ordinary_progress, task_resource
from modules.tasks.records import read_registered_reference, reference_key
from modules.execution.operation_index import register_operation
from modules.integration.candidates import current_candidate_input
from modules.integration.composition import latest_composition
from modules.integration.merge_options import (
    eligible_build_operation_ids, eligible_report_ids, original_candidate, task_acceptance_mode, task_queue_view,
)
from modules.integration.merge_records import (
    IN_PROGRESS, active_task_entries, list_entries_page, queue_head, queue_rank_for_entry,
    read_attempt, read_entry, read_review, save_entry,
)
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    build_completion_projection, current_merge_candidates, verified_final, verified_final_build,
)
from modules.integration.workflow_evidence import verified_code_only_merge, workflow_skips_build
from modules.sync.events import append_event
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.integration.merge_queue import (
    AdvanceMergeRequest,
    EnqueueMergeRequest,
    IntegrationReview,
    MERGE_SCHEMA,
    MergeQueueEntry,
    MergeQueuePage,
    MergeQueueView,
    ReviewMergeRequest,
)
from packages.contracts.workspaces.git import git_branch_ref


class _ScopedRequest(Contract):
    entry_id: Identifier | None
    request: EnqueueMergeRequest | AdvanceMergeRequest | ReviewMergeRequest


def record_event(uow, entry, event_id, event_type, value, command_id):
    append_event(uow.connection, command_id=command_id, project_id=entry.project_id,
        aggregate_kind="integration", aggregate_id=entry.entry_id, aggregate_version=entry.version,
        event_id=event_id, event_type=event_type, schema_version=MERGE_SCHEMA, payload=value)


def check_entry_task(connection, task, entry):
    if (entry.task_id != task["task_id"] or entry.project_id != task["project_id"]
            or entry.control_revision != task["control_revision"]
            or entry.input_validity_revision != task["input_validity_revision"]
            or current_candidate_input(connection, task) != reference_key(entry.project_id, entry.source_input_set_ref)):
        raise TaskBoundaryError("merge_inputs_not_current")
    current_merge_candidates(connection, task, entry.candidate)


def _normalize_target_branch(branch: str) -> str:
    cleaned = branch.strip()
    full_ref = cleaned if cleaned.startswith("refs/heads/") else f"refs/heads/{cleaned}"
    try:
        return git_branch_ref(full_ref)
    except ValueError:
        raise TaskBoundaryError("git_target_branch_invalid", status_code=422) from None


def dispatch_merge(uow, enqueue_operation, entry, phase, command):
    if enqueue_operation is None:
        return
    prefix = f"reconcile-{command.command_id}" if phase == "reconcile" else phase
    operation_id = f"merge-{prefix}-{entry.attempt_id}"
    enqueue_operation(uow, operation_id, command.command_id, operation_id, entry.version, command.request_digest)


def start_head(uow, enqueue_operation, entry):
    head = queue_head(uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch)
    if head is not None and head.state == "queued":
        head = save_entry(uow.connection, head, state="preparing")
        command = get_by_id(uow.connection, head.command_id)
        dispatch_merge(uow, enqueue_operation, head, "prepare", command.envelope)


def finish_entry(uow, entry, state, command_id, version):
    entry = save_entry(uow.connection, entry, state=state, version=version)
    record_event(uow, entry, "merge-completed-" + entry.attempt_id, "integration." + state, entry, command_id)
    return entry


def cancel_task_merges(context: TaskCommandContext, client):
    """取消命令已锁定项目和任务，先撤回本任务所有未执行条目，再唤醒对应分支。"""
    uow, command = context.uow, context.envelope
    enqueue = engineering_enqueuer(client, "integration")
    queues = {}
    statement = active_task_entries(context.task["task_id"]).with_for_update()
    for data in uow.connection.scalars(statement):
        entry = MergeQueueEntry.model_validate(data)
        if entry.state in IN_PROGRESS:
            dispatch_merge(uow, enqueue, entry, "reconcile", command)
            continue
        finish_entry(uow, entry, "withdrawn", command.command_id, context.task["version"])
        queues[entry.source.source_id, entry.source.target_branch] = entry
    for entry in queues.values():
        start_head(uow, enqueue, entry)


class MergeQueueApplication:
    def __init__(self, engine, control_engine, *, enqueue_operation=None, client=None):
        self.engine, self.control_engine = engine, control_engine
        self.enqueue_operation = enqueue_operation
        self.client = client

    def _prepare(self, uow, actor, task_id, request, key, entry_id=None):
        action = "review.submit" if isinstance(request, ReviewMergeRequest) else "candidate.submit"
        task, authorization = lock_task_access(uow, actor, task_id, action)
        resource = task_resource(task)
        intent = CommandIntent(request_schema_revision=MERGE_SCHEMA, caller=actor.principal,
            scope=resource.scope, target=resource.target_scope, action=action,
            expected_resource_revision=request.expected_version)
        command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
            request_digest=request_digest(intent, _ScopedRequest(entry_id=entry_id, request=request)))
        return TaskCommandContext(uow, actor, task, authorization, command), lock_and_get(uow.connection, command)

    def enqueue(self, actor, task_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            context, previous = self._prepare(uow, actor, task_id, request, idempotency_key)
            if previous is not None:
                return MergeQueueEntry.model_validate(previous.result)
            task, command = context.task, context.envelope
            require_ordinary_progress(uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            candidate, source, input_set = original_candidate(uow.connection, task, request.candidate_id)
            # 用户和 Worker 可能先后提交同一个候选。沿用原条目及其合并结果。
            existing = uow.connection.scalar(select(merge_queue.c.record_json).where(
                merge_queue.c.task_id == task_id,
                merge_queue.c.source_id == source.source_id,
                merge_queue.c.target_branch == source.target_branch,
                merge_queue.c.state != "withdrawn",
                merge_queue.c.record_json["candidate"]["candidate_id"].astext == candidate.candidate_id,
            ))
            if existing is not None:
                entry = MergeQueueEntry.model_validate(existing)
                save_result(uow.connection, command, entry, status_code=202, authorization=context.authorization.envelope)
                return entry
            acceptance_mode = task_acceptance_mode(uow.connection, task)
            update_task(context)
            entry = MergeQueueEntry(
                entry_id="merge-entry-" + command.command_id, command_id=command.command_id,
                project_id=task["project_id"], task_id=task_id, version=context.task["version"],
                control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
                source_input_set_ref=input_set, source=source, candidate=candidate,
                state="queued", attempt_id="merge-attempt-" + command.command_id,
                acceptance_mode=acceptance_mode, created_at=datetime.now(UTC),
            )
            register_operation(
                uow.connection, operation_id=entry.entry_id, project_id=entry.project_id, kind="merge",
                owner_kind="task", owner_id=task_id, task_id=task_id, record_id=entry.entry_id,
                command_id=command.command_id, request_digest=command.request_digest, authorization_action=command.action,
                input_version=str(entry.input_validity_revision), control_revision=entry.control_revision,
            )
            uow.connection.execute(insert(merge_queue).values(
                entry_id=entry.entry_id, project_id=entry.project_id,
                source_id=entry.source.source_id, target_branch=entry.source.target_branch,
                task_id=task_id, state=entry.state, record_json=entry.model_dump(mode="json"),
            ))
            record_event(uow, entry, "merge-enqueued-" + command.command_id, "integration.enqueued", entry, command.command_id)
            save_result(uow.connection, command, entry, status_code=202, authorization=context.authorization.envelope)
            start_head(uow, self.enqueue_operation, entry)
            return entry

    def review(self, actor, entry_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            entry = read_entry(uow.connection, entry_id)
            context, previous = self._prepare(uow, actor, entry.task_id, request, idempotency_key, entry_id)
            if previous is not None:
                return IntegrationReview.model_validate(previous.result)
            entry = read_entry(uow.connection, entry_id, for_update=True)
            self._guard(context, entry, request)
            if actor.authentication_source != "device_session" or entry.state != "awaiting_evidence":
                raise TaskBoundaryError("integration_human_review_required", status_code=403)
            if request.verification_report_id is not None:
                attempt, view = verified_final(uow.connection, context.task, entry, request.verification_report_id)
                if (request.build_operation_id is not None
                        and request.build_operation_id != view.report.build_operation_id):
                    raise TaskBoundaryError("integration_final_evidence_required")
                input_set_ref = view.report.evidence.input_set_ref
                report_id = view.report.report_id
                build_op_id = view.report.build_operation_id
            elif entry.acceptance_mode == "none" and request.build_operation_id is not None:
                bview = verified_final_build(uow.connection, context.task, entry, request.build_operation_id)
                attempt = read_attempt(uow.connection, entry.attempt_id)
                declaration = read_declaration(uow.connection, context.task)
                acceptance = read_registered_reference(
                    uow.connection, entry.project_id, declaration.acceptance_assets_ref,
                )
                proj = build_completion_projection(bview, entry, acceptance)
                input_set_ref = proj.input_set_ref
                report_id = None
                build_op_id = bview.record.operation_id
            else:
                raise TaskBoundaryError("integration_final_evidence_required")
            review = IntegrationReview(
                review_id="merge-review-" + context.envelope.command_id,
                entry_id=entry_id, attempt_id=attempt.attempt_id,
                integrated_commit=attempt.snapshot.candidate_commit, input_set_ref=input_set_ref,
                verification_report_id=report_id, build_operation_id=build_op_id,
                conclusion=request.conclusion, reason=request.reason,
                reviewed_by=actor.principal, authorization_decision_id=context.authorization.envelope.decision_id,
                reviewed_at=datetime.now(UTC),
            )
            update_task(context)
            entry = save_entry(uow.connection, entry, review_id=review.review_id, version=context.task["version"])
            record_event(uow, entry, review.review_id, "integration.reviewed", review, context.envelope.command_id)
            save_result(uow.connection, context.envelope, review, status_code=201,
                        authorization=context.authorization.envelope)
            return review

    def _guard(self, context, entry, request):
        if isinstance(request, AdvanceMergeRequest) and request.action == "withdraw":
            check_task_revisions(context.task, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            if entry.attempt_id != request.attempt_id:
                raise TaskBoundaryError("integration_attempt_not_current")
            return
        require_ordinary_progress(context.uow.connection, entry.task_id, expected_version=request.expected_version,
            expected_control_revision=request.expected_control_revision,
            expected_input_validity_revision=request.expected_input_validity_revision)
        check_entry_task(context.uow.connection, context.task, entry)
        if entry.attempt_id != request.attempt_id:
            raise TaskBoundaryError("integration_attempt_not_current")

    def advance(self, actor, entry_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            entry = read_entry(uow.connection, entry_id)
            context, previous = self._prepare(uow, actor, entry.task_id, request, idempotency_key, entry_id)
            if previous is not None:
                return MergeQueueEntry.model_validate(previous.result)
            entry = read_entry(uow.connection, entry_id, for_update=True)
            if request.action == "reconcile":
                check_task_revisions(context.task, expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision)
                if entry.attempt_id != request.attempt_id or entry.state not in IN_PROGRESS:
                    raise TaskBoundaryError("merge_entry_not_reconcilable")
                save_result(uow.connection, context.envelope, entry, status_code=202,
                            authorization=context.authorization.envelope)
                dispatch_merge(uow, self.enqueue_operation, entry, "reconcile", context.envelope)
                return entry
            self._guard(context, entry, request)
            if entry.state in {"merged", "withdrawn"} or entry.state in IN_PROGRESS:
                raise TaskBoundaryError("merge_entry_not_actionable")
            values = {}
            if request.action == "merge":
                head = queue_head(
                    uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
                )
                if head is None or head.entry_id != entry_id:
                    raise TaskBoundaryError("merge_entry_not_head")
                if request.verification_report_id is not None:
                    attempt, view = verified_final(
                        uow.connection, context.task, entry, request.verification_report_id,
                    )
                    if not view.usable or len(view.report.failed_check_ids) != 0:
                        raise TaskBoundaryError("verification_not_applicable")
                    if (request.build_operation_id is not None
                            and request.build_operation_id != view.report.build_operation_id):
                        raise TaskBoundaryError("integration_final_evidence_required")
                    report_id = view.report.report_id
                    build_op_id = view.report.build_operation_id
                elif entry.acceptance_mode == "none" and request.build_operation_id is not None:
                    bview = verified_final_build(uow.connection, context.task, entry, request.build_operation_id)
                    attempt = read_attempt(uow.connection, entry.attempt_id)
                    report_id = None
                    build_op_id = bview.record.operation_id
                elif (
                    request.verification_report_id is None
                    and request.build_operation_id is None
                    and entry.acceptance_mode == "none"
                    and workflow_skips_build(uow.connection, context.task)
                ):
                    attempt = verified_code_only_merge(uow.connection, context.task, entry)
                    report_id = None
                    build_op_id = None
                else:
                    raise TaskBoundaryError("integration_final_evidence_required")
                review = read_review(uow.connection, entry.review_id)
                if review is not None and review.attempt_id == attempt.attempt_id and review.conclusion != "approved":
                    raise TaskBoundaryError("integration_review_required")
                values = dict(
                    state="applying",
                    verification_report_id=report_id,
                    build_operation_id=build_op_id,
                    apply_command_id=context.envelope.command_id,
                )
            elif request.action == "retry":
                values = dict(
                    state="queued",
                    attempt_id="merge-attempt-" + context.envelope.command_id,
                    command_id=context.envelope.command_id,
                    review_id=None,
                    verification_report_id=None,
                    build_operation_id=None,
                    apply_command_id=None,
                )
            else:
                values = dict(state="withdrawn")
            update_task(context)
            entry = save_entry(uow.connection, entry, version=context.task["version"], **values)
            record_event(uow, entry, "merge-command-" + context.envelope.command_id,
                         "integration.commanded", entry, context.envelope.command_id)
            save_result(uow.connection, context.envelope, entry, status_code=202,
                        authorization=context.authorization.envelope)
            if entry.state == "applying":
                dispatch_merge(uow, self.enqueue_operation, entry, "apply", context.envelope)
            else:
                start_head(uow, self.enqueue_operation, entry)
            return entry

    def query(self, actor, entry_id):
        with UnitOfWork(self.control_engine) as uow:
            entry = read_entry(uow.connection, entry_id)
            task, _ = lock_task_access(uow, actor, entry.task_id, "resource.read")
            attempt = read_attempt(uow.connection, entry.attempt_id)
            composition = latest_composition(uow.connection, task, candidate_id=entry.candidate.candidate_id)
            queue_rank, is_head = queue_rank_for_entry(uow.connection, entry)
            return MergeQueueView(
                entry=entry,
                attempt=attempt,
                composition=composition,
                review=read_review(uow.connection, entry.review_id),
                acceptance_mode=entry.acceptance_mode,
                eligible_report_ids=eligible_report_ids(uow.connection, task, entry, attempt),
                eligible_build_operation_ids=eligible_build_operation_ids(uow.connection, task, entry, attempt),
                queue_rank=queue_rank,
                is_head=is_head,
            )

    def get(self, actor, entry_id):
        return self.query(actor, entry_id)

    def for_task(self, actor, task_id):
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            return task_queue_view(uow.connection, task)

    def list(
        self,
        actor,
        project_id,
        *,
        source_id: str | None = None,
        target_branch: str | None = None,
        state: str | None = None,
        cursor: int | None = None,
        limit: int = 50,
    ) -> MergeQueuePage:
        from modules.identity.actors import AuthoritativeResource
        from modules.identity.authorization import authorize_current
        from modules.identity.locking import lock_current_subject, lock_project_policy

        normalized_branch = _normalize_target_branch(target_branch) if target_branch is not None else None
        with UnitOfWork(self.control_engine) as uow:
            lock_current_subject(uow, actor)
            lock_project_policy(uow, project_id)
            authorize_current(uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read")
            return list_entries_page(
                uow.connection,
                project_id,
                source_id=source_id,
                target_branch=normalized_branch,
                state=state,
                cursor=cursor,
                limit=limit,
            )
