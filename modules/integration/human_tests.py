"""Optional fixed-candidate human test commands and bounded maintenance."""

from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import DateTime, cast, insert, or_, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_task_revisions, require_ordinary_progress, task_resource
from modules.collaboration.records import read_fact_source, read_registered_reference, reference_key
from modules.collaboration.tables import task_wait_conditions
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import _current_role, authorize_current
from modules.identity.errors import IdentityError
from modules.identity.grants import user_display_names
from modules.identity.tables import users
from modules.integration.candidates import _operation_access, _read
from modules.integration.human_test_conclusions import archive_conclusion
from modules.integration.human_test_records import (
    current_verification, insert_session, now_utc, read_session, record_session, require_no_active_run, save_session,
)
from modules.integration.human_test_tables import human_test_sessions
from modules.integration.merge_validity import (
    build_completion_projection, latest_merged_build_entry, require_merged_build,
    require_merged_report, task_acceptance_mode, verified_final_build,
)
from modules.integration.validity import selected_verification
from modules.projects.tables import projects
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, Principal, request_digest
from packages.contracts.p1.task_facts import BUILD_VERIFIED_CHECK_ID, HumanPolicyMetadata
from packages.contracts.p2.human_tests import (
    HUMAN_TEST_IDLE_DURATION, HUMAN_TEST_IDLE_GRACE, HUMAN_TEST_INITIAL_DURATION, HUMAN_TEST_MAX_DURATION,
    HUMAN_TEST_SCHEMA, HumanTestCommandResult, HumanTestSession,
)


def _command(uow, actor, resource, action, request, key, suffix):
    authorization = authorize_current(uow, actor, resource, action)
    intent = CommandIntent(request_schema_revision=HUMAN_TEST_SCHEMA + "-" + suffix,
        caller=actor.principal, scope=resource.scope, target=resource.target_scope, action=action,
        expected_resource_revision=request.expected_version)
    command = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
                              request_digest=request_digest(intent, request))
    return authorization, command, lock_and_get(uow.connection, command)


def _enrich_sessions(connection, sessions):
    items = tuple(sessions)
    if not items:
        return ()
    user_ids = []
    for item in items:
        user_ids.append(item.tester.subject_id)
        if item.conclusion is not None:
            user_ids.append(item.conclusion.concluded_by.subject_id)
    names = user_display_names(connection, user_ids)
    return tuple(
        item.model_copy(update={
            "tester_display_name": names.get(item.tester.subject_id),
            "concluded_by_display_name": (
                names.get(item.conclusion.concluded_by.subject_id)
                if item.conclusion is not None else None
            ),
        })
        for item in items
    )


def _enrich_session(connection, session):
    return _enrich_sessions(connection, (session,))[0]


def _enrich_command_result(connection, result):
    return result.model_copy(update={"session": _enrich_session(connection, result.session)})


def _save_command(uow, command, authorization, session, status=200):
    result = HumanTestCommandResult(command_id=command.command_id, session=session)
    save_result(uow.connection, command, result, status_code=status, authorization=authorization.envelope)
    return _enrich_command_result(uow.connection, result)


