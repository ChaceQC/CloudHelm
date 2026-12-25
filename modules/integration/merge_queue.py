"""按 (project_id, source_id, target_branch) 分队列集成与人工审查命令。"""

from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from uuid import uuid4

from sqlalchemy import insert, select

from database.commands import get_by_id, lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_task_revisions, require_ordinary_progress, task_resource
from modules.collaboration.records import read_registered_reference, reference_key
from modules.integration.candidates import _current_input
from modules.integration.composition import latest_composition
from modules.integration.git_merge import MergeGitStore
from modules.integration.merge_options import (
    eligible_build_operation_ids, eligible_report_ids, original_candidate, task_acceptance_mode, task_queue_view,
)
from modules.integration.merge_records import (
    list_entries_page, queue_head, queue_rank_for_entry, read_attempt, read_entry, read_review, save_entry,
)
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    build_completion_projection, current_merge_candidates, verified_final, verified_final_build,
)
from modules.operations.repair_tables import incident_repairs
from modules.projects.tables import project_deliveries
from modules.sync.events import append_event
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.workspace_git import RegisteredGitSource, git_branch_ref
from packages.contracts.p2.merge_queue import (
    MERGE_SCHEMA, AdvanceMergeRequest, EnqueueMergeRequest, IntegrationReview, MergeQueueEntry,
    MergeQueuePage, MergeQueueView, ReviewMergeRequest,
)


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
            or _current_input(connection, task) != reference_key(entry.project_id, entry.source_input_set_ref)):
        raise TaskBoundaryError("merge_inputs_not_current")
    current_merge_candidates(connection, task, entry.candidate)


def _normalize_target_branch(branch: str) -> str:
    cleaned = branch.strip()
    full_ref = cleaned if cleaned.startswith("refs/heads/") else f"refs/heads/{cleaned}"
    try:
        return git_branch_ref(full_ref)
    except ValueError:
        raise TaskBoundaryError("git_target_branch_invalid", status_code=422) from None


def _verify_bare_branch_exists(source: RegisteredGitSource, *, git_root=None) -> None:
    if git_root is not None:
        try:
            with closing(GitObjectStore(git_root)) as git:
                git.register_source(source)
                MergeGitStore(git).current_tip(source)
            return
        except WorkspaceFileError as error:
            raise TaskBoundaryError(error.code, status_code=422) from None
    registry_module = import_module("services.dev-runner.engineering_registry")
    registration = registry_module.load_registration()
    if registration is None:
        raise TaskBoundaryError("git_target_branch_unavailable", status_code=422)
    try:
        with (
            registry_module.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            git.register_source(source)
            MergeGitStore(git).current_tip(source)
    except WorkspaceFileError as error:
        raise TaskBoundaryError(error.code, status_code=422) from None
    except (OSError, registry_module.DevelopmentStorageError, registry_module.EngineeringRegistryError):
        raise TaskBoundaryError("git_target_branch_unavailable", status_code=422) from None


def _resolve_target_source(
    connection, task_id: str, source: RegisteredGitSource, requested_branch: str | None, *, git_root=None,
) -> RegisteredGitSource:
    target = connection.scalar(select(project_deliveries.c.target_branch).where(
        project_deliveries.c.task_id == task_id,
    ))
    if target is not None:
        if requested_branch is not None and _normalize_target_branch(requested_branch) != target:
            raise TaskBoundaryError("delivery_branch_mismatch", status_code=422)
        requested_branch = target
    if requested_branch is None:
        return source
    resolved_branch = _normalize_target_branch(requested_branch)
    repair_branch = connection.scalar(select(incident_repairs.c.maintenance_branch).where(
        incident_repairs.c.task_id == task_id,
    ))
    if repair_branch is not None and resolved_branch != repair_branch:
        raise TaskBoundaryError("repair_branch_override_forbidden", status_code=422)
    resolved_source = source.model_copy(update={"target_branch": resolved_branch})
    if resolved_branch != source.target_branch or git_root is not None:
        _verify_bare_branch_exists(resolved_source, git_root=git_root)
    return resolved_source


class MergeQueueApplication:
    def __init__(self, engine, control_engine, *, enqueue_operation=None, client=None, git_root=None):
        self.engine, self.control_engine = engine, control_engine
        self.enqueue_operation = enqueue_operation
        self.client = client
        self.git_root = git_root

    def _dispatch(self, uow, entry, phase, command_id):
        if self.enqueue_operation is not None:
            command = get_by_id(uow.connection, command_id)
            # 新命令在派发前已由同一调用方写入 commands 表。
            self.enqueue_operation(uow, "merge-" + phase + "-" + entry.attempt_id,
                command_id, "merge-" + phase + "-" + entry.attempt_id, entry.version, command.envelope.request_digest)

    def start_head(self, uow, project_id, source_id=None, target_branch=None):
        head = queue_head(uow.connection, project_id, source_id, target_branch)
        if head is not None and head.state == "queued":
            head = save_entry(uow.connection, head, state="preparing")
            self._dispatch(uow, head, "prepare", head.command_id)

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
            candidate, source, input_set, composed = original_candidate(uow.connection, task, request.candidate_id)
            source = _resolve_target_source(
                uow.connection, task_id, source, request.target_branch, git_root=self.git_root,
            )
            if composed:
                # _prepare 已锁住任务；同一候选在同一目标分支重复提交时只入队一次。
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
            uow.connection.execute(insert(merge_queue).values(
                entry_id=entry.entry_id, project_id=entry.project_id,
                source_id=entry.source.source_id, target_branch=entry.source.target_branch,
                task_id=task_id, state=entry.state, record_json=entry.model_dump(mode="json"),
            ))
            record_event(uow, entry, "merge-enqueued-" + command.command_id, "integration.enqueued", entry, command.command_id)
            save_result(uow.connection, command, entry, status_code=202, authorization=context.authorization.envelope)
            self.start_head(uow, entry.project_id, entry.source.source_id, entry.source.target_branch)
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
                if entry.attempt_id != request.attempt_id or entry.state not in {"preparing", "applying"}:
                    raise TaskBoundaryError("merge_entry_not_reconcilable")
                save_result(uow.connection, context.envelope, entry, status_code=202,
                            authorization=context.authorization.envelope)
                operation_id = "merge-reconcile-" + context.envelope.command_id + "-" + entry.attempt_id
                if self.enqueue_operation is not None:
                    self.enqueue_operation(uow, operation_id, context.envelope.command_id, operation_id,
                                           entry.version, context.envelope.request_digest)
                return entry
            self._guard(context, entry, request)
            if (entry.state in {"merged", "withdrawn", "applying"}
                    or entry.state == "preparing" and request.action != "withdraw"):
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
                self._dispatch(uow, entry, "apply", context.envelope.command_id)
            else:
                self.start_head(uow, entry.project_id, entry.source.source_id, entry.source.target_branch)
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
