"""开发、部署分析和调查命令在各自的事务内登记会话与 Run。"""

from hashlib import sha256

from sqlalchemy import select

from database.commands import save_result
from database.uow import UnitOfWork
from modules.agent_runtime.agent_start import lock_agent_start, start_agent_in_uow
from modules.agent_runtime.agent_waits import has_open_agent_wait
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import check_ordinary_progress, task_resource
from modules.tasks.tables import work_items
from modules.tasks.records import contract_digest
from modules.tasks.work_item_mutations import start_developer_work
from modules.agent_runtime.work_item_run import build_work_item_run_spec, read_work_item_run_inputs
from modules.identity.actors import validate_actor
from modules.identity.authorization import authorize_current
from modules.sync.events import append_event
from modules.tool_gateway.web_tools import filter_protocol_tools_in_uow
from modules.workspaces.commands import create_workspace_in_uow
from modules.workspaces.operations import current_engineering_input
from modules.workspaces.queries import batch_task_workspace_read_specs_in_uow, workspace_read_spec_in_uow
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.agent.runtime import ContextPackage, ReadonlyRuntimeInput, RunPolicy, RuntimeStartRequest
from packages.contracts.agent.sessions import (
    AGENT_RUN_EVENT_SCHEMA,
    TASK_AGENT_EVENT_SCHEMA,
    AgentRunEventPayload,
    TaskAgentCommandResult,
)
from packages.contracts.agent.tool_protocol import (
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
)
from packages.contracts.agent.turns import RuntimeInput
from packages.contracts.common.references import EngineeringRef
from packages.contracts.workspaces.requests import CreateWorkspaceRequest
from modules.agent_runtime.admission import check_new_run_budget, check_readonly_budget
from modules.agent_runtime.compaction import next_epoch_id
from modules.agent_runtime.model_config_store import (
    load_binding_for_policy,
    resolve_effective_run_options,
    resolve_selection_in_uow,
)
from modules.agent_runtime.registration import (
    active_work_item_run,
    enqueue_prepared_run_in_uow,
    lock_run_work_item,
    read_agent_workspace,
)
from modules.agent_runtime.readonly import readonly_owner
from modules.common.text_safety import safe_context_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.task_run_detail import query_agent_run_in_uow
from modules.collaboration.task_summary import query_agent_summary_in_uow
from modules.agent_runtime.work_item_capabilities import (
    project_work_item_capabilities_in_uow,
    require_formal_preview_in_uow,
)
from modules.workflow.autopilot import AutopilotContext


