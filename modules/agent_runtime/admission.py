"""Fresh Task, identity and spending admission for every actual outbound attempt."""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import case, exists, func, insert, select, update

from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import check_ordinary_progress
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.sync.events import append_event
from packages.contracts.p2.runtime import RuntimeStartRequest
from packages.contracts.p2.task_agent import AgentRunEventPayload
from packages.contracts.p2.workspace_tools import WORKSPACE_TOOL_SCHEMAS
from packages.contracts.p2.workspace_edits import WORKSPACE_EDIT_SCHEMAS
from packages.contracts.p2.workspace_environment import WORKSPACE_ENVIRONMENT_SCHEMAS
from packages.contracts.p2.workspace_builds import WORKSPACE_BUILD_SCHEMAS
from packages.contracts.p2.workspace_checks import WORKSPACE_CHECK_SCHEMAS
from packages.contracts.p2.workspace_sandbox import WORKSPACE_INSPECT_SCHEMAS, WORKSPACE_SANDBOX_SCHEMAS
from packages.contracts.p2.verification_agent import VERIFICATION_TOOL_SCHEMAS
from packages.contracts.p2.review_agent import REVIEW_TOOL_SCHEMAS
from .billing import minimum_reservation, model_request_bound_exceeded, model_request_cost
from .context import ContextReadSpec, check_context_binding_in_uow
from .model_config_store import ResolvedModelBinding, effective_request_options, load_binding_for_policy
from .tables import agent_model_requests, agent_runs, agent_sessions


class RunDisqualified(TaskBoundaryError):
    """Current Run is no longer live/authorized/fenced and must stop immediately."""

    _stop_run = True


def current_run(uow, run_id):
    """Identity/policy -> Task -> Session/Run, in the existing lock order."""
    assert_runtime_ready(uow.connection, role="worker")
    source, start = uow.connection.execute(select(agent_runs.c.source_command_id, agent_runs.c.start_json).where(
        agent_runs.c.run_id == run_id)).one()
    request = RuntimeStartRequest.model_validate(start)
    incoming = request.runtime_input
    try:
        actor = actor_for_command(uow, source)
        task, authorization = lock_task_access(uow, actor, incoming.task_id, "task.command")
    except IdentityError as error:
        raise RunDisqualified(error.code, status_code=error.status_code) from None
    if request.context.permission_revision != authorization.envelope.permission_revision:
        raise RunDisqualified("agent_context_permission_changed")
    try:
        check_ordinary_progress(task, expected_version=task["version"],
            expected_control_revision=incoming.expected_task_control_revision,
            expected_input_validity_revision=incoming.expected_input_validity_revision)
    except TaskBoundaryError as error:
        raise RunDisqualified(error.code, status_code=error.status_code) from None
    from modules.workspaces.handoff_gates import require_agent_workspace

    if request.context.verification is None and request.context.review is None:
        try:
            require_agent_workspace(uow.connection, incoming.task_id, request.context.work_item_id)
        except TaskBoundaryError as error:
            raise RunDisqualified(error.code, status_code=error.status_code) from None
    exceeded = uow.connection.scalar(select(exists(select(1).select_from(
        agent_model_requests.join(agent_runs).join(agent_sessions)).where(
        agent_sessions.c.task_id == incoming.task_id, model_request_bound_exceeded()))))
    if exceeded:
        raise RunDisqualified("model_reservation_bound_exceeded")
    session = uow.connection.execute(select(agent_sessions).where(
        agent_sessions.c.session_id == incoming.session_id).with_for_update()).mappings().one()
    run = uow.connection.execute(select(agent_runs).where(
        agent_runs.c.run_id == run_id).with_for_update()).mappings().one()
    if run.get("cancel_requested_at") is not None:
        raise RunDisqualified("agent_run_cancelled")
    if (session["version"] != incoming.expected_session_version
            or session["history_key"] != incoming.committed_history.digest
            or session["task_id"] != incoming.task_id or run["state"] not in {"queued", "running"}):
        raise RunDisqualified("agent_run_not_current")
    now = uow.connection.scalar(select(func.clock_timestamp()))
    if run["deadline_at"] is not None and now >= run["deadline_at"]:
        raise RunDisqualified("agent_run_deadline_exceeded")
    return task, session, run, request, now


def check_new_run_budget(
    connection, task, budget, policy, *, context_limit=None, binding: ResolvedModelBinding | None = None,
):
    """Check room for one attempt before queueing; actual requests reserve on dispatch."""
    if budget.currency not in {"USD", "CNY"}:
        raise TaskBoundaryError("agent_budget_currency_unsupported")
    resolved = binding if binding is not None else load_binding_for_policy(
        connection, policy, project_id=task["project_id"],
    )
    pricing = resolved.model.pricing
    if pricing.basis in {"custom", "official_snapshot"} and pricing.currency != budget.currency:
        raise TaskBoundaryError("agent_budget_currency_unsupported")
    bound = policy.per_request_cost_upper_bound
    min_bound_ok = bound >= 0 if pricing.basis == "free" else bound > 0
    if not min_bound_ok or (context_limit is not None and bound > context_limit):
        raise TaskBoundaryError("model_budget_exhausted")
    spent, exceeded = connection.execute(select(
        func.coalesce(func.sum(model_request_cost(budget.currency)), 0),
        func.coalesce(func.bool_or(model_request_bound_exceeded()), False))
        .select_from(agent_model_requests.join(agent_runs).join(agent_sessions))
        .where(agent_sessions.c.task_id == task["task_id"])).one()
    if exceeded:
        raise TaskBoundaryError("model_reservation_bound_exceeded")
    if spent + bound > Decimal(budget.amount):
        raise TaskBoundaryError("model_budget_exhausted")


