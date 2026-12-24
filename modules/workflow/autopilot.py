"""Transactional autopilot enqueueing, unified entry checks, and DBOS workflow registration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import re
from typing import Any, Literal

from dbos import DBOS, DBOSClient, EnqueueOptions, WorkflowSerializationFormat
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from database.commands import get_by_id
from database.tables import runtime_baseline
from database.uow import UnitOfWork, require_transaction
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import task_resource
from modules.collaboration.tables import tasks
from modules.delivery.deployment_tables import releases
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.errors import IdentityError
from modules.identity.locking import lock_current_subject, lock_project_policy
from modules.identity.tables import project_policies
from modules.operations.tables import incidents
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workflow.version import (
    APPLICATION_NAME, APPLICATION_VERSION, AUTOPILOT_QUEUE, AUTOPILOT_WORKFLOW,
)
from modules.workspaces.handoff_tables import workspace_handoffs
from packages.contracts.p0.identity_contracts import Action
from packages.contracts.p1.resource_protocol import canonical_digest

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_ATTEMPTS = 3

SubjectKind = Literal["task", "release", "incident"]
AutopilotOutcomeState = Literal["succeeded", "skipped", "failed"]


@dataclass(frozen=True, slots=True)
class AutopilotActionRule:
    subject_kind: SubjectKind
    required_actions: tuple[Action, ...]
    allow_completed_task: bool = False
    check_input_valid: bool = True
    check_handoff: bool = True


AUTOPILOT_ACTIONS: dict[str, AutopilotActionRule] = {
    "task.start_initial": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.resume_progress": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_agent_run": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_composition": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_merge_prepared": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_dev_env_disposed": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_final_check": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_merge_applied": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_human_test": AutopilotActionRule("task", ("task.command", "resource.read")),
    "task.after_completed": AutopilotActionRule(
        "task", ("project.manage", "resource.read"),
        allow_completed_task=True, check_input_valid=False, check_handoff=False,
    ),
    "task.after_release_check": AutopilotActionRule(
        "task", ("project.manage", "resource.read"),
        allow_completed_task=True, check_input_valid=False, check_handoff=False,
    ),
    "release.prepare_deployments": AutopilotActionRule(
        "release", ("project.manage", "resource.read"),
        check_input_valid=False, check_handoff=False,
    ),
    "release.deployment_rework": AutopilotActionRule(
        "release", ("project.manage", "resource.read"),
        check_input_valid=False, check_handoff=False,
    ),
    "incident.auto_investigate": AutopilotActionRule(
        "incident", ("incident.respond", "resource.read"),
        check_input_valid=False, check_handoff=False,
    ),
}


@dataclass(frozen=True, slots=True)
class AutopilotOutcome:
    state: AutopilotOutcomeState
    reason_code: str


@dataclass(frozen=True, slots=True)
class AutopilotRuntime:
    engine: Engine
    control_engine: Engine
    client: DBOSClient
    tasks: Any = None
    engineering: Any = None
    agent_runtime: Any = None


@dataclass(frozen=True, slots=True)
class AutopilotContext:
    workflow_id: str
    action: str
    subject_kind: SubjectKind
    subject_id: str
    project_id: str
    source_command_id: str
    dedupe_key: str
    expected_permission_revision: int
    expected_control_revision: int | None
    expected_input_validity_revision: int | None
    actor: RecordedCommandActor
    runtime: AutopilotRuntime | None


AutopilotHandler = Callable[[AutopilotContext], AutopilotOutcome | None]

_runtime: AutopilotRuntime | None = None
_handlers: dict[str, AutopilotHandler] = {}


def register_autopilot_handler(action: str, handler: AutopilotHandler) -> None:
    if action not in AUTOPILOT_ACTIONS:
        raise ValueError("autopilot_action_invalid")
    _handlers[action] = handler


def clear_autopilot_handlers() -> None:
    _handlers.clear()
    try:
        from modules.agent_runtime.autopilot_handlers import register_candidate_ready_hook

        register_candidate_ready_hook(None)
    except ImportError:
        pass


def _validate_token(value: str, code: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise ValueError(code)
    return value


def _workflow_id(dedupe_key: str) -> str:
    return "autopilot-" + hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()


def _dedupe_lock_key(dedupe_key: str) -> int:
    digest = hashlib.sha256(("cloudhelm.autopilot.v1\0" + dedupe_key).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _request_digest(action: str, subject_id: str, source_command_id: str, dedupe_key: str) -> str:
    return canonical_digest({
        "action": action,
        "subject_id": subject_id,
        "source_command_id": source_command_id,
        "dedupe_key": dedupe_key,
    })


def _resolve_subject_for_enqueue(uow: UnitOfWork, rule: AutopilotActionRule, subject_id: str):
    if rule.subject_kind == "task":
        row = uow.connection.execute(select(
            tasks.c.project_id, tasks.c.control_revision, tasks.c.input_validity_revision, tasks.c.deleted_at,
        ).where(tasks.c.task_id == subject_id)).mappings().one_or_none()
        if row is None or row["deleted_at"] is not None:
            raise ValueError("autopilot_subject_not_found")
        return row["project_id"], row["control_revision"], row["input_validity_revision"]
    if rule.subject_kind == "release":
        project_id = uow.connection.scalar(select(releases.c.project_id).where(
            releases.c.release_id == subject_id,
        ))
        if project_id is None:
            raise ValueError("autopilot_subject_not_found")
        return project_id, None, None
    project_id = uow.connection.scalar(select(incidents.c.project_id).where(
        incidents.c.incident_id == subject_id,
    ))
    if project_id is None:
        raise ValueError("autopilot_subject_not_found")
    return project_id, None, None


def enqueue_autopilot(
    uow: UnitOfWork,
    client: DBOSClient,
    action: str,
    subject_id: str,
    source_command_id: str,
    dedupe_key: str,
) -> str:
    """Enqueue one idempotent autopilot step in the caller's SQLAlchemy transaction."""
    require_transaction(uow.connection)
    rule = AUTOPILOT_ACTIONS.get(action)
    if rule is None:
        raise ValueError("autopilot_action_invalid")
    _validate_token(subject_id, "autopilot_subject_invalid")
    _validate_token(source_command_id, "autopilot_source_command_invalid")
    _validate_token(dedupe_key, "autopilot_dedupe_key_invalid")

    project_id, control_revision, input_revision = _resolve_subject_for_enqueue(uow, rule, subject_id)
    command = get_by_id(uow.connection, source_command_id)
    if command is None or not 200 <= command.status_code < 300:
        raise ValueError("autopilot_source_command_not_found")
    if command.envelope.scope.project_id != project_id:
        raise ValueError("autopilot_source_scope_mismatch")
    if (rule.subject_kind == "task" and command.envelope.scope.resource_kind == "task"
            and command.envelope.scope.resource_id != subject_id):
        raise ValueError("autopilot_source_scope_mismatch")

    permission_revision = uow.connection.scalar(select(project_policies.c.authorization_revision).where(
        project_policies.c.project_id == project_id,
    ))
    if permission_revision is None:
        raise ValueError("autopilot_project_policy_missing")

    workflow_id = _workflow_id(dedupe_key)
    digest = _request_digest(action, subject_id, source_command_id, dedupe_key)
    uow.connection.execute(select(func.pg_advisory_xact_lock(_dedupe_lock_key(dedupe_key))))
    existing = uow.connection.execute(select(autopilot_jobs).where(
        autopilot_jobs.c.dedupe_key == dedupe_key,
    )).mappings().one_or_none()
    if existing is not None:
        if (existing["workflow_id"] != workflow_id or existing["request_digest"] != digest
                or existing["action"] != action or existing["subject_id"] != subject_id
                or existing["source_command_id"] != source_command_id):
            raise ValueError("autopilot_dedupe_conflict")
        return existing["workflow_id"]

    uow.connection.execute(insert(autopilot_jobs).values(
        workflow_id=workflow_id,
        dedupe_key=dedupe_key,
        action=action,
        subject_kind=rule.subject_kind,
        subject_id=subject_id,
        project_id=project_id,
        source_command_id=source_command_id,
        expected_permission_revision=permission_revision,
        expected_control_revision=control_revision,
        expected_input_validity_revision=input_revision,
        request_digest=digest,
        state="queued",
    ))
    uow.connection.execute(insert(workflow_bindings).values(
        workflow_id=workflow_id,
        command_id=source_command_id,
        business_kind="autopilot",
        business_id=workflow_id,
        process_type=f"{AUTOPILOT_WORKFLOW}:{action}",
        advance_revision=0,
        workflow_name=AUTOPILOT_WORKFLOW,
        queue_name=AUTOPILOT_QUEUE,
        application_name=APPLICATION_NAME,
        application_version=APPLICATION_VERSION,
        request_digest=digest,
    ))
    options: EnqueueOptions = {
        "workflow_name": AUTOPILOT_WORKFLOW,
        "queue_name": AUTOPILOT_QUEUE,
        "workflow_id": workflow_id,
        "workflow_id_reuse_policy": "return-existing",
        "app_version": APPLICATION_VERSION,
        "application_name": APPLICATION_NAME,
        "serialization_type": WorkflowSerializationFormat.PORTABLE,
    }
    client.enqueue_in_transaction(uow.connection, options, workflow_id)
    return workflow_id


