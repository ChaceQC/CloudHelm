"""Task commands assemble current context and join the existing Run transaction."""

from hashlib import sha256
from uuid import uuid4

from sqlalchemy import select, update

from database.commands import lock_and_get, save_result
from database.readiness import assert_runtime_ready
from database.uow import UnitOfWork
from modules.collaboration.command_support import TaskCommandContext, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import MAX_REVISION, check_ordinary_progress, task_resource
from modules.collaboration.tables import task_wait_conditions, work_items
from modules.collaboration.records import contract_digest
from modules.collaboration.work_item_run import build_work_item_run_spec, read_work_item_run_inputs
from modules.identity.actors import validate_actor
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.tool_gateway.web_tools import filter_protocol_tools_in_uow
from modules.workspaces.commands import _create
from modules.workspaces.operations import current_engineering_input
from modules.workspaces.queries import workspace_read_spec_in_uow
from modules.workspaces.tables import workspaces
from packages.contracts.p0.core_contracts import RuntimeInput
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p0.identity_contracts import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.p1.workspace_requests import CreateWorkspaceRequest
from packages.contracts.p2.runtime import ContextPackage, RunPolicy, RuntimeStartRequest
from packages.contracts.p2.task_agent import TaskAgentCommandResult
from packages.contracts.p2.tool_protocol import (
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION, NAMED_TOOL_PROTOCOLS, OPERATOR_TOOL_PROTOCOL_REVISION,
)
from .admission import check_new_run_budget
from .model_config_store import load_binding_for_policy, resolve_effective_run_options, resolve_selection_in_uow
from .operation_tables import agent_operation_waits
from .registration import active_work_item_run, enqueue_prepared_run_in_uow, lock_run_work_item, read_agent_workspace
from .source_context import safe_context_text
from .tables import agent_runs, agent_sessions
from .task_run_detail import query_agent_run_in_uow
from .task_summary import query_agent_summary_in_uow
from .work_item_capabilities import project_work_item_capabilities_in_uow, require_formal_preview_in_uow


