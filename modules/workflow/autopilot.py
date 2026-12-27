"""在调用方事务中绑定 DBOS 工作流，由 Worker 注册的处理器确认并执行操作。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import re
from typing import TYPE_CHECKING, Any, Literal

from dbos import DBOS, DBOSClient, EnqueueOptions, WorkflowSerializationFormat
from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from database.tables import runtime_baseline
from database.uow import UnitOfWork, require_transaction
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workflow.version import (
    APPLICATION_NAME, APPLICATION_VERSION, AUTOPILOT_QUEUE, AUTOPILOT_WORKFLOW,
)
from packages.contracts.execution.protocol import canonical_digest

if TYPE_CHECKING:
    from modules.identity.actors import RecordedCommandActor

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_ATTEMPTS = 3

AutopilotOutcomeState = Literal["waiting_user", "waiting_external", "ready", "failed", "completed"]


class AutopilotFailure(RuntimeError):
    """DBOS 只接收可公开的原因码。"""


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
    suspended: AutopilotOutcome | None = None


@dataclass(frozen=True, slots=True)
class AutopilotContext:
    workflow_id: str
    action: str
    subject_kind: str
    subject_id: str
    project_id: str
    source_command_id: str
    dedupe_key: str
    expected_permission_revision: int
    expected_control_revision: int | None
    expected_input_validity_revision: int | None
    actor: RecordedCommandActor
    runtime: AutopilotRuntime
    recovering: bool
    trigger_kind: str | None = None
    related_object_kind: str | None = None
    related_object_id: str | None = None


AutopilotHandler = Callable[[AutopilotContext], AutopilotOutcome]
type AutopilotAdmission = Callable[[UnitOfWork, Mapping[str, Any]], RecordedCommandActor | AutopilotOutcome]

_runtime: AutopilotRuntime | None = None
_handlers: dict[str, tuple[AutopilotHandler, AutopilotAdmission]] = {}


def register_autopilot_handler(action: str, handler: AutopilotHandler, admit: AutopilotAdmission) -> None:
    _handlers[action] = handler, admit


def clear_autopilot_handlers() -> None:
    _handlers.clear()


def _validate_token(value: str, code: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise ValueError(code)
    return value


def _workflow_id(dedupe_key: str) -> str:
    return "autopilot-" + hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()


def _dedupe_lock_key(dedupe_key: str) -> int:
    digest = hashlib.sha256(("cloudhelm.autopilot.v1\0" + dedupe_key).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _request_digest(
    action: str,
    subject_id: str,
    source_command_id: str,
    dedupe_key: str,
    *,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "action": action,
        "subject_id": subject_id,
        "source_command_id": source_command_id,
        "dedupe_key": dedupe_key,
    }
    if trigger_kind is not None:
        payload["trigger_kind"] = trigger_kind
    if related_object_kind is not None or related_object_id is not None:
        payload["related_object_kind"] = related_object_kind
        payload["related_object_id"] = related_object_id
    return canonical_digest(payload)


def bind_autopilot_job(
    uow: UnitOfWork,
    client: DBOSClient,
    action: str,
    subject_id: str,
    source_command_id: str,
    dedupe_key: str,
    *,
    subject_kind: str,
    project_id: str,
    permission_revision: int,
    control_revision: int | None = None,
    input_revision: int | None = None,
    trigger_kind: str | None = None,
    related_object_kind: str | None = None,
    related_object_id: str | None = None,
) -> str:
    """只接收业务模块确认过的操作引用，在当前事务里去重和入队。"""
    require_transaction(uow.connection)
    _validate_token(subject_id, "autopilot_subject_invalid")
    _validate_token(source_command_id, "autopilot_source_command_invalid")
    _validate_token(dedupe_key, "autopilot_dedupe_key_invalid")
    if trigger_kind is not None and (not isinstance(trigger_kind, str) or not _SAFE_CODE.fullmatch(trigger_kind)):
        raise ValueError("autopilot_trigger_kind_invalid")
    if (related_object_kind is None) != (related_object_id is None):
        raise ValueError("autopilot_related_object_invalid")
    if related_object_kind is not None:
        if not isinstance(related_object_kind, str) or not _SAFE_CODE.fullmatch(related_object_kind) or len(related_object_kind) > 32:
            raise ValueError("autopilot_related_object_invalid")
        _validate_token(related_object_id, "autopilot_related_object_invalid")

    workflow_id = _workflow_id(dedupe_key)
    digest = _request_digest(
        action, subject_id, source_command_id, dedupe_key,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
    )
    uow.connection.execute(select(func.pg_advisory_xact_lock(_dedupe_lock_key(dedupe_key))))
    existing = uow.connection.execute(select(autopilot_jobs).where(
        autopilot_jobs.c.dedupe_key == dedupe_key,
    )).mappings().one_or_none()
    if existing is not None:
        if (existing["workflow_id"] != workflow_id or existing["request_digest"] != digest
                or existing["action"] != action or existing["subject_id"] != subject_id
                or existing["source_command_id"] != source_command_id
                or existing["trigger_kind"] != trigger_kind
                or existing["related_object_kind"] != related_object_kind
                or existing["related_object_id"] != related_object_id):
            raise ValueError("autopilot_dedupe_conflict")
        return existing["workflow_id"]

    uow.connection.execute(insert(autopilot_jobs).values(
        workflow_id=workflow_id,
        dedupe_key=dedupe_key,
        action=action,
        trigger_kind=trigger_kind,
        related_object_kind=related_object_kind,
        related_object_id=related_object_id,
        subject_kind=subject_kind,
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
            and binding["process_type"] == f"{AUTOPILOT_WORKFLOW}:{job['action']}"
            and binding["workflow_name"] == AUTOPILOT_WORKFLOW
            and binding["queue_name"] == AUTOPILOT_QUEUE
            and binding["application_name"] == APPLICATION_NAME
            and binding["application_version"] == APPLICATION_VERSION
            and binding["request_digest"] == job["request_digest"])


def _dispatch(
    uow: UnitOfWork, job: Mapping[str, Any], runtime: AutopilotRuntime,
) -> AutopilotOutcome | tuple[AutopilotHandler, AutopilotContext]:
    if job["attempts"] >= _MAX_ATTEMPTS:
        return AutopilotOutcome("failed", "autopilot_attempts_exhausted")
    uow.connection.execute(update(autopilot_jobs).where(
        autopilot_jobs.c.workflow_id == job["workflow_id"],
    ).values(state="running", attempts=job["attempts"] + 1))
    if uow.connection.scalar(select(runtime_baseline.c.mode)) != "ready":
        return AutopilotOutcome("failed", "database_not_ready")
    if not _binding_matches(uow, job):
        return AutopilotOutcome("failed", "autopilot_binding_mismatch")
    if runtime.suspended is not None:
        return runtime.suspended
    registration = _handlers.get(job["action"])
    if registration is None:
        return AutopilotOutcome("failed", "autopilot_handler_not_registered")
    handler, admit = registration
    actor = admit(uow, job)
    if isinstance(actor, AutopilotOutcome):
        return actor
    return handler, AutopilotContext(
        workflow_id=job["workflow_id"], action=job["action"],
        subject_kind=job["subject_kind"], subject_id=job["subject_id"],
        project_id=job["project_id"], source_command_id=job["source_command_id"],
        dedupe_key=job["dedupe_key"],
        expected_permission_revision=job["expected_permission_revision"],
        expected_control_revision=job["expected_control_revision"],
        expected_input_validity_revision=job["expected_input_validity_revision"],
        actor=actor, runtime=runtime, recovering=job["state"] == "running",
        trigger_kind=job.get("trigger_kind"),
        related_object_kind=job.get("related_object_kind"),
        related_object_id=job.get("related_object_id"),
    )


def run_autopilot_job(
    engine: Engine,
    control_engine: Engine,
    client: DBOSClient,
    workflow_id: str,
    *,
    runtime: AutopilotRuntime | None = None,
) -> dict[str, str]:
    """重放时直接返回已记录的结果。业务执行在领取事务之外进行。"""
    runtime = runtime or AutopilotRuntime(engine, control_engine, client)
    job = None
    try:
        with UnitOfWork(control_engine) as uow:
            job = uow.connection.execute(select(autopilot_jobs).where(
                autopilot_jobs.c.workflow_id == workflow_id,
            ).with_for_update()).mappings().one_or_none()
            if job is None:
                raise AutopilotFailure("autopilot_job_not_found")
            if job["state"] in {"queued", "running"}:
                step = _dispatch(uow, job, runtime)
            else:
                step = AutopilotOutcome(job["state"], job["reason_code"])
        if isinstance(step, AutopilotOutcome):
            outcome = step
        else:
            handler, context = step
            outcome = handler(context)
    except Exception as error:
        if job is None:
            raise
        code = getattr(error, "code", None)
        if not isinstance(code, str) or not _SAFE_CODE.fullmatch(code):
            code = "autopilot_execution_failed"
        outcome = AutopilotOutcome("failed", code)

    if job["state"] in {"queued", "running"}:
        with UnitOfWork(control_engine) as uow:
            uow.connection.execute(update(autopilot_jobs).where(
                autopilot_jobs.c.workflow_id == workflow_id,
            ).values(
                state=outcome.state, reason_code=outcome.reason_code, finished_at=func.clock_timestamp(),
                attempts=min(job["attempts"] + 1, _MAX_ATTEMPTS),
            ))
    if outcome.state == "failed":
        raise AutopilotFailure(outcome.reason_code)
    return {"workflow_id": workflow_id, "state": outcome.state, "reason_code": outcome.reason_code}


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