def _binding_matches(uow: UnitOfWork, job: Mapping[str, Any]) -> bool:
    binding = uow.connection.execute(select(workflow_bindings).where(
        workflow_bindings.c.workflow_id == job["workflow_id"],
    )).mappings().one_or_none()
    return (binding is not None
            and binding["command_id"] == job["source_command_id"]
            and binding["business_kind"] == "autopilot"
            and binding["business_id"] == job["workflow_id"]
            and binding["workflow_name"] == AUTOPILOT_WORKFLOW
            and binding["queue_name"] == AUTOPILOT_QUEUE
            and binding["application_name"] == APPLICATION_NAME
            and binding["application_version"] == APPLICATION_VERSION
            and binding["request_digest"] == job["request_digest"])


def _authorize_subject(
    uow: UnitOfWork,
    actor: RecordedCommandActor,
    project_id: str,
    rule: AutopilotActionRule,
    subject_id: str,
    task_row: Mapping[str, Any] | None,
) -> None:
    if rule.subject_kind == "task" and task_row is not None and actor.source_scope.resource_kind == "task":
        resource = task_resource(task_row)
    elif actor.source_scope.resource_kind == "project":
        resource = AuthoritativeResource(project_id, "project", project_id)
    elif actor.source_scope.resource_kind == "task":
        resource = AuthoritativeResource(
            project_id, rule.subject_kind, subject_id, task_id=actor.source_scope.resource_id,
        )
    else:
        raise IdentityError("authorization_binding_mismatch")
    for required in rule.required_actions:
        authorize_current(uow, actor, resource, required)