def _session_context(uow, actor, session_id, request, key, action, suffix):
    identity = read_session(uow.connection, session_id)
    task, _ = lock_task_access(uow, actor, identity.task_id, "resource.read")
    session = read_session(uow.connection, session_id, for_update=True)
    if session.project_id != task["project_id"] or session.task_id != task["task_id"]:
        raise TaskBoundaryError("human_test_not_found", status_code=404)
    if action != "task.command" and (actor.principal.kind != "human" or actor.principal != session.tester):
        raise TaskBoundaryError("human_test_assigned_tester_required", status_code=403)
    resource = AuthoritativeResource(task["project_id"], "human_test_session", session_id,
                                     revision=session.revision, task_id=task["task_id"])
    authorization, command, existing = _command(uow, actor, resource, action, request, key, suffix)
    if existing is not None:
        return task, session, authorization, command, _enrich_command_result(
            uow.connection, HumanTestCommandResult.model_validate(existing.result),
        )
    check_task_revisions(task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    if session.revision != request.expected_session_revision:
        raise TaskBoundaryError("human_test_revision_conflict")
    return task, session, authorization, command, None


def _latest(connection, session):
    latest = connection.scalar(select(human_test_sessions.c.session_id).where(
        human_test_sessions.c.task_id == session.task_id).order_by(
        human_test_sessions.c.created_at.desc(), human_test_sessions.c.session_id.desc()).limit(1))
    if latest != session.session_id:
        raise TaskBoundaryError("human_test_old_round")


def _close_wait(connection, session):
    if session.wait_condition_id is not None:
        connection.execute(update(task_wait_conditions).where(
            task_wait_conditions.c.wait_condition_id == session.wait_condition_id,
            task_wait_conditions.c.state == "waiting").values(state="closed"))


def _live_access(readiness, uow, actor, session):
    if readiness is None or readiness(uow, actor, session)[:2] != (session.environment_id, session.environment_ref):
        raise TaskBoundaryError("human_test_access_not_current")


def _within_idle_grace(session, at):
    return session.idle_warning_at is None or at < session.idle_warning_at + HUMAN_TEST_IDLE_GRACE


class HumanTestApplication:
    def __init__(self, engine, control_engine, *, prepare, readiness, stop, can_renew, create_repair, preview_blocker,
                 client=None):
        self.engine, self.control_engine = engine, control_engine
        self.prepare, self.readiness, self.stop = prepare, readiness, stop
        self.can_renew, self.create_repair = can_renew, create_repair
        self.preview_blocker = preview_blocker
        self.client = client

    def start(self, actor, task_id, request, *, idempotency_key):
        if actor.principal.kind != "human":
            raise TaskBoundaryError("human_test_human_required", status_code=403)
        with UnitOfWork(self.engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "task.command")
            authorization, command, existing = _command(uow, actor, task_resource(task), "task.command",
                                                         request, idempotency_key, "start")
            if existing is not None:
                return _enrich_command_result(uow.connection, HumanTestCommandResult.model_validate(existing.result))
            if task["state"] == "completed":
                check_task_revisions(task, expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision)
            else:
                require_ordinary_progress(uow.connection, task_id, expected_version=request.expected_version,
                    expected_control_revision=request.expected_control_revision,
                    expected_input_validity_revision=request.expected_input_validity_revision)
            require_no_active_run(uow.connection, task_id)
            if uow.connection.scalar(select(human_test_sessions.c.session_id).where(
                human_test_sessions.c.task_id == task_id,
                human_test_sessions.c.state.in_(("preparing", "awaiting_human", "testing"))).limit(1)):
                raise TaskBoundaryError("human_test_already_active")
            declaration = read_declaration(uow.connection, task)
            view = selected_verification(uow.connection, task)
            build_proj = None
            if view is not None:
                if not view.usable or view.report.candidate_id != request.candidate_id:
                    raise TaskBoundaryError("human_test_verification_required")
                require_merged_report(uow.connection, task, view)
                candidate = _read(uow.connection, task, request.candidate_id)
                _operation_access(uow, actor, task, candidate.build_operation_id)
                profile_subject = candidate
                candidate_id = candidate.candidate_id
                candidate_ref = view.report.evidence.subject_ref
                source_input_set_ref = candidate.source_input_set_ref
                final_input_set_ref = view.report.evidence.input_set_ref
                input_set = view.report.input_set
                artifacts = tuple(ref for ref in candidate.input_set.references
                                  if ref.kind == "artifact" and ref.authority == "artifacts")
                report_id = view.report.report_id
                report_ref = view.evidence_ref
                build_op_id = None
                build_ev_ref = None
                review_check_ids = view.report.passed_check_ids
            elif task_acceptance_mode(uow.connection, task) == "none":
                merged_entry = latest_merged_build_entry(uow.connection, task_id)
                if merged_entry is None or merged_entry.build_operation_id is None:
                    raise TaskBoundaryError("human_test_verification_required")
                require_merged_build(uow.connection, task, merged_entry.build_operation_id)
                bview = verified_final_build(uow.connection, task, merged_entry, merged_entry.build_operation_id)
                if bview.record.fixed_inputs.candidate.candidate_id != request.candidate_id:
                    raise TaskBoundaryError("human_test_verification_required")
                _operation_access(uow, actor, task, bview.record.operation_id)
                acceptance = read_registered_reference(
                    uow.connection, task["project_id"], declaration.acceptance_assets_ref,
                )
                build_proj = build_completion_projection(bview, merged_entry, acceptance)
                profile_subject = SimpleNamespace(build_operation_id=bview.record.operation_id)
                candidate_id = request.candidate_id
                candidate_ref = build_proj.candidate_ref
                source_input_set_ref = build_proj.source_input_set_ref
                final_input_set_ref = build_proj.input_set_ref
                input_set = build_proj.input_set
                artifacts = build_proj.artifact_refs
                report_id = None
                report_ref = None
                build_op_id = bview.record.operation_id
                build_ev_ref = build_proj.evidence_ref
                review_check_ids = (BUILD_VERIFIED_CHECK_ID,)
            else:
                raise TaskBoundaryError("human_test_verification_required")
            policy = read_registered_reference(uow.connection, task["project_id"], declaration.human_test_policy_ref)
            if (not isinstance(policy.metadata, HumanPolicyMetadata)
                    or read_fact_source(uow.connection, task["project_id"], policy.source_id).purpose != "product"):
                raise TaskBoundaryError("human_test_policy_invalid")
            if uow.connection.scalar(select(users.c.user_id).where(
                users.c.user_id == request.tester_id, users.c.status == "active")) is None:
                raise TaskBoundaryError("human_test_tester_unavailable")
            project = uow.connection.execute(select(projects).where(
                projects.c.project_id == task["project_id"])).mappings().one()
            try:
                for action in ("resource.read", "human_test.enter"):
                    _current_role(uow, request.tester_id, project, action)
            except IdentityError as error:
                if error.code != "permission_denied":
                    raise
                raise TaskBoundaryError("human_test_tester_not_authorized") from None
            from modules.workspaces.preview_profiles import describe_preview_profile

            profile = describe_preview_profile(uow.connection, profile_subject)
            if (request.test_config_ref, request.dataset_ref) != (profile.test_config_ref, profile.dataset_ref):
                raise TaskBoundaryError("human_test_fixed_inputs_required")
            review = profile.mode == "none"
            blocker = None
            if not review:
                blocker = self.preview_blocker(uow)
                if blocker and not policy.metadata.skip_allowed:
                    raise TaskBoundaryError(blocker)
                if not blocker:
                    authorize_current(uow, actor, task_resource(task), "operation.request")
            context = TaskCommandContext(uow, actor, task, authorization, command)
            if task["state"] != "completed":
                update_task(context)
            session_id = "human-test-" + command.command_id
            at = now_utc(uow.connection)
            wait_id = None
            if review:
                wait_id = "human-wait-" + command.command_id
                uow.connection.execute(insert(task_wait_conditions).values(
                    wait_condition_id=wait_id, task_id=task_id, required_for_completion=False,
                    state="waiting", input_set_key=reference_key(task["project_id"], source_input_set_ref),
                ))
            session = HumanTestSession(session_id=session_id, command_id=command.command_id,
                project_id=task["project_id"], task_id=task_id, round_id=session_id, revision=1,
                task_version=context.task["version"], control_revision=task["control_revision"],
                input_validity_revision=task["input_validity_revision"], candidate_id=candidate_id,
                candidate_ref=candidate_ref, source_input_set_ref=source_input_set_ref,
                verification_report_id=report_id, verification_report_ref=report_ref,
                build_operation_id=build_op_id, build_evidence_ref=build_ev_ref,
                verification_mode="artifact_review" if review else "live_preview",
                passed_check_ids=review_check_ids if review else (),
                final_input_set_ref=final_input_set_ref,
                input_set=input_set, artifact_refs=artifacts,
                requirement_ref=declaration.requirement_ref, acceptance_assets_ref=declaration.acceptance_assets_ref,
                policy_ref=declaration.human_test_policy_ref, policy=policy.metadata,
                test_config_ref=request.test_config_ref, dataset_ref=request.dataset_ref,
                tester=Principal(kind="human", subject_id=request.tester_id),
                state="awaiting_human" if review else "preparing", preparation_reason=blocker,
                wait_condition_id=wait_id, ready_at=at if review else None, last_human_activity_at=at if review else None,
                expires_at=at + HUMAN_TEST_INITIAL_DURATION if review else None,
                entry_authorization_decision_id=authorization.envelope.decision_id, created_at=at)
            insert_session(uow.connection, session)
            if not review and not blocker:
                prepared = self.prepare(uow, context, session)
                session = save_session(uow.connection, session, environment_id=prepared.environment_id)
            record_session(uow.connection, session, "human_test.ready" if review else "human_test.preparing")
            return _save_command(uow, command, authorization, session, 202)

    def list(self, actor, task_id):
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            rows = uow.connection.scalars(select(human_test_sessions.c.record_json).where(
                human_test_sessions.c.task_id == task_id, human_test_sessions.c.project_id == task["project_id"]
            ).order_by(human_test_sessions.c.created_at.desc(), human_test_sessions.c.session_id.desc()).limit(128))
            return _enrich_sessions(uow.connection, (HumanTestSession.model_validate(row) for row in rows))

    def query(self, actor, session_id):
        with UnitOfWork(self.control_engine) as uow:
            session = read_session(uow.connection, session_id)
            task, _ = lock_task_access(uow, actor, session.task_id, "resource.read")
            if task["project_id"] != session.project_id:
                raise TaskBoundaryError("human_test_not_found", status_code=404)
            return _enrich_session(uow.connection, session)

    def mark_ready(self, actor, session_id, request, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            task, session, auth, command, existing = _session_context(
                uow, actor, session_id, request, idempotency_key, "human_test.enter", "ready")
            if existing is not None:
                return existing
            _latest(uow.connection, session)
            current_verification(uow.connection, task, session)
            require_no_active_run(uow.connection, task["task_id"])
            if session.state != "preparing" or session.environment_id is None or self.readiness is None:
                raise TaskBoundaryError("human_test_not_ready")
            environment_id, environment_ref, at = self.readiness(uow, actor, session)
            environment = read_registered_reference(uow.connection, task["project_id"], environment_ref)
            if environment.metadata.record_kind != "environment" or "human_test" not in environment.metadata.support_scope:
                raise TaskBoundaryError("human_test_environment_evidence_required")
            wait_id = "human-wait-" + session.command_id
            uow.connection.execute(insert(task_wait_conditions).values(wait_condition_id=wait_id,
                task_id=task["task_id"], required_for_completion=False, state="waiting",
                input_set_key=reference_key(task["project_id"], session.source_input_set_ref)))
            session = save_session(uow.connection, session, state="awaiting_human", environment_id=environment_id,
                environment_ref=environment_ref, wait_condition_id=wait_id,
                access_authorization_decision_id=auth.envelope.decision_id, ready_at=at,
                expires_at=at + HUMAN_TEST_INITIAL_DURATION, last_human_activity_at=at, preparation_reason=None)
            record_session(uow.connection, session, "human_test.ready", command.command_id)
            return _save_command(uow, command, auth, session)

    def conclude(self, actor, session_id, request, *, idempotency_key):
        action = {"passed": "human_test.pass", "changes_requested": "human_test.request_changes",
                  "skipped": "human_test.skip"}[request.conclusion]
        with UnitOfWork(self.engine) as uow:
            task, session, auth, command, existing = _session_context(
                uow, actor, session_id, request, idempotency_key, action, "conclude")
            if existing is not None:
                return existing
            _latest(uow.connection, session)
            view = current_verification(uow.connection, task, session)
            at = now_utc(uow.connection)
            active = (session.state in {"awaiting_human", "testing"} and at < session.expires_at
                      and _within_idle_grace(session, at))
            skipped_later = (request.conclusion == "skipped" and session.state in {
                "preparing", "awaiting_human", "testing", "expired", "cancelled"})
            if not active and not skipped_later:
                raise TaskBoundaryError("human_test_not_active")
            if active and request.conclusion != "skipped" and session.verification_mode == "live_preview":
                _live_access(self.readiness, uow, actor, session)
            if request.conclusion == "skipped" and not session.policy.skip_allowed:
                raise TaskBoundaryError("human_skip_not_allowed")
            if request.feedback is not None or request.skip_reason is not None:
                from modules.agent_runtime.context import safe_context_value

                data = request.model_dump(mode="json", include={"feedback", "skip_reason"})
                if safe_context_value(data) != data:
                    raise TaskBoundaryError("human_test_feedback_contains_secret", status_code=422)
            if request.feedback is not None:
                for ref in request.feedback.attachment_refs:
                    read_registered_reference(uow.connection, task["project_id"], ref)
            if session.environment_id is not None and self.stop is None:
                raise TaskBoundaryError("human_test_stop_unavailable")
            context = TaskCommandContext(uow, actor, task, auth, command)
            fact_session = session.model_copy(update={"feedback": request.feedback})
            conclusion, conclusion_ref = archive_conclusion(uow, task, fact_session, request, auth, view, at)
            session = save_session(uow.connection, session, state="completed", ended_at=at,
                feedback=request.feedback, conclusion=conclusion, conclusion_ref=conclusion_ref)
            if request.conclusion == "changes_requested":
                if task["state"] == "completed":
                    if self.create_repair is None:
                        raise TaskBoundaryError("human_test_repair_unavailable")
                    self.create_repair(uow, context, session, request.feedback)
                else:
                    from modules.collaboration.rework import receive_feedback_in_uow

                    receive_feedback_in_uow(context, human_session=session)
            elif task["state"] != "completed":
                update_task(context)
            if session.environment_id is not None:
                self.stop(uow, session)
            record_session(uow.connection, session, "human_test.concluded", command.command_id)
            saved = _save_command(uow, command, auth, session)
            if self.client is not None and context.task["state"] != "completed":
                from modules.integration.autopilot_completion import enqueue_after_human_test_in_uow

                prefix = ("auto-human-test-rework" if request.conclusion == "changes_requested"
                          else "auto-after-human-test")
                enqueue_after_human_test_in_uow(
                    uow, self.client, context.task,
                    session_command_id=session.command_id,
                    dedupe_key=f"{prefix}-{session.session_id}-{command.command_id}",
                )
            return saved

    def control(self, actor, session_id, request, action, *, idempotency_key):
        if action not in {"activity", "renew", "give_up", "cancel"}:
            raise TaskBoundaryError("human_test_control_invalid", status_code=422)
        with UnitOfWork(self.engine) as uow:
            identity = read_session(uow.connection, session_id)
            identity_action = ("task.command" if action == "cancel" and actor.principal != identity.tester
                               else "human_test.enter")
            task, session, auth, command, existing = _session_context(
                uow, actor, session_id, request, idempotency_key, identity_action, action)
            if existing is not None:
                return existing
            _latest(uow.connection, session)
            at = now_utc(uow.connection)
            if action in {"activity", "renew"}:
                current_verification(uow.connection, task, session)
                if (session.state not in {"awaiting_human", "testing"} or at >= session.expires_at
                        or not _within_idle_grace(session, at)):
                    raise TaskBoundaryError("human_test_not_active")
                if session.verification_mode == "live_preview":
                    _live_access(self.readiness, uow, actor, session)
                changes = {"state": "testing", "last_human_activity_at": at, "idle_warning_at": None}
                if action == "renew":
                    if session.renewed_at is not None or (session.verification_mode == "live_preview"
                            and (self.can_renew is None or not self.can_renew(uow, session))):
                        raise TaskBoundaryError("human_test_renewal_unavailable")
                    changes.update(renewed_at=at, expires_at=session.ready_at + HUMAN_TEST_MAX_DURATION)
            else:
                if (session.state not in {"preparing", "awaiting_human", "testing"}
                        or (session.environment_id is not None and self.stop is None)):
                    raise TaskBoundaryError("human_test_stop_unavailable")
                changes = {"state": "cancelled", "ended_at": at}
                _close_wait(uow.connection, session)
            session = save_session(uow.connection, session, **changes)
            if action in {"give_up", "cancel"} and session.environment_id is not None:
                self.stop(uow, session)
            record_session(uow.connection, session, "human_test." + action, command.command_id)
            return _save_command(uow, command, auth, session)

    def maintenance(self):
        with UnitOfWork(self.engine) as uow:
            at = now_utc(uow.connection)
            record = human_test_sessions.c.record_json
            ids = uow.connection.scalars(select(human_test_sessions.c.session_id).where(
                human_test_sessions.c.state.in_(("awaiting_human", "testing")), or_(
                    cast(record["expires_at"].astext, DateTime(timezone=True)) <= at,
                    cast(record["idle_warning_at"].astext, DateTime(timezone=True)) <= at - HUMAN_TEST_IDLE_GRACE,
                    record["idle_warning_at"].astext.is_(None) &
                    (cast(record["last_human_activity_at"].astext, DateTime(timezone=True)) <= at - HUMAN_TEST_IDLE_DURATION),
                )).order_by(human_test_sessions.c.created_at, human_test_sessions.c.session_id).limit(16)).all()
            changed = []
            for session_id in ids:
                identity = read_session(uow.connection, session_id)
                from modules.collaboration.guards import read_task

                read_task(uow.connection, identity.task_id, for_update=True)
                session = read_session(uow.connection, session_id, for_update=True)
                if session.state not in {"awaiting_human", "testing"}:
                    continue
                at = now_utc(uow.connection)
                if at >= session.expires_at or (session.idle_warning_at is not None
                                                and at >= session.idle_warning_at + HUMAN_TEST_IDLE_GRACE):
                    if session.environment_id is not None and self.stop is None:
                        raise TaskBoundaryError("human_test_stop_unavailable")
                    _close_wait(uow.connection, session)
                    session = save_session(uow.connection, session, state="expired", ended_at=at)
                    if session.environment_id is not None:
                        self.stop(uow, session)
                    record_session(uow.connection, session, "human_test.expired")
                elif session.idle_warning_at is None and at >= session.last_human_activity_at + HUMAN_TEST_IDLE_DURATION:
                    session = save_session(uow.connection, session, idle_warning_at=at)
                    record_session(uow.connection, session, "human_test.idle_warning")
                else:
                    continue
                changed.append(session)
            return tuple(changed)