def agent_starter(ctx: AutopilotContext) -> "TaskAgentApplication":
    """从后台推进上下文构造带工程与预览配置的 Worker 任务 Agent 启动器。"""
    runtime = ctx.runtime
    if runtime.engineering is not None:
        registry = getattr(runtime.engineering, "registry", None)
        registration = getattr(registry, "registration", None)
        preview = getattr(runtime.engineering, "preview_installation", None)
    else:
        registration = getattr(runtime.agent_runtime, "engineering_registration", None)
        preview = getattr(runtime.agent_runtime, "preview_installation", None)
    return TaskAgentApplication(
        runtime.engine,
        runtime.control_engine,
        runtime.client,
        engineering_registration=registration,
        preview_installation=preview,
        runtime_role="worker",
    )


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
        with UnitOfWork(self.engine) as uow:
            access = lock_agent_start(uow, actor, task_id, self.runtime_role)
            return start_agent_in_uow(access, request, idempotency_key, self, manual=True)

    def queue_run_in_uow(self, context, request):
        """开发和协调共用工作项的运行检查、命令记录与工作流队列。"""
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
            event_type="task.agent_run_queued", schema_version=TASK_AGENT_EVENT_SCHEMA, payload=result)
        return result

    def queue_readonly_run_in_uow(self, uow, command_id, body, *, analysis_id=None, incident_id=None):
        """业务命令和分析或调查记录已写入，复用调用方的事务。"""
        session_id, run_id = "agent-session-" + command_id, "agent-run-" + command_id
        incoming = ReadonlyRuntimeInput(analysis_id=analysis_id, incident_id=incident_id,
            session_id=session_id, run_id=run_id,
            committed_history=EngineeringRef(kind="history", object_id=session_id, revision="0",
                digest="sha256:" + sha256(b"[]").hexdigest(), digest_algorithm="sha256"))
        _, context = readonly_owner(uow, command_id, incoming)
        if incident_id and uow.connection.scalar(select(agent_runs.c.run_id).join(agent_sessions).where(
            agent_sessions.c.incident_id == incident_id, agent_runs.c.state.in_(("queued", "running")),
        ).limit(1)):
            raise TaskBoundaryError("agent_session_has_active_run")
        role = "deployment_planner" if analysis_id else "operator"
        policy, binding = _new_policy(uow.connection, context.project_id, body, role)
        request = RuntimeStartRequest(runtime_input=incoming, context=context, policy=policy)
        check_readonly_budget(uow.connection, request, binding=binding, body_bytes=0)
        enqueue_prepared_run_in_uow(uow, self.client, command_id, request, new_session=True)
        append_event(uow.connection, command_id=command_id, project_id=context.project_id,
            aggregate_kind="agent_run", aggregate_id=run_id, aggregate_version=0,
            event_id="agent-run-queued-" + run_id, event_type="agent_run.queued",
            schema_version=AGENT_RUN_EVENT_SCHEMA, payload=AgentRunEventPayload(
                run_id=run_id, session_id=session_id, **request.owner_ids, state="queued"))
        return run_id

    def cancel_run(self, actor, task_id, run_id, request, *, idempotency_key):
        from modules.collaboration.specialist_entry import cancel_agent_run

        return cancel_agent_run(
            self.engine, self.client, actor, task_id, run_id, request, idempotency_key=idempotency_key,
        )

    def stop_session(self, actor, task_id, session_id, request, *, idempotency_key):
        from modules.collaboration.specialist_entry import stop_agent_session

        return stop_agent_session(
            self.control_engine,
            self.client,
            actor,
            task_id,
            session_id,
            request,
            idempotency_key=idempotency_key,
        )

    def delete_session(self, actor, task_id, session_id, request, *, idempotency_key):
        from modules.agent_runtime.session_delete import delete_agent_session

        return delete_agent_session(
            self.control_engine, actor, task_id, session_id, request, idempotency_key=idempotency_key,
        )

    def send_message(self, actor, task_id, session_id, request, *, idempotency_key):
        from modules.agent_runtime.session_inputs import send_session_message

        return send_session_message(
            self.engine,
            self.client,
            actor,
            task_id,
            session_id,
            request,
            idempotency_key=idempotency_key,
            runtime_role=self.runtime_role,
            engineering_registration=self.engineering_registration,
            preview_installation=self.preview_installation,
        )

    def update_message(self, actor, task_id, session_id, input_id, request, *, idempotency_key):
        from modules.agent_runtime.session_inputs import update_session_message

        return update_session_message(
            self.engine,
            actor,
            task_id,
            session_id,
            input_id,
            request,
            idempotency_key=idempotency_key,
            runtime_role=self.runtime_role,
        )

    def delete_message(self, actor, task_id, session_id, input_id, request, *, idempotency_key):
        from modules.agent_runtime.session_inputs import delete_session_message

        return delete_session_message(
            self.engine,
            actor,
            task_id,
            session_id,
            input_id,
            request,
            idempotency_key=idempotency_key,
            runtime_role=self.runtime_role,
        )

    def start_review(self, actor, task_id, request, *, idempotency_key):
        from modules.collaboration.specialist_entry import start_specialist_run

        return start_specialist_run(
            self.engine, self.client, actor, task_id, request,
            role="reviewer", idempotency_key=idempotency_key,
        )

    def start_verification(self, actor, task_id, request, *, idempotency_key):
        from modules.collaboration.specialist_entry import start_specialist_run

        return start_specialist_run(
            self.engine, self.client, actor, task_id, request,
            role="verifier", idempotency_key=idempotency_key,
        )

    def _load_work_item_descriptors(self, actor, task_id, *, work_item_id: str | None = None):
        if self.descriptor_reader is None:
            return {}
        with UnitOfWork(self.engine) as uow:
            specs = batch_task_workspace_read_specs_in_uow(
                uow, actor, task_id, work_item_id=work_item_id,
            )
        descriptors = {}
        for item_id, spec in specs:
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
        with UnitOfWork(self.engine) as uow:
            task, access = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            return query_agent_summary_in_uow(uow, actor, task,
                authorization_revision=access.envelope.permission_revision,
                engineering_registration=self.engineering_registration,
                preview_installation=self.preview_installation,
                descriptors=descriptors)

    def run_detail(self, actor, task_id, run_id):
        validate_actor(actor)
        with UnitOfWork(self.engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            authorize_current(uow, actor, task_resource(task), "operation.query")
            return query_agent_run_in_uow(uow, task, run_id)

    def stream_batch(self, actor, task_id, run_id, *, after: int):
        from modules.agent_runtime.stream_store import read_run_stream_batch

        return read_run_stream_batch(self.engine, actor, task_id, run_id, after=after)

    def session_timeline(
        self,
        actor,
        task_id,
        session_id,
        *,
        after: int | None = None,
        before: int | None = None,
        tail: bool = False,
        limit: int = 100,
    ):
        from modules.agent_runtime.session_timeline import read_session_timeline

        return read_session_timeline(
            self.engine,
            actor,
            task_id,
            session_id,
            after=after,
            before=before,
            tail=tail,
            limit=limit,
        )

    def session_tool_io(self, actor, task_id, session_id, tool_call_id):
        from modules.agent_runtime.session_timeline import read_session_tool_io

        return read_session_tool_io(self.engine, actor, task_id, session_id, tool_call_id)

    def session_stream_batch(self, actor, task_id, session_id, *, after: int = 0):
        from modules.agent_runtime.session_timeline import read_session_stream_batch

        return read_session_stream_batch(self.engine, actor, task_id, session_id, after=after)

    def capabilities(self, actor, task_id, work_item_id):
        validate_actor(actor)
        descriptors = self._load_work_item_descriptors(actor, task_id, work_item_id=work_item_id)
        with UnitOfWork(self.engine) as uow:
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
        with UnitOfWork(self.engine) as uow:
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
        with UnitOfWork(self.engine) as uow:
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
    if has_open_agent_wait(uow.connection, task["task_id"], request.work_item_id):
        raise TaskBoundaryError("agent_operation_waiting")
    authorize_current(uow, context.actor, task_resource(task), "operation.query")
    inputs = read_work_item_run_inputs(uow.connection, task, item, role=request.role)
    write_access = None
    if request.role == "developer":
        write_access = authorize_current(uow, context.actor, task_resource(task), "workspace.write")
    session_id, version, history_key, policy, tools, binding = _session_for_run(
        context, request, declaration=inputs.declaration,
    )
    input_ref, declaration = inputs.input_set_ref, inputs.declaration
    check_new_run_budget(uow.connection, task, declaration.budget, policy,
                         item=item, assignment=None, binding=binding)
    if write_access is None:
        permission_scopes = ("task.command", "resource.read", "operation.query")
        workspace = None
        work_item_revision = item["revision"]
        update_task(context)
    else:
        permission_scopes = ("task.command", "workspace.write", "resource.read", "operation.query")
        require_formal_preview_in_uow(uow, inputs.requirements, engineering_registration=engineering_registration,
                                      preview_installation=preview_installation)
        workspace = read_agent_workspace(uow.connection, task["task_id"], item["work_item_id"])
        work_item_revision = start_developer_work(
            uow.connection, task, item, session_id, new_session=request.session_id is None,
        )
        if workspace is None:
            workspace_context = TaskCommandContext(uow, context.actor, task, write_access, context.envelope)
            workspace_request = CreateWorkspaceRequest(expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                input_set_ref=input_ref, goal=item["goal"])
            registration = current_engineering_input(uow.connection, task, input_ref)
            result, _ = create_workspace_in_uow(workspace_context, workspace_request, registration, work_item=item)
            workspace = result.binding
            context.task = workspace_context.task
        else:
            update_task(context)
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


def _secret_ref_for_binding(binding) -> EngineeringRef | None:
    if binding.auth_mode == "secret_store" and binding.secret_version_id is not None:
        return EngineeringRef(
            kind="secret_version",
            object_id=binding.config_id,
            revision=binding.secret_version_id,
            authority="model-configs",
        )
    return None


def _select_override_binding(
    connection, project_id, old_policy, request, *, config_changed: bool, model_changed: bool,
):
    if config_changed:
        return resolve_selection_in_uow(
            connection, project_id, model_config_id=request.model_config_id, model_name=request.model_name,
        )
    if model_changed:
        if request.model_config_id is not None:
            return resolve_selection_in_uow(
                connection, project_id, model_config_id=request.model_config_id, model_name=request.model_name,
            )
        try:
            return resolve_selection_in_uow(
                connection, project_id, model_config_id=old_policy.model_config_id, model_name=request.model_name,
            )
        except TaskBoundaryError as err:
            if err.code not in {
                "agent_model_configuration_unsupported",
                "agent_model_configuration_disabled",
                "agent_model_configuration_not_found",
            }:
                raise
            return resolve_selection_in_uow(
                connection, project_id, model_config_id=None, model_name=request.model_name,
            )
    return resolve_selection_in_uow(
        connection, project_id, model_config_id=old_policy.model_config_id, model_name=old_policy.model_name,
    )


def _resolve_session_policy(connection, project_id, session, old_policy, request):
    config_changed = request.model_config_id is not None and request.model_config_id != old_policy.model_config_id
    model_changed = request.model_name is not None and request.model_name != old_policy.model_name
    effort_changed = request.reasoning_effort is not None and request.reasoning_effort != old_policy.reasoning_effort
    tier_changed = request.service_tier is not None and request.service_tier != old_policy.service_tier
    max_output_changed = (
        request.max_output_tokens is not None and request.max_output_tokens != old_policy.max_output_tokens
    )
    if not (config_changed or model_changed or effort_changed or tier_changed or max_output_changed):
        policy = old_policy.model_copy(update={"epoch_id": session["epoch_id"]})
        binding = load_binding_for_policy(connection, policy, project_id=project_id)
        return policy, binding

    binding = _select_override_binding(
        connection, project_id, old_policy, request,
        config_changed=config_changed, model_changed=model_changed,
    )
    model_switched = (
        binding.config_id != old_policy.model_config_id or binding.model.model_id != old_policy.model_name
    )
    effective_effort, effective_tier = resolve_effective_run_options(
        binding,
        reasoning_effort=(
            request.reasoning_effort if request.reasoning_effort is not None
            else (None if model_switched else old_policy.reasoning_effort)
        ),
        service_tier=(
            request.service_tier if request.service_tier is not None
            else (None if model_switched else old_policy.service_tier)
        ),
    )
    if request.max_output_tokens is not None:
        resolved_max_output = request.max_output_tokens
    elif model_switched:
        resolved_max_output = binding.model.max_output_tokens
    else:
        resolved_max_output = old_policy.max_output_tokens
    if resolved_max_output > binding.model.max_output_tokens:
        raise TaskBoundaryError("agent_model_output_limit_exceeded", status_code=422)

    policy = RunPolicy(
        model_config_id=binding.config_id,
        model_config_revision=binding.config_revision,
        model_name=binding.model.model_id,
        secret_version_ref=_secret_ref_for_binding(binding),
        reasoning_effort=effective_effort,
        service_tier=effective_tier,
        epoch_id=next_epoch_id(session["epoch_id"]),
        role=old_policy.role,
        instruction_revision=old_policy.instruction_revision,
        tool_protocol_revision=old_policy.tool_protocol_revision,
        max_duration_seconds=old_policy.max_duration_seconds,
        max_no_progress_calls=old_policy.max_no_progress_calls,
        max_output_tokens=resolved_max_output,
        per_request_cost_upper_bound=old_policy.per_request_cost_upper_bound,
    )
    return policy, binding


def _session_for_run(context, request, *, declaration):
    uow, task = context.uow, context.task
    if request.session_id is not None:
        session = uow.connection.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == request.session_id,
            agent_sessions.c.task_id == task["task_id"],
            agent_sessions.c.deleted_at.is_(None),
        ).with_for_update()).mappings().one_or_none()
        if session is None or session["version"] != request.expected_session_version:
            raise TaskBoundaryError("agent_session_version_conflict")
        previous = uow.connection.scalar(select(agent_runs.c.start_json).where(
            agent_runs.c.session_id == session["session_id"]).order_by(
                agent_runs.c.created_at.desc(), agent_runs.c.run_id.desc()).limit(1))
        old = RuntimeStartRequest.model_validate(previous)
        if old.context.work_item_id != request.work_item_id or old.policy.role != request.role:
            raise TaskBoundaryError("agent_session_work_item_mismatch")
        policy, binding = _resolve_session_policy(uow.connection, task["project_id"], session, old.policy, request)
        tools = filter_protocol_tools_in_uow(
            uow.connection, task, policy.tool_protocol_revision, declaration=declaration,
        )
        return session["session_id"], session["version"], session["history_key"], policy, tools, binding
    if request.expected_session_version != 0:
        raise TaskBoundaryError("agent_initial_policy_required", status_code=422)
    policy, binding = _new_policy(uow.connection, task["project_id"], request, request.role)
    tools = filter_protocol_tools_in_uow(uow.connection, task, policy.tool_protocol_revision, declaration=declaration)
    return "agent-session-" + context.envelope.command_id, 0, "sha256:" + sha256(b"[]").hexdigest(), policy, tools, binding


def _new_policy(connection, project_id, request, role):
    binding = resolve_selection_in_uow(
        connection,
        project_id,
        model_config_id=request.model_config_id,
        model_name=request.model_name,
    )
    resolved_max_output = request.max_output_tokens or binding.model.max_output_tokens
    if resolved_max_output > binding.model.max_output_tokens:
        raise TaskBoundaryError("agent_model_output_limit_exceeded", status_code=422)
    secret_ref = _secret_ref_for_binding(binding)
    effective_effort, effective_tier = resolve_effective_run_options(
        binding,
        reasoning_effort=getattr(request, "reasoning_effort", None),
        service_tier=getattr(request, "service_tier", None),
    )
    if role == "deployment_planner":
        epoch_id, protocol = "agent-deployment-r1", DEPLOYMENT_TOOL_PROTOCOL_REVISION
    elif role == "subagent_write":
        epoch_id, protocol = "agent-subagent-write-r1", NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION
    elif role == "subagent_readonly":
        epoch_id, protocol = "agent-subagent-readonly-r1", NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION
    elif role == "operator":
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
        role=role,
        tool_protocol_revision=protocol,
        max_output_tokens=resolved_max_output,
    )
    return policy, binding