def _check_task_admission(uow: UnitOfWork, job: Mapping[str, Any], rule: AutopilotActionRule, task: Mapping[str, Any]) -> str | None:
    if task["project_id"] != job["project_id"]:
        return "task_ownership_changed"
    if task["cancel_requested_at"] is not None or task["state"] == "cancelled":
        return "task_cancelled"
    if task["state"] == "failed":
        return "task_failed"
    if rule.allow_completed_task:
        if task["state"] != "completed":
            return "task_not_completed"
    else:
        if task["state"] == "paused":
            return "task_paused"
        if task["state"] == "completed":
            return "task_already_completed"
        if task["ordinary_progress_closed"]:
            return "task_progress_closed"
        if task["state"] != "active":
            return "task_not_active"
    if job["expected_control_revision"] is not None and task["control_revision"] != job["expected_control_revision"]:
        return "control_revision_changed"
    if rule.check_input_valid:
        if task["input_status"] != "valid":
            return "input_not_current"
        if (job["expected_input_validity_revision"] is not None
                and task["input_validity_revision"] != job["expected_input_validity_revision"]):
            return "input_validity_revision_changed"
    if rule.check_handoff:
        active_handoff = uow.connection.scalar(select(workspace_handoffs.c.handoff_id).where(
            workspace_handoffs.c.task_id == task["task_id"],
            workspace_handoffs.c.state != "agent_owned",
        ).limit(1))
        if active_handoff is not None:
            return "workspace_handoff_active"
    return None


def _admit_job(
    uow: UnitOfWork, job: Mapping[str, Any], rule: AutopilotActionRule,
) -> tuple[RecordedCommandActor | None, str | None]:
    if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
        return None, "database_not_ready"
    if not _binding_matches(uow, job):
        return None, "autopilot_binding_mismatch"
    try:
        actor = actor_for_command(uow, job["source_command_id"])
        lock_current_subject(uow, actor)
        policy = lock_project_policy(uow, job["project_id"])
    except IdentityError as error:
        return None, error.code
    if policy["authorization_revision"] != job["expected_permission_revision"]:
        return None, "permission_revision_changed"

    task_row: Mapping[str, Any] | None = None
    if rule.subject_kind == "task":
        task_row = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == job["subject_id"],
            tasks.c.deleted_at.is_(None),
        ).with_for_update()).mappings().one_or_none()
        if task_row is None:
            return None, "task_not_found"
    elif rule.subject_kind == "release":
        release_project = uow.connection.scalar(select(releases.c.project_id).where(
            releases.c.release_id == job["subject_id"],
        ))
        if release_project != job["project_id"]:
            return None, "release_not_found"
    else:
        incident_row = uow.connection.execute(select(incidents.c.project_id, incidents.c.status).where(
            incidents.c.incident_id == job["subject_id"],
        ).with_for_update()).mappings().one_or_none()
        if incident_row is None or incident_row["project_id"] != job["project_id"]:
            return None, "incident_not_found"
        if incident_row["status"] == "closed":
            return None, "incident_closed"

    try:
        _authorize_subject(uow, actor, job["project_id"], rule, job["subject_id"], task_row)
    except IdentityError as error:
        return None, error.code

    if task_row is not None:
        reason = _check_task_admission(uow, job, rule, task_row)
        if reason is not None:
            return None, reason
    return actor, None


