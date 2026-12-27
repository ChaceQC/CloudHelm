"""One bounded SDK turn; durable execution receives identities and emits references."""

import asyncio
import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from pydantic_ai.messages import ModelMessagesTypeAdapter
from sqlalchemy import select, update

from database.commands import get_by_id
from database.notifications import AGENT_STREAM_CHANNEL, notify_in_uow
from database.uow import UnitOfWork
from modules.agent_runtime.agent_start import AUTO_CONTINUE_REASONS
from modules.agent_runtime.agent_waits import resume_ready_waits_in_uow
from modules.common.errors import TaskBoundaryError
from modules.tasks.command_support import TaskCommandContext, command_result, lock_task_access, update_task
from modules.tasks.guards import read_task
from modules.tasks.tables import tasks as tasks_table
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.identity.tables import project_policies
from modules.sync.events import append_event
from modules.tool_gateway.gateway import GatewayFailure, ToolGateway
from modules.tool_gateway.web_tools import WebToolGateway
from modules.common.errors import WorkspaceFileError
from modules.workspaces.tables import current_workspaces as workspaces
from pydantic_ai.tools import DeferredToolResults
from packages.contracts.agent.review_agent import REVIEW_TOOL_SCHEMAS
from packages.contracts.agent.runtime import ReadonlyRuntimeInput, RuntimeStartRequest
from packages.contracts.agent.sessions import AGENT_RUN_EVENT_SCHEMA, AgentRunEventPayload
from packages.contracts.agent.tool_protocol import (
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
)
from packages.contracts.agent.turns import TurnResult
from packages.contracts.agent.verification_agent import VERIFICATION_TOOL_SCHEMAS
from packages.contracts.agent.workspace_edits import WORKSPACE_EDIT_SCHEMAS
from packages.contracts.agent.workspace_ops import (
    WORKSPACE_BUILD_SCHEMAS,
    WORKSPACE_BUILD_WRITES,
    WORKSPACE_ENVIRONMENT_SCHEMAS,
    WORKSPACE_ENVIRONMENT_WRITES,
)
from packages.contracts.agent.workspace_sandbox import WORKSPACE_INSPECT_SCHEMAS, WORKSPACE_SANDBOX_SCHEMAS
from packages.contracts.agent.workspace_tools import CODE_TOOL_SCHEMAS, WORKSPACE_TOOL_SCHEMAS
from packages.contracts.common.references import EngineeringRef
from packages.contracts.tasks.requests import TASK_EVENT_SCHEMA
from .admission import RuntimeAdmission, current_run
from .billing import RuntimeBilling
from .compaction import (
    HISTORY_HARD_LIMIT_BYTES,
    _effective_hard_limit,
    _jsonb_text_bytes,
    compact_history_if_needed,
)
from .compose_tools import WorkspaceInspectGateway
from modules.agent_runtime.context import (
    assemble_context,
    build_continuation_prompt,
    merge_continuation_into_history,
    read_context_spec_in_uow,
)
from modules.common.text_safety import safe_context_value
from .development import (
    DevelopmentLoop, resolve_candidate_handoff_in_uow, restore_untouched_candidate_in_uow,
)
from .inbox import InboxGateway
from .input_scope import continued_work_item, request_for_current_input
from .model_config_store import effective_request_options, load_binding_for_policy, resolve_worker_api_key
from modules.common.text_safety import safe_context_text
from .operations import (
    OperationGateway, load_deferred_results_in_uow, load_interrupted_tool_results_in_uow,
    register_wait_in_uow,
)
from .peer_diff import developer_collaboration, read_peer_diff
from .proposals import InterfaceProposalGateway
from .readonly import prepare_readonly_turn
from .registration import WORKSPACE_PREPARATION_CALL, start_run
from .run_results import archive_history, finish_readonly
from .sdk import RuntimeFailure, TurnOutput, run_turn, tool_call_frontier
from .stream_store import AgentRunStreamWriter
from .tables import agent_histories, agent_runs, agent_sessions
from .tool_errors import rejected_response
from .workspace_tools import WorkspaceCodeGateway
from .workspace_edits import WorkspaceEditGateway
from .workspace_environment import WorkspaceEnvironmentGateway
from .workspace_builds import WorkspaceBuildGateway
from .workspace_sandbox import WorkspaceSandboxGateway
from .verification import (
    VerificationGateway, resolve_verification_handoff_in_uow, verification_handoff,
)
from .review import ReviewGateway, resolve_review_handoff_in_uow, review_handoff

EMPTY_HISTORY = "sha256:" + hashlib.sha256(b"[]").hexdigest()