class TaskAgentApplication:
    def __init__(self, engine, control_engine, client, *, diff_reader=None,
                 descriptor_reader=None, engineering_registration=None, preview_installation=None,
                 runtime_role="api"):
        self.engine, self.control_engine, self.client = engine, control_engine, client
        self.diff_reader = diff_reader
        self.descriptor_reader = descriptor_reader
        self.engineering_registration, self.preview_installation = engineering_registration, preview_installation
        self.runtime_role = runtime_role

    def start(self, actor, task_id, request, *, idempotency_key):
        validate_actor(actor)
        with UnitOfWork(self.engine) as uow:
            assert_runtime_ready(uow.connection, role=self.runtime_role)
            task, authorization = lock_task_access(uow, actor, task_id, "task.command")
            resource = task_resource(task)
            intent = CommandIntent(request_schema_revision="p2-task-agent-start-r3", caller=actor.principal,
                scope=resource.scope, target=resource.target_scope, action="task.command",
                expected_resource_revision=request.expected_version)
            envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
                idempotency_key=idempotency_key, request_digest=request_digest(intent, request))
            previous = lock_and_get(uow.connection, envelope)
            if previous is not None:
                return previous.status_code, TaskAgentCommandResult.model_validate(previous.result)
            context = TaskCommandContext(uow, actor, task, authorization, envelope)
            try:
                with uow.connection.begin_nested():
                    return 202, self.queue_run_in_uow(context, request)
            except TaskBoundaryError as error:
                result = TaskAgentCommandResult(command_id=envelope.command_id, task_id=task_id,
                    code=error.code, state="rejected")
                save_result(uow.connection, envelope, result, status_code=error.status_code,
                            authorization=authorization.envelope)
                return error.status_code, result

    def queue_run_in_uow(self, context, request):
        """调查、开发和协调共用同一套运行检查、命令记录与工作流队列。"""
        uow, envelope = context.uow, context.envelope
        runtime_request = _prepare_runtime(context, request,
            engineering_registration=self.engineering_registration, preview_installation=self.preview_installation)
        incoming = runtime_request.runtime_input
        result = TaskAgentCommandResult(command_id=envelope.command_id, task_id=incoming.task_id,
            code="agent_run_queued", state="queued", session_id=incoming.session_id,
            run_id=incoming.run_id, workflow_id="agent-" + sha256(incoming.run_id.encode("utf-8")).hexdigest())
        save_result(uow.connection, envelope, result, status_code=202, authorization=context.authorization.envelope)
        enqueue_prepared_run_in_uow(uow, self.client, envelope.command_id, runtime_request,
                                    new_session=request.session_id is None)
        append_event(uow.connection, command_id=envelope.command_id, project_id=context.task["project_id"],
            aggregate_kind="task", aggregate_id=incoming.task_id, aggregate_version=context.task["version"],
            event_type="task.agent_run_queued", schema_version="p2-task-agent-event-r1", payload=result)
        return result

    def cancel_run(self, actor, task_id, run_id, request, *, idempotency_key):
        from .specialist_entry import cancel_agent_run

        return cancel_agent_run(
            self.engine, self.client, actor, task_id, run_id, request, idempotency_key=idempotency_key,
        )

    def delete_session(self, actor, task_id, session_id, request, *, idempotency_key):
        from .session_delete import delete_agent_session

        return delete_agent_session(
            self.control_engine, actor, task_id, session_id, request, idempotency_key=idempotency_key,
        )

    def start_review(self, actor, task_id, request, *, idempotency_key):
        from .specialist_entry import start_specialist_run

        return start_specialist_run(
            self.engine, self.client, actor, task_id, request,
            role="reviewer", idempotency_key=idempotency_key,
        )

    def start_verification(self, actor, task_id, request, *, idempotency_key):
        from .specialist_entry import start_specialist_run

        return start_specialist_run(
            self.engine, self.client, actor, task_id, request,
            role="verifier", idempotency_key=idempotency_key,
        )

    def _load_work_item_descriptors(self, actor, task_id, work_item_id: str | None = None):
        if self.descriptor_reader is None:
            return {}
        specs = {}
        with UnitOfWork(self.control_engine) as uow:
            lock_task_access(uow, actor, task_id, "resource.read")
            stmt = select(workspaces.c.work_item_id, workspaces.c.workspace_id).where(
                workspaces.c.task_id == task_id,
                workspaces.c.materialization_operation_id.is_not(None),
            )
            if work_item_id is not None:
                stmt = stmt.where(workspaces.c.work_item_id == work_item_id)
            for row in uow.connection.execute(stmt.limit(32)).mappings():
                try:
                    specs[row["work_item_id"]] = workspace_read_spec_in_uow(uow, actor, row["workspace_id"])
                except TaskBoundaryError:
                    continue
        descriptors = {}
        for item_id, spec in specs.items():
            try:
                loaded = self.descriptor_reader(spec)
            except Exception:
                loaded = None
            if loaded is not None:
                descriptors[item_id] = loaded
        return descriptors

    def summary(self, actor, task_id):
        validate_actor(actor)
        descriptors = self._load_work_item_descriptors(actor, task_id)
        with UnitOfWork(self.control_engine) as uow:
            task, access = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            return query_agent_summary_in_uow(uow, actor, task,
                authorization_revision=access.envelope.permission_revision,
                engineering_registration=self.engineering_registration,
                preview_installation=self.preview_installation,
                descriptors=descriptors)

    def run_detail(self, actor, task_id, run_id):
        validate_actor(actor)
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            return query_agent_run_in_uow(uow, task, run_id)

    def stream_batch(self, actor, task_id, run_id, *, after: int):
        from .stream_store import read_run_stream_batch

        return read_run_stream_batch(self.control_engine, actor, task_id, run_id, after=after)

    def capabilities(self, actor, task_id, work_item_id):
        validate_actor(actor)
        descriptors = self._load_work_item_descriptors(actor, task_id, work_item_id=work_item_id)
        with UnitOfWork(self.control_engine) as uow:
            task, authorization = lock_task_access(uow, actor, task_id, "resource.read")
            item = uow.connection.execute(select(work_items).where(
                work_items.c.task_id == task_id, work_items.c.work_item_id == work_item_id,
            )).mappings().one_or_none()
            if item is None:
                raise TaskBoundaryError("agent_work_item_not_found", status_code=404)
            return project_work_item_capabilities_in_uow(uow, actor, task, item,
                authorization_revision=authorization.envelope.permission_revision,
                engineering_registration=self.engineering_registration, preview_installation=self.preview_installation,
                descriptors=descriptors)

    def diff(self, actor, task_id, work_item_id):
        validate_actor(actor)
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            if uow.connection.scalar(select(work_items.c.work_item_id).where(
                work_items.c.task_id == task_id, work_items.c.work_item_id == work_item_id)) is None:
                raise TaskBoundaryError("agent_work_item_not_found", status_code=404)
            workspace_id = uow.connection.scalar(select(workspaces.c.workspace_id).where(
                workspaces.c.task_id == task_id, workspaces.c.work_item_id == work_item_id))
            if workspace_id is None:
                return {"workspace_id": None, "work_item_id": work_item_id, "files": [], "truncated": False}
            spec = workspace_read_spec_in_uow(uow, actor, workspace_id)
        if self.diff_reader is None:
            raise TaskBoundaryError("agent_workspace_reader_unavailable")
        result = self.diff_reader(spec)
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            if workspace_read_spec_in_uow(uow, actor, workspace_id) != spec:
                raise TaskBoundaryError("workspace_revision_conflict")
        return result