def _finish_job(
    uow: UnitOfWork, workflow_id: str, state: AutopilotOutcomeState, reason_code: str, *, increment: bool,
) -> dict[str, str]:
    values: dict[str, Any] = {
        "state": state,
        "reason_code": reason_code,
        "finished_at": func.clock_timestamp(),
    }
    if increment:
        values["attempts"] = autopilot_jobs.c.attempts + 1
    uow.connection.execute(update(autopilot_jobs).where(
        autopilot_jobs.c.workflow_id == workflow_id,
    ).values(**values))
    return {"workflow_id": workflow_id, "state": state, "reason_code": reason_code}


def _safe_error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and _SAFE_CODE.fullmatch(code):
        return code
    return "autopilot_execution_failed"


def run_autopilot_job(
    engine: Engine,
    control_engine: Engine,
    client: DBOSClient,
    workflow_id: str,
    *,
    runtime: AutopilotRuntime | None = None,
) -> dict[str, str]:
    """Claim one autopilot job after fresh admission checks, run its handler once, and record outcome."""
    with UnitOfWork(control_engine) as uow:
        job = uow.connection.execute(select(autopilot_jobs).where(
            autopilot_jobs.c.workflow_id == workflow_id,
        ).with_for_update()).mappings().one_or_none()
        if job is None:
            return {"workflow_id": workflow_id, "state": "skipped", "reason_code": "autopilot_job_not_found"}
        if job["state"] in {"succeeded", "skipped", "failed"}:
            return {
                "workflow_id": workflow_id,
                "state": job["state"],
                "reason_code": job["reason_code"] or "autopilot_already_finished",
            }
        if job["attempts"] >= _MAX_ATTEMPTS:
            return _finish_job(uow, workflow_id, "failed", "autopilot_attempts_exhausted", increment=False)
        rule = AUTOPILOT_ACTIONS.get(job["action"])
        if rule is None:
            return _finish_job(uow, workflow_id, "skipped", "autopilot_action_invalid", increment=True)
        actor, denial = _admit_job(uow, job, rule)
        if denial is not None or actor is None:
            return _finish_job(uow, workflow_id, "skipped", denial or "autopilot_denied", increment=True)
        handler = _handlers.get(job["action"])
        if handler is None:
            return _finish_job(uow, workflow_id, "skipped", "autopilot_handler_not_registered", increment=True)
        uow.connection.execute(update(autopilot_jobs).where(
            autopilot_jobs.c.workflow_id == workflow_id,
        ).values(state="running", attempts=job["attempts"] + 1))
        context = AutopilotContext(
            workflow_id=workflow_id,
            action=job["action"],
            subject_kind=rule.subject_kind,
            subject_id=job["subject_id"],
            project_id=job["project_id"],
            source_command_id=job["source_command_id"],
            dedupe_key=job["dedupe_key"],
            expected_permission_revision=job["expected_permission_revision"],
            expected_control_revision=job["expected_control_revision"],
            expected_input_validity_revision=job["expected_input_validity_revision"],
            actor=actor,
            runtime=runtime or AutopilotRuntime(engine=engine, control_engine=control_engine, client=client),
        )

    final_state: AutopilotOutcomeState = "succeeded"
    reason_code = "autopilot_applied"
    try:
        outcome = handler(context)
        if outcome is not None:
            final_state, reason_code = outcome.state, outcome.reason_code
    except (IdentityError, TaskBoundaryError) as error:
        final_state, reason_code = "skipped", _safe_error_code(error)
    except Exception as error:
        final_state, reason_code = "failed", _safe_error_code(error)

    with UnitOfWork(control_engine) as uow:
        return _finish_job(uow, workflow_id, final_state, reason_code, increment=False)


def _configured() -> AutopilotRuntime:
    if _runtime is None:
        raise RuntimeError("autopilot_workflows_not_configured")
    return _runtime


@DBOS.step(name="workflow.autopilot.apply.v1", retries_allowed=False)
def _autopilot_step(workflow_id: str) -> dict[str, str]:
    runtime = _configured()
    return run_autopilot_job(
        runtime.engine, runtime.control_engine, runtime.client, workflow_id, runtime=runtime,
    )


@DBOS.workflow(
    name=AUTOPILOT_WORKFLOW,
    serialization_type=WorkflowSerializationFormat.PORTABLE,
    max_recovery_attempts=3,
)
def autopilot_workflow(workflow_id: str) -> dict[str, str]:
    return _autopilot_step(workflow_id)


def register_autopilot_workflows(runtime: AutopilotRuntime) -> None:
    """Call once on the worker, after DBOS construction and before launch."""
    global _runtime
    if not isinstance(runtime, AutopilotRuntime):
        raise TypeError("autopilot_runtime_required")
    if _runtime is not None and _runtime is not runtime:
        raise RuntimeError("autopilot_workflows_already_configured")
    _runtime = runtime