class AgentRuntimeApplication:
    def __init__(self, engine, client, *, control_engine=None, source_loader=None, handoff_loader=None,
                 code_reader=None, workspace_reader=None, workspace_editor=None, stage_workspace_content=None,
                 apply_workspace_edit=None, development_application=None, environment_log_reader=None,
                 build_definition_loader=None, build_result_reader=None,
                 workspace_sandbox_runner=None, sync_workspace_environment=None, candidate_reader=None,
                 deployment_loader=None, engineering_registration=None, preview_installation=None,
                 web_tool_gateway=None):
        self.engine, self.client = engine, client
        self.control_engine = control_engine or engine
        self.source_loader = source_loader
        self.code_reader = code_reader
        self.deployment_loader = deployment_loader
        self.handoff_loader = handoff_loader
        self.workspace_reader = workspace_reader
        self.workspace_editor, self.stage_workspace_content = workspace_editor, stage_workspace_content
        self.apply_workspace_edit = apply_workspace_edit
        self.development_application, self.environment_log_reader = development_application, environment_log_reader
        self.build_definition_loader, self.build_result_reader = build_definition_loader, build_result_reader
        self.workspace_sandbox_runner = workspace_sandbox_runner
        self.sync_workspace_environment = sync_workspace_environment
        self.candidate_reader = candidate_reader
        self.engineering_registration, self.preview_installation = engineering_registration, preview_installation
        self.web_tool_gateway = web_tool_gateway

    def start(self, source_command_id, request: RuntimeStartRequest):
        if isinstance(request.runtime_input, ReadonlyRuntimeInput):
            raise TaskBoundaryError("agent_owner_mismatch")
        self._require_named_tools(request.policy.tool_protocol_revision)
        with UnitOfWork(self.engine) as uow:
            task = read_task(uow.connection, request.runtime_input.task_id)
            binding = load_binding_for_policy(
                uow.connection, request.policy, project_id=task["project_id"],
                require_enabled=True,
            )
            self._validate_binding(binding, request.policy)
        return start_run(self.engine, self.client, source_command_id, request,
                         engineering_registration=self.engineering_registration,
                         preview_installation=self.preview_installation)

    def _validate_binding(self, binding, policy):
        if policy.max_output_tokens > binding.model.max_output_tokens:
            raise TaskBoundaryError("agent_model_output_limit_exceeded")

    def _require_named_tools(self, protocol):
        if protocol == DEPLOYMENT_TOOL_PROTOCOL_REVISION:
            if self.deployment_loader is None:
                raise TaskBoundaryError("deployment_materials_unavailable")
            return
        if protocol == OPERATOR_TOOL_PROTOCOL_REVISION:
            return
        if protocol == NAMED_COORDINATOR_TOOL_PROTOCOL_REVISION:
            if self.code_reader is None:
                raise TaskBoundaryError("agent_code_reader_unavailable")
            return
        if protocol == NAMED_FULL_TOOL_PROTOCOL_REVISION:
            if self.workspace_reader is None:
                raise TaskBoundaryError("agent_workspace_reader_unavailable")
            if self.workspace_editor is None or self.stage_workspace_content is None:
                raise TaskBoundaryError("agent_workspace_editor_unavailable")
        elif self.candidate_reader is None:
            raise TaskBoundaryError("agent_review_candidate_reader_unavailable"
                                    if protocol == NAMED_REVIEW_TOOL_PROTOCOL_REVISION
                                    else "agent_verification_candidate_reader_unavailable")

    def _check_cancellation_sync(self, request: RuntimeStartRequest) -> str | None:
        incoming = request.runtime_input
        with UnitOfWork(self.control_engine) as uow:
            run_row = uow.connection.execute(
                select(agent_runs.c.state, agent_runs.c.cancel_requested_at).where(
                    agent_runs.c.run_id == incoming.run_id,
                )
            ).mappings().one_or_none()
            if run_row is None:
                return "agent_run_not_current"
            if run_row["cancel_requested_at"] is not None:
                return "agent_run_cancelled"
            if run_row["state"] not in {"queued", "running"}:
                return "agent_run_not_current"
            if isinstance(incoming, ReadonlyRuntimeInput):
                revision = uow.connection.scalar(select(project_policies.c.authorization_revision).where(
                    project_policies.c.project_id == request.context.project_id))
                return "agent_result_requires_review" if revision != request.context.permission_revision else None
            task_row = uow.connection.execute(
                select(
                    tasks_table.c.state,
                    tasks_table.c.declaration_id,
                    tasks_table.c.ordinary_progress_closed,
                    tasks_table.c.cancel_requested_at,
                    tasks_table.c.input_status,
                    tasks_table.c.control_revision,
                    tasks_table.c.input_validity_revision,
                    project_policies.c.authorization_revision,
                ).join(project_policies, project_policies.c.project_id == tasks_table.c.project_id)
                .where(tasks_table.c.task_id == incoming.task_id)
            ).mappings().one_or_none()
            if task_row is None:
                return "agent_run_not_current"
            if (
                task_row["state"] not in {"active", "paused"}
                or task_row["ordinary_progress_closed"]
                or task_row["cancel_requested_at"] is not None
                or task_row["input_status"] != "valid"
                or task_row["control_revision"] != incoming.expected_task_control_revision
                or task_row["authorization_revision"] != request.context.permission_revision
            ):
                return "agent_result_requires_review"
            if task_row["input_validity_revision"] != incoming.expected_input_validity_revision:
                try:
                    continued_work_item(uow.connection, task_row, request)
                except TaskBoundaryError:
                    return "agent_result_requires_review"
            if task_row["state"] == "paused":
                return "task_paused"
        return None

    def advance_session(self, run_id):
        """Called only by the registered DBOS step. Never return raw SDK errors."""
        code = "agent_turn_failed"
        try:
            return asyncio.run(self._advance(run_id))
        except (TaskBoundaryError, WorkspaceFileError, IdentityError) as error:
            code = error.code
        except Exception:
            pass
        try:
            return self._finish(run_id, None, code)
        except Exception:
            pass
        # No caught exception (possibly containing provider material) is chained.
        raise RuntimeError("agent_state_commit_unconfirmed")

    async def _advance(self, run_id):
        admission = RuntimeAdmission(self.engine, run_id)
        request, owner, binding = admission.begin()
        self._require_named_tools(request.policy.tool_protocol_revision)
        if isinstance(request.runtime_input, ReadonlyRuntimeInput):
            materials, prompt, instructions, routes = prepare_readonly_turn(
                self.engine, request, owner, self.deployment_loader)
            gateway = ToolGateway(routes, admission.tool, protocol_revision=request.policy.tool_protocol_revision)
            return await self._run_turn(admission, request, binding, gateway, instructions, prompt, [],
                                        materials=materials)
        operations = OperationGateway(self.engine, self.client)
        with UnitOfWork(self.engine) as uow:
            task, _, run, request, _ = current_run(uow, run_id)
            binding = load_binding_for_policy(
                uow.connection, request.policy, project_id=task["project_id"],
            )
            self._validate_binding(binding, request.policy)
            deferred_results = load_deferred_results_in_uow(uow, run, request)
            spec = read_context_spec_in_uow(uow, task, run, request)
            resume_sdk_call = deferred_results is not None
            if request.policy.role == "developer":
                if spec.workspace is None:
                    raise TaskBoundaryError("agent_workspace_not_found")
                prepared = uow.connection.scalar(select(workspaces.c.materialization_operation_id).where(
                    workspaces.c.workspace_id == spec.workspace.workspace_id))
                if prepared is None:
                    operation_id = operations.prepare_workspace_in_uow(uow, task, run, request, spec.workspace)
                    return self._finish(run_id, None, None, pending=((WORKSPACE_PREPARATION_CALL, operation_id),),
                                        preparation_uow=uow)
            history_ref = request.runtime_input.committed_history
            history = []
            if history_ref.digest != EMPTY_HISTORY:
                history_value = uow.connection.scalar(select(agent_histories.c.value_json).where(
                    agent_histories.c.history_key == history_ref.digest,
                    agent_histories.c.session_id == request.runtime_input.session_id))
                if history_value is None:
                    raise TaskBoundaryError("agent_history_not_found")
                raw = json.dumps(history_value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                if "sha256:" + hashlib.sha256(raw).hexdigest() != history_ref.digest:
                    raise TaskBoundaryError("agent_history_digest_mismatch")
                history = ModelMessagesTypeAdapter.validate_json(raw)
            if deferred_results is None:
                calls, returned_ids = tool_call_frontier(history)
                recovered = load_interrupted_tool_results_in_uow(uow, task, run, request, calls, returned_ids)
                if recovered:
                    deferred_results = recovered
                    resume_sdk_call = True
        context, initial_prompt, instructions = assemble_context(
            spec, self.source_loader, self.handoff_loader, self.candidate_reader,
            code_reader=self.code_reader,
        )
        work_item = {key: context.get(key) for key in (
            "work_item", "work_item_goal", "assignment", "writable_globs", "dependency_candidates")}
        if spec.contacts is not None:
            work_item["collaboration"] = spec.contacts
        prompt = build_continuation_prompt(
            request, context, initial_prompt, history,
            resume_sdk_call=resume_sdk_call, work_item=work_item,
        )
        history, prompt = merge_continuation_into_history(
            history, prompt, initial_prompt=initial_prompt, resume_sdk_call=resume_sdk_call,
        )

        coordinator_read = False
        coordinator_read_lock = asyncio.Lock()

        def _task_read_sync():
            with UnitOfWork(self.engine) as uow:
                current_work_item = dict(work_item)
                if spec.contacts is not None:
                    from modules.tasks.interface_proposals import pending_notices_for_work_item_in_uow

                    task, _, run, current, _ = current_run(uow, run_id)
                    current_work_item["collaboration"] = developer_collaboration(uow, task, run, current)
                    notices = pending_notices_for_work_item_in_uow(uow, task["task_id"], current.context.work_item_id)
                    if notices:
                        current_work_item["interface_change_notices"] = [
                            notice.model_dump(mode="json") for notice in notices
                        ]
                else:
                    task = read_task(uow.connection, request.runtime_input.task_id)
                if request.policy.role == "coordinator":
                    from .coordinator import read_work_plan

                    return safe_context_value(read_work_plan(uow.connection, task))
                workspace_id = None if request.context.verification is not None or request.context.review is not None else uow.connection.scalar(select(workspaces.c.workspace_id).where(
                    workspaces.c.task_id == task["task_id"],
                    workspaces.c.work_item_id == request.context.work_item_id))
                return {"task_id": task["task_id"], "state": task["state"], "goal": context["task_goal"],
                        **current_work_item, "workspace_id": workspace_id, "human_changes": context["human_changes"]}

        async def task_read(arguments, tool_call_id):
            nonlocal coordinator_read
            if request.policy.role == "coordinator":
                async with coordinator_read_lock:
                    if coordinator_read:
                        raise GatewayFailure("agent_no_progress")
                    coordinator_read = True
            return await asyncio.to_thread(_task_read_sync)

        async def submit_operation(arguments, tool_call_id):
            return await asyncio.to_thread(operations.submit_operation, run_id, tool_call_id, arguments.workspace_id)

        async def query_operation(arguments, tool_call_id):
            return await asyncio.to_thread(operations.query_operation, run_id, arguments.operation_id)

        async def await_operation(arguments, tool_call_id):
            return await asyncio.to_thread(operations.await_operation, run_id, tool_call_id, arguments.operation_id)

        web_tools = self.web_tool_gateway if self.web_tool_gateway is not None else WebToolGateway(self.engine)

        async def web_search(arguments, tool_call_id):
            return await asyncio.to_thread(web_tools.search, run_id, arguments)

        async def web_fetch(arguments, tool_call_id):
            return await asyncio.to_thread(web_tools.fetch, run_id, arguments)

        routes = {"task.read": task_read, "submit_operation": submit_operation,
                  "query_operation": query_operation, "await_operation": await_operation,
                  "web.search": web_search, "web.fetch": web_fetch}
        proposals = InterfaceProposalGateway(self.engine, self.client)

        async def list_proposals(arguments, tool_call_id):
            return await asyncio.to_thread(proposals.list_proposals, run_id, arguments)

        async def peer_diff(arguments, tool_call_id):
            return await asyncio.to_thread(read_peer_diff, self.engine, run_id, self.candidate_reader, arguments)

        if request.policy.role == "coordinator":
            for name in CODE_TOOL_SCHEMAS:
                async def read_repo_code(arguments, tool_call_id, route=name):
                    if self.code_reader is None:
                        raise TaskBoundaryError("agent_code_reader_unavailable")
                    try:
                        return await asyncio.to_thread(
                            self.code_reader, spec.source, request.context.baseline_commit, route, arguments,
                        )
                    except WorkspaceFileError as error:
                        return rejected_response(error)

                routes[name] = read_repo_code
            routes["proposal.list"] = list_proposals
            routes["peer.diff"] = peer_diff
        if spec.contacts is not None:
            inbox = InboxGateway(self.engine, self.client, engineering_registration=self.engineering_registration,
                                 preview_installation=self.preview_installation)

            async def send_message(arguments, tool_call_id):
                return await asyncio.to_thread(inbox.send_message, run_id, arguments)

            async def read_inbox(arguments, tool_call_id):
                return await asyncio.to_thread(inbox.read_inbox, run_id)

            async def mark_processed(arguments, tool_call_id):
                return await asyncio.to_thread(inbox.mark_processed, run_id, arguments.message_id)

            async def await_answer(arguments, tool_call_id):
                return await asyncio.to_thread(inbox.await_answer, run_id, arguments.question_id)

            async def submit_proposal(arguments, tool_call_id):
                return await asyncio.to_thread(proposals.submit, run_id, arguments)

            async def await_proposal(arguments, tool_call_id):
                return await asyncio.to_thread(proposals.await_decision, run_id, arguments)

            routes.update({"message.send": send_message, "message.inbox": read_inbox,
                           "message.process": mark_processed, "message.await": await_answer,
                           "peer.diff": peer_diff, "proposal.submit": submit_proposal,
                           "proposal.await": await_proposal, "proposal.list": list_proposals})
        workspace_tools = WorkspaceCodeGateway(self.engine, self.workspace_reader)
        for name in WORKSPACE_TOOL_SCHEMAS:
            async def read_code(arguments, tool_call_id, route=name):
                return await asyncio.to_thread(workspace_tools.query, run_id, route, arguments)

            routes[name] = read_code
        workspace_edits = WorkspaceEditGateway(self.engine, self.client,
            self.workspace_editor, self.stage_workspace_content, apply_edit=self.apply_workspace_edit)
        for name in WORKSPACE_EDIT_SCHEMAS:
            async def edit_code(arguments, tool_call_id, route=name):
                return await asyncio.to_thread(workspace_edits.submit, run_id, tool_call_id, route, arguments)

            routes[name] = edit_code
        environments = WorkspaceEnvironmentGateway(self.engine, self.development_application,
                                                    self.environment_log_reader)
        for name in WORKSPACE_ENVIRONMENT_SCHEMAS:
            async def environment_tool(arguments, tool_call_id, route=name):
                if route in WORKSPACE_ENVIRONMENT_WRITES:
                    return await asyncio.to_thread(environments.submit, run_id, tool_call_id, route, arguments)
                return await asyncio.to_thread(environments.query, run_id, route, arguments)

            routes[name] = environment_tool
        builds = WorkspaceBuildGateway(self.engine, self.client,
                                       self.build_definition_loader, self.build_result_reader)
        for name in WORKSPACE_BUILD_SCHEMAS:
            async def build_tool(arguments, tool_call_id, route=name):
                if route in WORKSPACE_BUILD_WRITES:
                    return await asyncio.to_thread(builds.submit, run_id, tool_call_id, route, arguments)
                return await asyncio.to_thread(builds.query, run_id, arguments)

            routes[name] = build_tool
        sandbox = WorkspaceSandboxGateway(
            self.engine, self.workspace_sandbox_runner,
            workspace_reader=self.workspace_reader,
            sync_environment=self.sync_workspace_environment,
        )
        for name in WORKSPACE_SANDBOX_SCHEMAS:
            async def sandbox_tool(arguments, tool_call_id, route=name):
                return await asyncio.to_thread(sandbox.execute, run_id, route, arguments)

            routes[name] = sandbox_tool
        inspector = WorkspaceInspectGateway(self.engine, self.workspace_reader)
        for name in WORKSPACE_INSPECT_SCHEMAS:
            async def inspect_tool(arguments, tool_call_id, route=name):
                return await asyncio.to_thread(inspector.query, run_id, route, arguments)

            routes[name] = inspect_tool
        verification = VerificationGateway(self.engine, Path(__file__).resolve().parents[2], self.candidate_reader)
        for name in VERIFICATION_TOOL_SCHEMAS:
            async def verify_candidate(arguments, tool_call_id, route=name):
                return await asyncio.to_thread(verification.call, run_id, tool_call_id, route, arguments)

            routes[name] = verify_candidate
        if request.context.review is not None:
            review = ReviewGateway(self.engine, self.candidate_reader)
            for name in REVIEW_TOOL_SCHEMAS:
                async def review_candidate(arguments, tool_call_id, route=name):
                    return await asyncio.to_thread(review.call, run_id, tool_call_id, route, arguments)

                routes[name] = review_candidate
        developer = request.policy.role == "developer"
        loop = DevelopmentLoop(request.policy.max_no_progress_calls)
        if developer:
            for name, route in tuple(routes.items()):
                async def observed_tool(arguments, tool_call_id, route=route, name=name):
                    result = await route(arguments, tool_call_id)
                    loop.observe(name, arguments.model_dump(mode="json"), tool_call_id, result)
                    return result

                routes[name] = observed_tool
        gateway = ToolGateway({name: routes[name] for name in request.context.tool_names if name in routes}, admission.tool,
                              protocol_revision=request.policy.tool_protocol_revision)
        return await self._run_turn(admission, request, binding, gateway, instructions, prompt, history,
                                    spec=spec, loop=loop, deferred_results=deferred_results)

    async def _run_turn(self, admission, request, binding, gateway, instructions, prompt, history, *,
                        spec=None, loop=None, deferred_results=None, materials=None):
        run_id = request.runtime_input.run_id
        failure = None
        stream_writer = AgentRunStreamWriter(self.control_engine, run_id)
        eff_opts = effective_request_options(binding, request.policy)
        request_seq = 0
        cancel_event = asyncio.Event()
        cancel_reason_holder: list[str | None] = [None]

        def combined_stop_reason() -> str | None:
            if cancel_reason_holder[0] is not None:
                return cancel_reason_holder[0]
            return loop.stop_reason() if request.policy.role == "developer" else None

        async def _watch_cancellation() -> None:
            while not cancel_event.is_set():
                await asyncio.sleep(0.4)
                try:
                    reason = await asyncio.to_thread(self._check_cancellation_sync, request)
                except Exception:
                    continue
                if reason is not None:
                    cancel_reason_holder[0] = reason
                    cancel_event.set()
                    return

        async def admit_with_stream(body_digest: str, body_bytes: int) -> str:
            nonlocal request_seq
            record_id = await admission.model_request(body_digest, body_bytes, read_spec=spec)
            if spec is None:
                return record_id
            request_seq += 1
            await stream_writer.emit_request_started(
                request_sequence=request_seq,
                request_record_id=record_id,
                model_name=binding.model.model_id,
                api_protocol=binding.api_protocol,
                reasoning_effort=eff_opts.reasoning_effort,
                service_tier=eff_opts.service_tier,
            )
            return record_id

        watcher_task = asyncio.create_task(_watch_cancellation())
        try:
            with UnitOfWork(self.engine) as uow:
                api_key = resolve_worker_api_key(uow.connection, binding)
            turn_api_key = (
                None
                if binding.auth_mode == "none" and binding.api_protocol == "anthropic_messages"
                else api_key
            )
            output = await run_turn(model_name=binding.model.model_id, base_url=binding.base_url,
                api_key=turn_api_key, auth_mode=binding.auth_mode, api_protocol=binding.api_protocol,
                request_options=eff_opts,
                prompt=prompt, message_history=history,
                max_seconds=None,
                max_output_tokens=request.policy.max_output_tokens,
                admit_request=admit_with_stream,
                record_response=RuntimeBilling(self.engine).record, gateway=gateway,
                instructions=instructions,
                role=request.policy.role,
                stop_reason=combined_stop_reason,
                cancel_event=cancel_event,
                deferred_results=DeferredToolResults(calls=deferred_results) if deferred_results else None,
                on_stream_event=stream_writer.emit if spec is not None else None,
                prompt_cache_key=request.runtime_input.session_id)
        except RuntimeFailure as error:
            failure = error.code
            output = TurnOutput(error.messages, None, stop_reason=error.code)
        finally:
            watcher_task.cancel()
            try:
                await watcher_task
            except asyncio.CancelledError:
                pass
            await stream_writer.close()
        if output.deferred is None:
            raw, effective_epoch, _ = compact_history_if_needed(
                history, output.messages, epoch_id=request.policy.epoch_id,
            )
        else:
            combined_deferred = [*history, *output.messages]
            effective_epoch = request.policy.epoch_id
            if _jsonb_text_bytes(combined_deferred) > _effective_hard_limit(HISTORY_HARD_LIMIT_BYTES):
                raw, effective_epoch, _ = compact_history_if_needed(
                    history, output.messages, epoch_id=request.policy.epoch_id,
                )
            else:
                raw = ModelMessagesTypeAdapter.dump_json(combined_deferred)
                raw = json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        jsonb_size = len(json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(", ", ": ")).encode("utf-8"))
        if len(raw) > HISTORY_HARD_LIMIT_BYTES or jsonb_size > HISTORY_HARD_LIMIT_BYTES:
            return self._finish(run_id, None, "agent_history_limit")
        checked = None
        if materials is not None:
            handoff = None
            if output.deployment is not None and not failure:
                verified = materials.verify(output.deployment)
                checked = (verified, materials.evidence())
                handoff = {"reason": "deployment_analysis_ready", "summary": verified.summary,
                           "next_action": "核对文件依据和建议差异，选择交给开发的文件。"}
            else:
                failure = failure or output.stop_reason or "deployment_output_missing"
        elif request.policy.role == "operator":
            handoff = None
            diagnosis = output.investigation
            if diagnosis is not None:
                handoff = safe_context_value({"reason": "agent_diagnosis_ready",
                    "summary": f"证据　{diagnosis.evidence}\n推断　{diagnosis.inferences}\n未知项　{diagnosis.unknowns}",
                    "next_action": diagnosis.suggestions, "requested_action": diagnosis.requested_action})
            elif not failure:
                failure = output.stop_reason or "agent_diagnosis_missing"
        elif request.policy.role == "coordinator":
            handoff = None
            if output.coordination is not None:
                handoff = safe_context_value(output.coordination.model_dump(mode="json", exclude_none=True))
                handoff["reason"] = "agent_" + handoff["reason"]
                if len(json.dumps(handoff, ensure_ascii=False).encode("utf-8")) > 65536:
                    failure, handoff = "work_plan_too_large", None
            elif output.stop_reason in AUTO_CONTINUE_REASONS:
                handoff = {"reason": output.stop_reason}
            elif not failure:
                failure = output.stop_reason or "agent_coordinator_output_missing"
        else:
            handoff = (review_handoff(output.review, output.stop_reason) if request.context.review else
                       verification_handoff(output.verification, output.stop_reason) if request.context.verification else
                       loop.handoff(output.handoff, output.stop_reason))
        deferred = output.deferred
        pending = tuple((call.tool_call_id, deferred.metadata[call.tool_call_id]["operation_id"])
                        for call in deferred.calls) if deferred else ()
        delivered_notice_ids = tuple(
            str(notice["notice_id"])
            for notice in (getattr(spec, "interface_notices", ()) or ())
            if isinstance(notice, dict) and notice.get("notice_id")
        )
        return self._finish(
            run_id, raw, failure, pending, handoff,
            epoch_id=effective_epoch, checked=checked, delivered_notice_ids=delivered_notice_ids,
        )

    def _finish(self, run_id, history, failure, pending=(), handoff=None, *, epoch_id=None, preparation_uow=None,
                checked=None, delivered_notice_ids=()):
        # Initial preparation, its DBOS command and the waiting Run must commit together.
        with (nullcontext(preparation_uow) if preparation_uow is not None else UnitOfWork(self.engine)) as uow:
            stored = uow.connection.execute(select(agent_runs).where(
                agent_runs.c.run_id == run_id)).mappings().one()
            request = RuntimeStartRequest.model_validate(stored["start_json"])
            if isinstance(request.runtime_input, ReadonlyRuntimeInput):
                return finish_readonly(
                    uow, stored, request, history, failure, handoff, checked, epoch_id, client=self.client,
                )
            try:
                actor = actor_for_command(uow, stored["source_command_id"])
                task, authorization = lock_task_access(uow, actor, request.runtime_input.task_id, "task.command")
                authorized = request.context.permission_revision == authorization.envelope.permission_revision
            except IdentityError:
                authorized = False
                task = read_task(uow.connection, request.runtime_input.task_id, for_update=True)
            session = uow.connection.execute(select(agent_sessions).where(
                agent_sessions.c.session_id == request.runtime_input.session_id).with_for_update()).mappings().one()
            run = uow.connection.execute(select(agent_runs).where(
                agent_runs.c.run_id == run_id).with_for_update()).mappings().one()
            if run["result_json"] is not None:
                return run["result_json"]
            run_cancelled = (
                run.get("cancel_requested_at") is not None
                or failure == "agent_run_cancelled"
                or (handoff is not None and handoff.get("reason") == "agent_run_cancelled")
            )
            current = (not run_cancelled and authorized and task["state"] in {"active", "paused"}
                and not task["ordinary_progress_closed"]
                and task["cancel_requested_at"] is None and task["input_status"] == "valid"
                and task["control_revision"] == request.runtime_input.expected_task_control_revision)
            if current:
                try:
                    request = request_for_current_input(uow.connection, task, request)
                except TaskBoundaryError:
                    current = False
            # 轮询后权限、输入或写入权仍可能变化，以本次事务的核对结果为准。
            interruption = None
            if run_cancelled:
                interruption = "agent_run_cancelled"
            elif not current:
                interruption = "agent_result_requires_review"
            elif request.policy.role == "developer":
                from modules.workspaces.handoff_gates import active_handoff

                workspace_id = uow.connection.scalar(select(workspaces.c.workspace_id).where(
                    workspaces.c.task_id == task["task_id"], workspaces.c.work_item_id == request.context.work_item_id))
                if workspace_id is not None and active_handoff(uow.connection, workspace_id) is not None:
                    interruption = "workspace_handoff_active"
            # 已经提交的工具调用仍要登记等待。任务暂停时，等待的派发入口会拦住下一轮。
            if interruption is None and not pending and (
                task["state"] == "paused" or failure == "task_paused" or (handoff and handoff["reason"] == "task_paused")
            ):
                interruption = "task_paused"
            current = interruption is None
            reference, ids = archive_history(uow.connection, request.runtime_input, history)
            if run_cancelled:
                cancel_note = run.get("cancel_reason") or "Cancelled by authorized operator."
                handoff = {
                    **(handoff if isinstance(handoff, dict) else {}),
                    "reason": "agent_run_cancelled",
                    "summary": f"Run cancelled before completion: {safe_context_text(cancel_note)}",
                    "next_action": "Inspect committed history and any in-flight operations before continuing.",
                    **({"report_id": None} if request.context.verification else
                       {"review": None} if request.context.review else {"candidate_operation_id": None}),
                }
            elif not current and handoff is not None:
                handoff = {**handoff, "reason": interruption}
            candidate_state_restored = False
            if current and handoff is not None and request.policy.role != "coordinator":
                try:
                    with uow.connection.begin_nested():
                        candidate_state_restored = bool(
                            resolve_candidate_handoff_in_uow(uow, run, request, handoff, task=task)
                        )
                        resolve_verification_handoff_in_uow(uow, run, request, handoff)
                        resolve_review_handoff_in_uow(uow, run, request, handoff)
                except (TaskBoundaryError, IdentityError) as error:
                    handoff = {**handoff, "reason": error.code,
                               **({"report_id": None} if request.context.verification else
                                  {"review": None} if request.context.review else {"candidate_operation_id": None})}
            elif (
                (run_cancelled or failure is not None)
                and authorized
                and request.policy.role == "developer"
                and task["state"] == "active"
                and not task["ordinary_progress_closed"]
                and task["cancel_requested_at"] is None
                and task["input_status"] == "valid"
                and task["control_revision"] == request.runtime_input.expected_task_control_revision
            ):
                try:
                    with uow.connection.begin_nested():
                        candidate_state_restored = restore_untouched_candidate_in_uow(uow, task, request)
                except (TaskBoundaryError, IdentityError):
                    candidate_state_restored = False
            if candidate_state_restored and authorized:
                from packages.contracts.tasks.results import TaskChangedEvent

                envelope = get_by_id(uow.connection, stored["source_command_id"]).envelope
                task_ctx = TaskCommandContext(uow, actor, task, authorization, envelope)
                update_task(task_ctx)
                task = task_ctx.task
                append_event(
                    uow.connection,
                    command_id=stored["source_command_id"],
                    project_id=task["project_id"],
                    aggregate_kind="task",
                    aggregate_id=task["task_id"],
                    aggregate_version=task["version"],
                    event_id="agent-run-submitted-" + run_id,
                    event_type="task.work_item_submitted",
                    schema_version=TASK_EVENT_SCHEMA,
                    payload=TaskChangedEvent(
                        result=command_result(task_ctx, "ready", "work_item_candidate_submitted"),
                    ),
                )
            delivery_refs = ()
            if current and handoff is not None and handoff["reason"] in {
                    "agent_candidate_ready", "agent_verification_report_ready", "agent_review_feedback_ready"}:
                from .operations import operation_payload_digest

                delivery_refs = (EngineeringRef(kind="delivery", object_id=run_id,
                    revision="agent-review-r1" if request.context.review else
                        "agent-verification-r1" if request.context.verification else "agent-development-r1",
                    authority="agent-runtime",
                    digest=operation_payload_digest(handoff), digest_algorithm="sha256"),)
            paused = run_cancelled or failure is not None or handoff is not None and handoff["reason"] not in {
                "agent_candidate_ready", "agent_verification_report_ready", "agent_verification_continue_required",
                "agent_review_feedback_ready", "agent_review_continue_required",
                "agent_plan_ready", "agent_proposal_decided", "agent_rework_suggested",
                *AUTO_CONTINUE_REASONS}
            state = "interrupted" if interruption else ("failed" if failure else "succeeded")
            if current and state == "succeeded" and delivered_notice_ids and request.policy.role == "developer":
                from modules.tasks.interface_proposals import acknowledge_notices_in_uow

                acknowledge_notices_in_uow(
                    uow, task["task_id"], request.context.work_item_id, run_id,
                    notice_ids=delivered_notice_ids,
                )
            uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(
                state=state))
            uow.connection.execute(update(agent_sessions).where(agent_sessions.c.session_id == session["session_id"]).values(
                version=session["version"] + 1, state="idle" if current and not paused else "paused", history_key=reference.digest,
                epoch_id=epoch_id or request.policy.epoch_id))
            waits = ()
            if current and pending:
                try:
                    with uow.connection.begin_nested():
                        waits = tuple(register_wait_in_uow(uow, run_id, tool_call_id, operation_id)
                                      for tool_call_id, operation_id in pending)
                except (IdentityError, TaskBoundaryError) as error:
                    if preparation_uow is not None:
                        raise
                    if error.code == "agent_wait_cycle":
                        failure = error.code
                        handoff = {"reason": failure, "summary": "双方都需要对方先回答，已暂停本轮并保留对话。",
                                   "next_action": "核对任务对话，指定一方先按现有约定答复，或补充新的处理意见后继续。",
                                   "sessions": error.object_ids}
                    current, state = False, "interrupted"
                    uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(state=state))
                    uow.connection.execute(update(agent_sessions).where(
                        agent_sessions.c.session_id == session["session_id"]).values(state="paused"))
            turn = TurnResult(run_id=run_id, outcome="waiting_condition" if waits else
                "submitted" if delivery_refs else "continue_required",
                history_delta=reference, request_records=ids, wait_condition_refs=waits, delivery_refs=delivery_refs,
                reason_code=interruption or failure or (
                    "agent_workspace_preparing" if waits and preparation_uow is not None else
                    "agent_proposal_waiting" if waits and pending[0][1].startswith("prop-") else
                    "agent_reply_waiting" if waits and pending[0][1].startswith("msg-") else
                    "agent_operation_waiting" if waits else
                    handoff["reason"] if current and handoff is not None else
                    "agent_turn_committed" if current else "agent_result_requires_review"))
            result = {"state": state, "turn": turn.model_dump(mode="json"),
                      "fenced_control_revision": task["control_revision"]}
            if handoff is not None:
                result["handoff"] = handoff
            uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(result_json=result))
            notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
            append_event(uow.connection, command_id=stored["source_command_id"], project_id=task["project_id"],
                aggregate_kind="agent_run", aggregate_id=run_id, aggregate_version=run["request_count"] + 2,
                event_id="agent-run-finished-" + run_id, event_type="agent_run.finished",
                schema_version=AGENT_RUN_EVENT_SCHEMA, payload=AgentRunEventPayload(
                    run_id=run_id, session_id=session["session_id"], task_id=task["task_id"],
                    state=state, outcome=turn.outcome, reason_code=turn.reason_code))
            if current and delivery_refs and (request.context.verification is not None or request.context.review is not None):
                from modules.workflow.hooks import require_hook

                receipt = require_hook("collaboration.receive_run_feedback_in_uow")(uow, run_id, run["source_command_id"])
                result["rework"] = receipt.model_dump(mode="json")
                uow.connection.execute(update(agent_runs).where(agent_runs.c.run_id == run_id).values(result_json=result))
            resumed_run_id = None
            if current:
                resumed_run_id = resume_ready_waits_in_uow(uow, self.client, session["session_id"],
                    engineering_registration=self.engineering_registration,
                    preview_installation=self.preview_installation)
            if not waits and resumed_run_id is None and self.client is not None:
                from modules.workflow.hooks import call_hook

                call_hook(
                    "orchestration.enqueue_after_agent_run_in_uow",
                    uow, self.client, task, run, request.policy.role, state, turn.reason_code,
                )
            return result