def _prepare_runtime(context, request, *, engineering_registration, preview_installation):
    uow, task = context.uow, context.task
    check_ordinary_progress(task, expected_version=request.expected_version,
        expected_control_revision=request.expected_control_revision,
        expected_input_validity_revision=request.expected_input_validity_revision)
    decision = (request.role == "developer" and context.actor.principal.kind == "human"
                and request.human_message and request.human_message.strip())
    item = lock_run_work_item(uow.connection, task["task_id"], request.work_item_id, starting=True, role=request.role,
                              decision_session_id=request.session_id if decision else None)
    if active_work_item_run(uow.connection, task["task_id"], request.work_item_id, request.session_id) is not None:
        raise TaskBoundaryError("agent_work_item_has_active_run")
    waiting = select(agent_operation_waits.c.wait_condition_id).join(agent_runs,
        agent_runs.c.run_id == agent_operation_waits.c.from_run_id).join(task_wait_conditions).where(
        task_wait_conditions.c.task_id == task["task_id"], task_wait_conditions.c.state != "closed",
        agent_runs.c.start_json["context"]["work_item_id"].astext == request.work_item_id,
        agent_operation_waits.c.continuation_run_id.is_(None))
    if uow.connection.scalar(waiting.limit(1)):
        raise TaskBoundaryError("agent_operation_waiting")
    # 调查入口已在检查幂等键前核对查询权限，重发同一请求也需要该权限。
    if request.role != "operator":
        authorize_current(uow, context.actor, task_resource(task), "operation.query")
    inputs = read_work_item_run_inputs(uow.connection, task, item, role=request.role)
    write_access = None
    if request.role == "developer":
        if item["revision"] == MAX_REVISION:
            raise TaskBoundaryError("revision_exhausted")
        if (inputs.requirements.assignment is not None and item["owner_session_id"] is not None
                and request.session_id is None):
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        write_access = authorize_current(uow, context.actor, task_resource(task), "workspace.write")
    session_id, version, history_key, policy, tools, binding = _session_for_run(
        context, request, item, declaration=inputs.declaration,
    )
    input_ref, declaration = inputs.input_set_ref, inputs.declaration
    check_new_run_budget(uow.connection, task, declaration.budget, policy,
                         item=item, assignment=inputs.requirements.assignment, binding=binding)
    if write_access is None:
        permission_scopes = ("task.command", "resource.read", "operation.query")
        if request.role == "operator":
            permission_scopes += ("incident.respond",)
        workspace = None
        work_item_revision = item["revision"]
        update_task(context)
    else:
        permission_scopes = ("task.command", "workspace.write", "resource.read", "operation.query")
        require_formal_preview_in_uow(uow, inputs.requirements, engineering_registration=engineering_registration,
                                      preview_installation=preview_installation)
        workspace = read_agent_workspace(uow.connection, task["task_id"], item["work_item_id"])
        if workspace is None:
            workspace_context = TaskCommandContext(uow, context.actor, task, write_access, context.envelope)
            workspace_request = CreateWorkspaceRequest(expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                input_set_ref=input_ref, goal=item["goal"])
            registration = current_engineering_input(uow.connection, task, input_ref)
            result, _ = _create(workspace_context, workspace_request, registration, work_item=item)
            workspace = result.binding
            context.task = workspace_context.task
        else:
            update_task(context)
        work_item_revision = item["revision"] + 1
        uow.connection.execute(update(work_items).where(work_items.c.work_item_id == item["work_item_id"]).values(
            revision=work_item_revision, state="running", blocked_reason=None, owner_session_id=session_id))
    history = EngineeringRef(kind="history", object_id=session_id, revision=str(version), digest=history_key,
                             digest_algorithm="sha256")
    run_id = "agent-run-" + context.envelope.command_id
    human_message = safe_context_text(request.human_message) if request.human_message else None
    package = ContextPackage(context_id="context-" + context.envelope.command_id, context_revision="1", run_id=run_id,
        input_set_ref=input_ref, work_item_id=item["work_item_id"], work_item_revision=work_item_revision,
        requirement_ref=declaration.requirement_ref, acceptance_assets_ref=declaration.acceptance_assets_ref,
        source_ref=declaration.source_ref, baseline_commit=declaration.source_ref.revision,
        starting_history_ref=history, tool_names=tools, permission_revision=context.authorization.envelope.permission_revision,
        permission_scopes=permission_scopes, budget_limit=declaration.budget.amount,
        budget_currency=declaration.budget.currency,
        work_item_spec=build_work_item_run_spec(uow.connection, item, inputs, workspace),
        human_message=human_message)
    incoming = RuntimeInput(task_id=task["task_id"], session_id=session_id, run_id=run_id, expected_session_version=version,
        expected_task_control_revision=task["control_revision"], expected_input_validity_revision=task["input_validity_revision"],
        context_package=EngineeringRef(kind="context", object_id=package.context_id, revision="1",
            digest=contract_digest(package), digest_algorithm="sha256"), input_set=input_ref, committed_history=history)
    return RuntimeStartRequest(runtime_input=incoming, context=package, policy=policy)