class RuntimeAdmission:
    def __init__(self, engine, run_id):
        self.engine, self.run_id = engine, run_id

    async def model_request(self, body_digest: str, body_bytes: int, *, read_spec: ContextReadSpec) -> str:
        with UnitOfWork(self.engine) as uow:
            task, _, run, request, now = current_run(uow, self.run_id)
            check_context_binding_in_uow(uow, task, run, read_spec)
            policy, context = request.policy, request.context
            declaration = read_declaration(uow.connection, task)
            binding = load_binding_for_policy(
                uow.connection, policy, project_id=task["project_id"],
            )
            pricing = binding.model.pricing
            budget_currency = declaration.budget.currency
            if (budget_currency not in {"USD", "CNY"}
                    or context.budget_currency != budget_currency
                    or (pricing.basis in {"custom", "official_snapshot"} and pricing.currency != budget_currency)):
                raise TaskBoundaryError("agent_budget_currency_unsupported")
            eff_opts = effective_request_options(binding, policy)
            required = minimum_reservation(
                binding.model, body_bytes, policy.max_output_tokens,
                service_tier=eff_opts.service_tier,
            )
            bound = policy.per_request_cost_upper_bound
            if required is not None and bound < required:
                raise TaskBoundaryError("model_reservation_bound_insufficient")
            cost = model_request_cost(budget_currency)
            spent, run_spent = uow.connection.execute(select(
                func.coalesce(func.sum(cost), 0),
                func.coalesce(func.sum(case((agent_model_requests.c.run_id == self.run_id, cost), else_=0)), 0))
                .select_from(agent_model_requests.join(agent_runs).join(agent_sessions))
                .where(agent_sessions.c.task_id == task["task_id"])).one()
            if run_spent + bound > context.budget_limit or spent + bound > Decimal(declaration.budget.amount):
                raise TaskBoundaryError("model_budget_exhausted")
            record_id = "request-" + uuid4().hex
            next_count = run["request_count"] + 1
            uow.connection.execute(insert(agent_model_requests).values(
                request_record_id=record_id, run_id=self.run_id,
                request_sequence=next_count, body_digest=body_digest,
                body_bytes=body_bytes, reserved_cost=bound, state="unknown"))
            uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == self.run_id).values(
                request_count=next_count, reserved_cost=run["reserved_cost"] + bound))
            append_event(uow.connection, command_id=run["source_command_id"], project_id=task["project_id"],
                aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1 + next_count,
                event_id="agent-run-req-" + record_id, event_type="agent_run.model_request_admitted",
                schema_version="p2-agent-run-event-r1", payload=AgentRunEventPayload(
                    run_id=self.run_id, session_id=request.runtime_input.session_id,
                    task_id=task["task_id"], state="running"))
        return record_id

    async def tool(self, name: str) -> None:
        with UnitOfWork(self.engine) as uow:
            _, _, _, request, _ = current_run(uow, self.run_id)
            if (name not in request.context.tool_names
                    or name not in {"task.read", "submit_operation", "query_operation", "await_operation"}
                    | WORKSPACE_TOOL_SCHEMAS.keys() | WORKSPACE_EDIT_SCHEMAS.keys()
                    | WORKSPACE_ENVIRONMENT_SCHEMAS.keys() | WORKSPACE_BUILD_SCHEMAS.keys()
                    | WORKSPACE_CHECK_SCHEMAS.keys() | WORKSPACE_SANDBOX_SCHEMAS.keys()
                    | WORKSPACE_INSPECT_SCHEMAS.keys() | VERIFICATION_TOOL_SCHEMAS.keys()
                    | REVIEW_TOOL_SCHEMAS.keys()):
                raise TaskBoundaryError("agent_tool_not_allowed")

    def begin(self):
        with UnitOfWork(self.engine) as uow:
            task, session, run, request, now = current_run(uow, self.run_id)
            # A missing step checkpoint cannot prove that an admitted request was
            # unsent. Preserve the original Run and its reservations for reconciliation.
            if run["request_count"]:
                raise TaskBoundaryError("model_request_reconciliation_required")
            if run["started_at"] is None:
                uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == self.run_id).values(
                    state="running", started_at=now,
                    deadline_at=now + timedelta(seconds=request.policy.max_duration_seconds)))
                uow.connection.execute(update(agent_sessions).where(
                    agent_sessions.c.session_id == session["session_id"]).values(state="running"))
                append_event(uow.connection, command_id=run["source_command_id"], project_id=task["project_id"],
                    aggregate_kind="agent_run", aggregate_id=self.run_id, aggregate_version=1,
                    event_id="agent-run-started-" + self.run_id, event_type="agent_run.started",
                    schema_version="p2-agent-run-event-r1", payload=AgentRunEventPayload(
                        run_id=self.run_id, session_id=session["session_id"],
                        task_id=task["task_id"], state="running"))
            deadline = run["deadline_at"] or now + timedelta(seconds=request.policy.max_duration_seconds)
            spec = request.context.work_item_spec
            return request, spec.goal if spec is not None else read_declaration(uow.connection, task).goal, deadline