def _session_for_run(context, request, item, *, declaration):
    uow, task = context.uow, context.task
    if request.session_id is not None:
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == request.session_id,
            agent_sessions.c.task_id == task["task_id"],
            agent_sessions.c.deleted_at.is_(None),
        ).with_for_update()).mappings().one_or_none()
        if (session is None or session["version"] != request.expected_session_version
                or item["owner_session_id"] not in {None, session["session_id"]}):
            raise TaskBoundaryError("agent_session_version_conflict")
        previous = uow.connection.scalar(select(agent_runs.c.start_json).where(
            agent_runs.c.session_id == session["session_id"]).order_by(
                agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1))
        old = RuntimeStartRequest.model_validate(previous)
        if old.context.work_item_id != request.work_item_id or old.policy.role != request.role:
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        if (request.model_config_id is not None and request.model_config_id != old.policy.model_config_id) or (
            request.model_name is not None and request.model_name != old.policy.model_name
        ) or (
            request.reasoning_effort is not None and request.reasoning_effort != old.policy.reasoning_effort
        ) or (
            request.service_tier is not None and request.service_tier != old.policy.service_tier
        ):
            raise TaskBoundaryError("agent_epoch_policy_change_requires_new_session")
        if {"max_output_tokens"} & request.model_fields_set and request.max_output_tokens is not None:
            raise TaskBoundaryError("agent_session_policy_change_requires_new_session")
        policy = old.policy.model_copy(update={"epoch_id": session["epoch_id"]})
        binding = load_binding_for_policy(uow.connection, policy, project_id=task["project_id"])
        tools = filter_protocol_tools_in_uow(
            uow.connection, task, policy.tool_protocol_revision, declaration=declaration,
        )
        return session["session_id"], session["version"], session["history_key"], policy, tools, binding
    if request.expected_session_version != 0:
        raise TaskBoundaryError("agent_initial_policy_required", status_code=422)
    binding = resolve_selection_in_uow(
        uow.connection,
        task["project_id"],
        model_config_id=request.model_config_id,
        model_name=request.model_name,
    )
    resolved_max_output = (
        min(32_768, binding.model.max_output_tokens)
        if request.max_output_tokens is None
        else request.max_output_tokens
    )
    if resolved_max_output > binding.model.max_output_tokens:
        raise TaskBoundaryError("agent_model_output_limit_exceeded", status_code=422)
    secret_ref = (
        EngineeringRef(
            kind="secret_version",
            object_id=binding.config_id,
            revision=binding.secret_version_id,
            authority="model-configs",
        )
        if binding.auth_mode == "secret_store" and binding.secret_version_id is not None
        else None
    )
    effective_effort, effective_tier = resolve_effective_run_options(
        binding,
        reasoning_effort=request.reasoning_effort,
        service_tier=request.service_tier,
    )
    if request.role == "deployment_planner":
        epoch_id, protocol = "agent-deployment-r1", DEPLOYMENT_TOOL_PROTOCOL_REVISION
    elif request.role == "coordinator":
        epoch_id, protocol = "agent-coordinator-r2", NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION
    elif request.role == "operator":
        epoch_id, protocol = "agent-operator-r1", OPERATOR_TOOL_PROTOCOL_REVISION
    else:
        epoch_id, protocol = "agent-development-r2", NAMED_FULL_TOOL_PROTOCOL_REVISION
    policy = RunPolicy(
        model_config_id=binding.config_id,
        model_config_revision=binding.config_revision,
        model_name=binding.model.model_id,
        secret_version_ref=secret_ref,
        reasoning_effort=effective_effort,
        service_tier=effective_tier,
        epoch_id=epoch_id,
        role=request.role,
        tool_protocol_revision=protocol,
        max_output_tokens=resolved_max_output,
    )
    tools = filter_protocol_tools_in_uow(uow.connection, task, protocol, declaration=declaration)
    return "agent-session-" + context.envelope.command_id, 0, "sha256:" + sha256(b"[]").hexdigest(), policy, tools, binding
