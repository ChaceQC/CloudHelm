"""Agent 运行时应用入口：组装工具路由、两层步进循环、实时输入通知与指标落库。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import httpx
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.tools import DeferredToolResults
from sqlalchemy import select

from database.notifications import AGENT_INPUTS_CHANNEL
from database.uow import UnitOfWork
from modules.common.errors import IdentityError, TaskBoundaryError, WorkspaceFileError
from modules.common.text_safety import safe_context_text, safe_context_value
from modules.identity.tables import project_policies
from modules.tasks.guards import read_task
from modules.tasks.tables import tasks as tasks_table
from modules.tool_gateway.gateway import ToolGateway
from modules.tool_gateway.web_tools import WebToolGateway
from modules.workspaces.tables import current_workspaces as workspaces
from packages.contracts.agent.review_agent import REVIEW_TOOL_SCHEMAS
from packages.contracts.agent.runtime import ReadonlyRuntimeInput, RuntimeStartRequest
from packages.contracts.agent.tool_protocol import (
    DEPLOYMENT_TOOL_PROTOCOL_REVISION,
    NAMED_FULL_TOOL_PROTOCOL_REVISION,
    NAMED_REVIEW_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION,
    NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION,
    OPERATOR_TOOL_PROTOCOL_REVISION,
)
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
from .admission import RuntimeAdmission, current_run
from .billing import RuntimeBilling
from .billing_totals import read_session_token_totals
from .compaction import (
    HISTORY_HARD_LIMIT_BYTES,
    _effective_hard_limit,
    _jsonb_text_bytes,
    compact_history_if_needed,
    strip_redundant_instructions,
)
from .compose_tools import WorkspaceInspectGateway
from .context import (
    assemble_context,
    build_turn_prompt,
    read_context_spec_in_uow,
)
from .harness_loop import HarnessCallbacks, ProgressTracker
from .input_scope import continued_work_item
from .model_config_store import effective_request_options, load_binding_for_policy, resolve_worker_api_key
from .operations import (
    OperationGateway,
    load_deferred_results_in_uow,
    load_interrupted_tool_results_in_uow,
)
from .readonly import prepare_readonly_turn
from .registration import WORKSPACE_PREPARATION_CALL, start_run
from .review import ReviewGateway, review_handoff
from .run_results import _strip_json_nul
from .sdk import CONTINUOUS_CHAT_ROLES, RuntimeFailure, TurnOutput, run_turn, tool_call_frontier
from .session_inputs import (
    claim_next_queue_input_in_uow,
    claim_pending_steers_in_uow,
    has_pending_interrupt_steer,
    read_consumed_input_content_in_uow,
)
from .session_store import append_session_turn_in_uow, update_session_metrics_in_uow
from .stream_store import AgentRunStreamWriter, mark_archived_stream_seq_in_uow
from .subagents import SubagentGateway
from .tables import agent_histories, agent_runs, agent_session_turns
from .task_title_generator import (
    allow_private_model_endpoints_for_scope,
    finalize_title_task,
    maybe_generate_and_save_task_title,
)
from .tool_errors import rejected_response
from .tool_io_store import record_tool_call_io_in_uow, record_tool_result_io_in_uow
from .turn_finish import finish_agent_run
from .verification import VerificationGateway, verification_handoff
from .workspace_builds import WorkspaceBuildGateway
from .workspace_edits import WorkspaceEditGateway
from .workspace_environment import WorkspaceEnvironmentGateway
from .workspace_sandbox import WorkspaceSandboxGateway
from .workspace_tools import WorkspaceCodeGateway

EMPTY_HISTORY = "sha256:" + hashlib.sha256(b"[]").hexdigest()


def _build_continuous_handoff(output: TurnOutput) -> dict[str, Any] | None:
    """将连续对话角色的自然文本回复、候选提交或安全停止整理为收尾摘要。"""
    if output.deferred is not None and output.stop_reason is None:
        return None
    base = {
        "tool_calls": output.tool_calls,
        "repeated_feedback_calls": output.repeated_feedback_calls,
        "max_no_progress_calls": output.max_no_progress_calls,
        "recent_feedback": list(output.recent_feedback),
    }
    if output.stop_reason is not None:
        if output.stop_reason == "agent_output_token_limit":
            return {
                "reason": "agent_output_token_limit",
                "summary": "模型单次输出达到 Token 上限，已保存已完成工具调用，等待续跑继续。",
                "next_action": "请直接基于已有上下文继续推进。",
                "candidate_operation_id": None, **base,
            }
        if output.stop_reason == "agent_no_progress":
            return {
                "reason": "agent_no_progress",
                "summary": f"连续 {output.repeated_feedback_calls} 次工具调用未产生新进展，达到上限后停止。",
                "next_action": "请检查最近的工具报错或调整方案后再发消息继续。",
                "candidate_operation_id": None, **base,
            }
        return {
            "reason": output.stop_reason,
            "summary": f"本轮执行因 {output.stop_reason} 在安全边界停止。",
            "next_action": "请核对已提交历史与操作状态后再继续。",
            "candidate_operation_id": None, **base,
        }
    summary_text = safe_context_text((output.assistant_text or "").strip())[:1600]
    if output.candidate_operation_id:
        return {
            "reason": "agent_candidate_ready",
            "summary": summary_text or "已完成代码修改并冻结候选版本。",
            "next_action": "等待验收与合并队列推进。",
            "candidate_operation_id": output.candidate_operation_id, **base,
        }
    return {
        "reason": "agent_waiting_input",
        "summary": summary_text or "本轮对话已完成，等待下一步指令。",
        "next_action": "如需继续修改或补充要求，请直接发送消息。",
        "candidate_operation_id": None, **base,
    }


def _pack_final_history(
    history: list[ModelMessage], output: TurnOutput, fallback_epoch: str,
) -> tuple[bytes, str] | None:
    base_history: list[ModelMessage] = [] if output.full_history_replaced else history
    target_epoch = output.epoch_id or fallback_epoch
    if output.deferred is None:
        raw, effective_epoch, _ = compact_history_if_needed(base_history, output.messages, epoch_id=target_epoch)
    else:
        combined = strip_redundant_instructions([*base_history, *output.messages])
        effective_epoch = target_epoch
        if _jsonb_text_bytes(combined) > _effective_hard_limit(HISTORY_HARD_LIMIT_BYTES):
            raw, effective_epoch, _ = compact_history_if_needed(base_history, output.messages, epoch_id=target_epoch)
        else:
            raw = ModelMessagesTypeAdapter.dump_json(combined)
    cleaned = _strip_json_nul(json.loads(raw))
    raw = json.dumps(cleaned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    jsonb_size = len(json.dumps(cleaned, ensure_ascii=False, sort_keys=True, separators=(", ", ": ")).encode("utf-8"))
    if len(raw) > HISTORY_HARD_LIMIT_BYTES or jsonb_size > HISTORY_HARD_LIMIT_BYTES:
        return None
    return raw, effective_epoch


def _log_advance_failure(run_id: str, exc: Exception, *, code: str) -> None:
    """向标准错误输出脱敏 JSON 诊断行，严禁输出密钥或异常正文。"""
    try:
        payload = {
            "event": "agent_advance_failed",
            "time": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "error_type": type(exc).__name__,
            "code": code,
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr, flush=True)
    except Exception:
        pass


class AgentRuntimeApplication:
    def __init__(self, engine, client, *, control_engine=None, source_loader=None, handoff_loader=None,
                 code_reader=None, workspace_reader=None, workspace_editor=None, stage_workspace_content=None,
                 apply_workspace_edit=None, development_application=None, environment_log_reader=None,
                 build_definition_loader=None, build_result_reader=None,
                 workspace_sandbox_runner=None, sync_workspace_environment=None, candidate_reader=None,
                 deployment_loader=None, engineering_registration=None, preview_installation=None,
                 web_tool_gateway=None, notification_hub=None, subagent_bridge=None,
                 title_transport: httpx.AsyncBaseTransport | None = None):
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
        self.notification_hub = notification_hub
        self.subagent_bridge = subagent_bridge
        self.title_transport = title_transport

    def start(self, source_command_id, request: RuntimeStartRequest):
        if isinstance(request.runtime_input, ReadonlyRuntimeInput):
            raise TaskBoundaryError("agent_owner_mismatch")
        self._require_named_tools(request.policy.tool_protocol_revision)
        with UnitOfWork(self.engine) as uow:
            task = read_task(uow.connection, request.runtime_input.task_id)
            binding = load_binding_for_policy(uow.connection, request.policy, project_id=task["project_id"], require_enabled=True)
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
        if protocol == NAMED_SUBAGENT_READONLY_TOOL_PROTOCOL_REVISION:
            if self.workspace_reader is None and self.code_reader is None:
                raise TaskBoundaryError("agent_code_reader_unavailable")
            return
        if protocol in {NAMED_FULL_TOOL_PROTOCOL_REVISION, NAMED_SUBAGENT_WRITE_TOOL_PROTOCOL_REVISION}:
            if self.workspace_reader is None:
                raise TaskBoundaryError("agent_workspace_reader_unavailable")
            if self.workspace_editor is None or self.stage_workspace_content is None:
                raise TaskBoundaryError("agent_workspace_editor_unavailable")
            return
        if self.candidate_reader is None:
            raise TaskBoundaryError(
                "agent_review_candidate_reader_unavailable"
                if protocol == NAMED_REVIEW_TOOL_PROTOCOL_REVISION
                else "agent_verification_candidate_reader_unavailable"
            )

    def _check_cancellation_sync(self, request: RuntimeStartRequest) -> str | None:
        incoming = request.runtime_input
        with UnitOfWork(self.control_engine) as uow:
            run_row = uow.connection.execute(select(agent_runs.c.state, agent_runs.c.cancel_requested_at).where(
                agent_runs.c.run_id == incoming.run_id,
            )).mappings().one_or_none()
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
                    tasks_table.c.state, tasks_table.c.declaration_id, tasks_table.c.ordinary_progress_closed,
                    tasks_table.c.cancel_requested_at, tasks_table.c.input_status, tasks_table.c.control_revision,
                    tasks_table.c.input_validity_revision, project_policies.c.authorization_revision,
                ).join(project_policies, project_policies.c.project_id == tasks_table.c.project_id)
                .where(tasks_table.c.task_id == incoming.task_id)
            ).mappings().one_or_none()
            if task_row is None:
                return "agent_run_not_current"
            if (task_row["state"] not in {"active", "paused"} or task_row["ordinary_progress_closed"]
                    or task_row["cancel_requested_at"] is not None or task_row["input_status"] != "valid"
                    or task_row["control_revision"] != incoming.expected_task_control_revision
                    or task_row["authorization_revision"] != request.context.permission_revision):
                return "agent_result_requires_review"
            if task_row["input_validity_revision"] != incoming.expected_input_validity_revision:
                try:
                    continued_work_item(uow.connection, task_row, request)
                except TaskBoundaryError:
                    return "agent_result_requires_review"
            if task_row["state"] == "paused":
                return "task_paused"
        return None

    def advance_session(self, run_id: str):
        """由 DBOS step 调用的执行入口；不向外透传原始 SDK 异常。"""
        code = "agent_turn_failed"
        try:
            return asyncio.run(self._advance(run_id))
        except (TaskBoundaryError, WorkspaceFileError, IdentityError) as error:
            code = error.code
        except Exception as exc:
            _log_advance_failure(run_id, exc, code=code)
        try:
            return self._finish(run_id, None, code)
        except Exception as exc:
            _log_advance_failure(run_id, exc, code="agent_state_commit_unconfirmed")
        raise RuntimeError("agent_state_commit_unconfirmed")

    def _record_initial_user_turn_sync(self, session_id: str, run_id: str, text: str) -> None:
        if not text.strip():
            return
        with UnitOfWork(self.engine) as uow:
            exists_turn = uow.connection.scalar(select(agent_session_turns.c.turn_seq).where(
                agent_session_turns.c.session_id == session_id,
                agent_session_turns.c.run_id == run_id,
                agent_session_turns.c.kind == "user_message",
            ).limit(1))
            if exists_turn is not None:
                return
            append_session_turn_in_uow(
                uow.connection, session_id=session_id, kind="user_message", run_id=run_id,
                payload={"text": text.strip(), "sender_kind": "human"},
            )

    def _build_task_routes(
        self, run_id: str, request: RuntimeStartRequest, spec, context: dict[str, Any],
        work_item: dict[str, Any], operations: OperationGateway, tracker: ProgressTracker | None,
    ) -> dict[str, Any]:
        def _task_read_sync():
            with UnitOfWork(self.engine) as uow:
                task = read_task(uow.connection, request.runtime_input.task_id)
                if request.context.verification or request.context.review:
                    workspace_id = None
                elif spec.workspace is not None:
                    workspace_id = spec.workspace.workspace_id
                else:
                    workspace_id = uow.connection.scalar(
                        select(workspaces.c.workspace_id).where(
                            workspaces.c.task_id == task["task_id"],
                            workspaces.c.work_item_id == request.context.work_item_id,
                        )
                    )
                return {"task_id": task["task_id"], "state": task["state"], "goal": context["task_goal"],
                        **work_item, "workspace_id": workspace_id, "human_changes": context["human_changes"]}

        web_tools = self.web_tool_gateway if self.web_tool_gateway is not None else WebToolGateway(self.engine)
        subagents = SubagentGateway(
            self.engine, self.client,
            subagent_bridge=self.subagent_bridge,
            stage_workspace_content=self.stage_workspace_content,
            apply_workspace_edit=self.apply_workspace_edit,
            engineering_registration=self.engineering_registration,
            preview_installation=self.preview_installation,
        )
        routes: dict[str, Any] = {
            "task.read": lambda _a, _c: asyncio.to_thread(_task_read_sync),
            "submit_operation": lambda a, c: asyncio.to_thread(operations.submit_operation, run_id, c, a.workspace_id),
            "query_operation": lambda a, _c: asyncio.to_thread(operations.query_operation, run_id, a.operation_id),
            "await_operation": lambda a, c: asyncio.to_thread(operations.await_operation, run_id, c, a.operation_id),
            "web.search": lambda a, _c: asyncio.to_thread(web_tools.search, run_id, a),
            "web.fetch": lambda a, _c: asyncio.to_thread(web_tools.fetch, run_id, a),
            "subagent.spawn": lambda a, c: asyncio.to_thread(subagents.spawn, run_id, c, a),
            "subagent.send": lambda a, c: asyncio.to_thread(subagents.send, run_id, c, a),
            "subagent.status": lambda a, _c: asyncio.to_thread(subagents.status, run_id, a),
            "subagent.wait": lambda a, c: asyncio.to_thread(subagents.wait, run_id, c, a),
            "subagent.integrate": lambda a, c: asyncio.to_thread(subagents.integrate, run_id, c, a),
            "subagent.cancel": lambda a, c: asyncio.to_thread(subagents.cancel, run_id, c, a),
        }
        if self.code_reader is not None:
            for name in CODE_TOOL_SCHEMAS:
                async def read_repo_code(arguments, tool_call_id, route=name):
                    try:
                        return await asyncio.to_thread(
                            self.code_reader, spec.source, request.context.baseline_commit, route, arguments,
                        )
                    except WorkspaceFileError as error:
                        return rejected_response(error)
                routes[name] = read_repo_code
        workspace_tools = WorkspaceCodeGateway(self.engine, self.workspace_reader)
        for name in WORKSPACE_TOOL_SCHEMAS:
            routes[name] = lambda a, _c, r=name: asyncio.to_thread(workspace_tools.query, run_id, r, a)
        workspace_edits = WorkspaceEditGateway(
            self.engine, self.client, self.workspace_editor, self.stage_workspace_content,
            apply_edit=self.apply_workspace_edit,
        )
        for name in WORKSPACE_EDIT_SCHEMAS:
            routes[name] = lambda a, c, r=name: asyncio.to_thread(workspace_edits.submit, run_id, c, r, a)
        environments = WorkspaceEnvironmentGateway(self.engine, self.development_application, self.environment_log_reader)
        for name in WORKSPACE_ENVIRONMENT_SCHEMAS:
            if name in WORKSPACE_ENVIRONMENT_WRITES:
                routes[name] = lambda a, c, r=name: asyncio.to_thread(environments.submit, run_id, c, r, a)
            else:
                routes[name] = lambda a, _c, r=name: asyncio.to_thread(environments.query, run_id, r, a)
        builds = WorkspaceBuildGateway(self.engine, self.client, self.build_definition_loader, self.build_result_reader)
        for name in WORKSPACE_BUILD_SCHEMAS:
            if name in WORKSPACE_BUILD_WRITES:
                routes[name] = lambda a, c, r=name: asyncio.to_thread(builds.submit, run_id, c, r, a)
            else:
                routes[name] = lambda a, _c, r=name: asyncio.to_thread(builds.query, run_id, a)
        sandbox = WorkspaceSandboxGateway(
            self.engine, self.workspace_sandbox_runner,
            workspace_reader=self.workspace_reader, sync_environment=self.sync_workspace_environment,
        )
        for name in WORKSPACE_SANDBOX_SCHEMAS:
            routes[name] = lambda a, _c, r=name: asyncio.to_thread(sandbox.execute, run_id, r, a)
        inspector = WorkspaceInspectGateway(self.engine, self.workspace_reader)
        for name in WORKSPACE_INSPECT_SCHEMAS:
            routes[name] = lambda a, _c, r=name: asyncio.to_thread(inspector.query, run_id, r, a)
        verification = VerificationGateway(self.engine, Path(__file__).resolve().parents[2], self.candidate_reader)
        for name in VERIFICATION_TOOL_SCHEMAS:
            routes[name] = lambda a, c, r=name: asyncio.to_thread(verification.call, run_id, c, r, a)
        if request.context.review is not None:
            review = ReviewGateway(self.engine, self.candidate_reader)
            for name in REVIEW_TOOL_SCHEMAS:
                routes[name] = lambda a, c, r=name: asyncio.to_thread(review.call, run_id, c, r, a)
        if tracker is not None:
            for name, route in tuple(routes.items()):
                async def observed_tool(arguments, tool_call_id, route=route, name=name):
                    result = await route(arguments, tool_call_id)
                    tracker.observe(name, arguments.model_dump(mode="json"), tool_call_id, result)
                    return result
                routes[name] = observed_tool
        return routes

    async def _advance(self, run_id: str):
        admission = RuntimeAdmission(self.engine, run_id)
        request, owner, binding = admission.begin()
        self._require_named_tools(request.policy.tool_protocol_revision)
        if isinstance(request.runtime_input, ReadonlyRuntimeInput):
            materials, prompt, instructions, routes = prepare_readonly_turn(
                self.engine, request, owner, self.deployment_loader,
            )
            gateway = ToolGateway(routes, admission.tool, protocol_revision=request.policy.tool_protocol_revision)
            return await self._run_turn(admission, request, binding, gateway, instructions, prompt, [], materials=materials)

        operations = OperationGateway(self.engine, self.client)
        with UnitOfWork(self.engine) as uow:
            task, session, run, request, _ = current_run(uow, run_id)
            source_command_id = run["source_command_id"]
            initial_context_tokens = session["last_context_tokens"]
            binding = load_binding_for_policy(uow.connection, request.policy, project_id=task["project_id"])
            self._validate_binding(binding, request.policy)
            deferred_results = load_deferred_results_in_uow(
                uow, run, request, subagent_bridge=self.subagent_bridge,
            )
            spec = read_context_spec_in_uow(uow, task, run, request)
            resume_sdk_call = deferred_results is not None
            if request.policy.role in {"developer", "subagent_write"}:
                if spec.workspace is None:
                    raise TaskBoundaryError("agent_workspace_not_found")
                prepared = uow.connection.scalar(select(workspaces.c.materialization_operation_id).where(
                    workspaces.c.workspace_id == spec.workspace.workspace_id,
                ))
                if prepared is None:
                    operation_id = operations.prepare_workspace_in_uow(uow, task, run, request, spec.workspace)
                    return self._finish(
                        run_id, None, None, pending=((WORKSPACE_PREPARATION_CALL, operation_id),), preparation_uow=uow,
                    )
            history = self._load_committed_history_in_uow(uow.connection, request)
            consumed_input_text = read_consumed_input_content_in_uow(uow.connection, run_id)
            if deferred_results is None:
                calls, returned_ids = tool_call_frontier(history)
                recovered = load_interrupted_tool_results_in_uow(uow, task, run, request, calls, returned_ids)
                if recovered:
                    deferred_results = recovered
                    resume_sdk_call = True

        context, initial_prompt, instructions = assemble_context(
            spec, self.source_loader, self.handoff_loader, self.candidate_reader, code_reader=self.code_reader,
        )
        work_item = {key: context.get(key) for key in (
            "work_item", "work_item_goal", "writable_globs", "dependency_candidates",
        )}
        history, prompt = build_turn_prompt(
            request, context, initial_prompt, history,
            resume_sdk_call=resume_sdk_call, consumed_input_text=consumed_input_text,
        )
        if consumed_input_text is None and request.policy.role in CONTINUOUS_CHAT_ROLES:
            initial_user_text = request.context.human_message or (spec.task_goal if not history else None)
            if initial_user_text:
                await asyncio.to_thread(
                    self._record_initial_user_turn_sync, request.runtime_input.session_id, run_id, initial_user_text,
                )

        tracker = ProgressTracker(request.policy.max_no_progress_calls) if request.policy.role in CONTINUOUS_CHAT_ROLES else None
        routes = self._build_task_routes(run_id, request, spec, context, work_item, operations, tracker)
        gateway = ToolGateway(
            {name: routes[name] for name in request.context.tool_names if name in routes},
            admission.tool, protocol_revision=request.policy.tool_protocol_revision,
        )
        return await self._run_turn(
            admission, request, binding, gateway, instructions, prompt, history,
            spec=spec, tracker=tracker, deferred_results=deferred_results,
            source_command_id=source_command_id,
            initial_context_tokens=initial_context_tokens,
        )

    def _load_committed_history_in_uow(self, connection, request: RuntimeStartRequest) -> list[ModelMessage]:
        history_ref = request.runtime_input.committed_history
        if history_ref.digest == EMPTY_HISTORY:
            return []
        history_value = connection.scalar(select(agent_histories.c.value_json).where(
            agent_histories.c.history_key == history_ref.digest,
            agent_histories.c.session_id == request.runtime_input.session_id,
        ))
        if history_value is None:
            raise TaskBoundaryError("agent_history_not_found")
        raw = json.dumps(history_value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if "sha256:" + hashlib.sha256(raw).hexdigest() != history_ref.digest:
            raise TaskBoundaryError("agent_history_digest_mismatch")
        return list(ModelMessagesTypeAdapter.validate_json(raw))

    def _build_harness_callbacks(
        self, request: RuntimeStartRequest, *, stream_writer: AgentRunStreamWriter,
        spec, tracker: ProgressTracker | None, cancel_event: asyncio.Event,
        interrupt_event: asyncio.Event, cancel_reason_holder: list[str | None],
        current_request_sequence=None,
    ) -> HarnessCallbacks:
        run_id = request.runtime_input.run_id
        session_id = request.runtime_input.session_id
        task_id = getattr(request.runtime_input, "task_id", None)
        continuous = spec is not None and request.policy.role in CONTINUOUS_CHAT_ROLES

        def combined_stop_reason() -> str | None:
            if cancel_reason_holder[0] is not None:
                return cancel_reason_holder[0]
            return tracker.stop_reason() if tracker is not None else None

        async def _pull_steers():
            def _sync():
                with UnitOfWork(self.engine) as uow:
                    return claim_pending_steers_in_uow(
                        uow.connection, session_id=session_id, run_id=run_id, current_policy=request.policy,
                    )
            return await asyncio.to_thread(_sync)

        async def _pull_next_queue():
            def _sync():
                with UnitOfWork(self.engine) as uow:
                    return claim_next_queue_input_in_uow(
                        uow.connection, session_id=session_id, run_id=run_id, current_policy=request.policy,
                    )
            return await asyncio.to_thread(_sync)

        async def _has_interrupt_steer() -> bool:
            return await asyncio.to_thread(has_pending_interrupt_steer, self.control_engine, session_id)

        async def _on_turn_item(kind: str, payload: dict[str, Any]) -> None:
            tool_call_id = payload.get("tool_call_id") if isinstance(payload.get("tool_call_id"), str) else None

            def _sync():
                with UnitOfWork(self.engine) as uow:
                    append_session_turn_in_uow(
                        uow.connection, session_id=session_id, kind=kind,
                        payload=payload, run_id=run_id, tool_call_id=tool_call_id,
                    )
            await asyncio.to_thread(_sync)

        async def _on_tool_io_call(event: dict[str, Any]) -> bool:
            def _sync() -> bool:
                with UnitOfWork(self.control_engine) as uow:
                    stored, _ = record_tool_call_io_in_uow(
                        uow.connection,
                        session_id=session_id,
                        run_id=run_id,
                        task_id=task_id,
                        tool_call_id=str(event.get("tool_call_id") or ""),
                        tool_name=str(event.get("tool_name") or ""),
                        action=str(event.get("action") or ""),
                        display_kind=str(event.get("display_kind") or "json"),
                        arguments=event.get("arguments"),
                    )
                    return stored

            return await asyncio.to_thread(_sync)

        async def _on_tool_io_result(event: dict[str, Any]) -> bool:
            def _sync() -> bool:
                with UnitOfWork(self.control_engine) as uow:
                    stored, _ = record_tool_result_io_in_uow(
                        uow.connection,
                        session_id=session_id,
                        run_id=run_id,
                        task_id=task_id,
                        tool_call_id=str(event.get("tool_call_id") or ""),
                        tool_name=str(event.get("tool_name") or ""),
                        action=str(event.get("action") or ""),
                        display_kind=str(event.get("display_kind") or "json"),
                        arguments=event.get("arguments"),
                        output=event.get("output"),
                        ok=event.get("ok") if isinstance(event.get("ok"), bool) else None,
                        duration_ms=event.get("duration_ms") if type(event.get("duration_ms")) is int else None,
                    )
                    return stored

            return await asyncio.to_thread(_sync)

        async def _on_metrics(metrics: dict[str, Any]) -> None:
            if metrics.get("live") is False:
                def _sync():
                    with UnitOfWork(self.engine) as uow:
                        update_session_metrics_in_uow(
                            uow.connection,
                            session_id=session_id,
                            context_tokens=metrics.get("context_tokens"),
                            context_window_tokens=metrics.get("context_window_tokens"),
                            output_tps=metrics.get("output_tps"),
                            input_tokens=metrics.get("input_tokens"),
                            cached_input_tokens=metrics.get("cached_input_tokens"),
                            cache_write_tokens=metrics.get("cache_write_tokens"),
                            output_tokens=metrics.get("output_tokens"),
                            ttft_ms=metrics.get("ttft_ms"),
                            generation_ms=metrics.get("generation_ms"),
                        )
                        return read_session_token_totals(uow.connection, (session_id,)).get(session_id)

                session_usage = await asyncio.to_thread(_sync)
                enriched = dict(metrics)
                if session_usage is not None:
                    enriched["session_usage"] = session_usage.model_dump(mode="json")
                if spec is not None:
                    await stream_writer.emit({"kind": "metrics", "metrics": enriched})
                return
            if spec is not None:
                await stream_writer.emit({"kind": "metrics", "metrics": metrics})

        async def _on_step_archived() -> None:
            if spec is None:
                return
            await stream_writer.flush()

            def _sync() -> None:
                with UnitOfWork(self.engine) as uow:
                    mark_archived_stream_seq_in_uow(uow.connection, session_id)

            await asyncio.to_thread(_sync)

        async def _on_step_turns_archived(items) -> None:
            if spec is None:
                return
            await stream_writer.flush()

            def _sync() -> None:
                with UnitOfWork(self.engine) as uow:
                    for kind, payload in items:
                        tool_call_id = (
                            payload.get("tool_call_id")
                            if isinstance(payload.get("tool_call_id"), str)
                            else None
                        )
                        append_session_turn_in_uow(
                            uow.connection,
                            session_id=session_id,
                            kind=kind,
                            payload=payload,
                            run_id=run_id,
                            tool_call_id=tool_call_id,
                        )
                    mark_archived_stream_seq_in_uow(uow.connection, session_id)

            await asyncio.to_thread(_sync)

        return HarnessCallbacks(
            stop_reason=combined_stop_reason,
            cancel_event=cancel_event,
            interrupt_event=interrupt_event if continuous else None,
            has_interrupt_steer=_has_interrupt_steer if continuous else None,
            pull_steers=_pull_steers if continuous else None,
            pull_next_queue=_pull_next_queue if continuous else None,
            on_stream_event=stream_writer.emit if spec is not None else None,
            on_turn_item=_on_turn_item if spec is not None else None,
            on_tool_io_call=_on_tool_io_call,
            on_tool_io_result=_on_tool_io_result,
            on_metrics=_on_metrics,
            current_request_sequence=current_request_sequence,
            on_step_archived=_on_step_archived if spec is not None else None,
            on_step_turns_archived=_on_step_turns_archived if spec is not None else None,
        )

    async def _watch_interrupts(
        self, session_id: str, cancel_event: asyncio.Event, interrupt_event: asyncio.Event,
    ) -> None:
        if self.notification_hub is not None:
            with self.notification_hub.subscribe(AGENT_INPUTS_CHANNEL, (session_id,)) as sub:
                while not cancel_event.is_set():
                    seen = sub.version
                    try:
                        if await asyncio.to_thread(has_pending_interrupt_steer, self.control_engine, session_id):
                            interrupt_event.set()
                    except Exception:
                        pass
                    await sub.wait_since(seen, timeout=0.4)
            return
        while not cancel_event.is_set():
            try:
                if await asyncio.to_thread(has_pending_interrupt_steer, self.control_engine, session_id):
                    interrupt_event.set()
            except Exception:
                pass
            await asyncio.sleep(0.15)

    async def _run_turn(
        self, admission, request: RuntimeStartRequest, binding, gateway, instructions, prompt, history, *,
        spec=None, tracker: ProgressTracker | None = None, deferred_results=None, materials=None,
        source_command_id: str | None = None, initial_context_tokens: int | None = None,
    ):
        run_id, session_id = request.runtime_input.run_id, request.runtime_input.session_id
        failure: str | None = None
        stream_writer = AgentRunStreamWriter(self.control_engine, run_id, session_id=session_id)
        eff_opts = effective_request_options(binding, request.policy)
        request_seq = 0
        cancel_event, interrupt_event = asyncio.Event(), asyncio.Event()
        cancel_reason_holder: list[str | None] = [None]
        callbacks = self._build_harness_callbacks(
            request, stream_writer=stream_writer, spec=spec, tracker=tracker,
            cancel_event=cancel_event, interrupt_event=interrupt_event, cancel_reason_holder=cancel_reason_holder,
            current_request_sequence=lambda: request_seq,
        )

        async def _watch_cancellation() -> None:
            while not cancel_event.is_set():
                await asyncio.sleep(0.3)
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
            if spec is not None:
                request_seq += 1
                await stream_writer.emit_request_started(
                    request_sequence=request_seq, request_record_id=record_id, model_name=binding.model.model_id,
                    api_protocol=binding.api_protocol, reasoning_effort=eff_opts.reasoning_effort,
                    service_tier=eff_opts.service_tier,
                )
            return record_id

        watcher_task = asyncio.create_task(_watch_cancellation())
        interrupt_task = (
            asyncio.create_task(self._watch_interrupts(session_id, cancel_event, interrupt_event))
            if spec is not None and request.policy.role in CONTINUOUS_CHAT_ROLES else None
        )
        title_task: asyncio.Task[str | None] | None = None
        try:
            with UnitOfWork(self.engine) as uow:
                api_key = resolve_worker_api_key(uow.connection, binding)
                title_command_id: str | None = None
                if (
                    spec is not None
                    and request.policy.role == "developer"
                    and not history
                    and deferred_results is None
                    and (spec.task_goal or "").strip()
                ):
                    task_row = uow.connection.execute(
                        select(tasks_table.c.display_title, tasks_table.c.deleted_at).where(
                            tasks_table.c.task_id == request.runtime_input.task_id,
                        )
                    ).mappings().one_or_none()
                    if (
                        task_row is not None
                        and task_row["deleted_at"] is None
                        and task_row["display_title"] is None
                    ):
                        title_command_id = source_command_id or uow.connection.scalar(
                            select(agent_runs.c.source_command_id).where(agent_runs.c.run_id == run_id)
                        )
            turn_api_key = None if binding.auth_mode == "none" and binding.api_protocol == "anthropic_messages" else api_key
            if title_command_id is not None:
                title_task = asyncio.create_task(
                    maybe_generate_and_save_task_title(
                        self.engine,
                        task_id=request.runtime_input.task_id,
                        command_id=title_command_id,
                        goal=spec.task_goal,
                        model_name=binding.model.model_id,
                        base_url=binding.base_url,
                        api_key=turn_api_key,
                        auth_mode=binding.auth_mode,
                        api_protocol=binding.api_protocol,
                        request_options=eff_opts,
                        transport=self.title_transport,
                        allow_private_endpoints=allow_private_model_endpoints_for_scope(binding.scope_kind),
                    )
                )
            output = await run_turn(
                model_name=binding.model.model_id, base_url=binding.base_url, api_key=turn_api_key,
                auth_mode=binding.auth_mode, api_protocol=binding.api_protocol, request_options=eff_opts,
                prompt=prompt, message_history=history, max_seconds=None,
                max_output_tokens=request.policy.max_output_tokens, admit_request=admit_with_stream,
                record_response=RuntimeBilling(self.engine).record, gateway=gateway, instructions=instructions,
                role=request.policy.role, stop_reason=callbacks.stop_reason, cancel_event=cancel_event,
                deferred_results=DeferredToolResults(calls=deferred_results) if deferred_results else None,
                on_stream_event=callbacks.on_stream_event, prompt_cache_key=session_id,
                epoch_id=request.policy.epoch_id, context_window_tokens=binding.model.context_window_tokens,
                initial_context_tokens=initial_context_tokens,
                callbacks=callbacks, progress_tracker=tracker,
            )
        except RuntimeFailure as error:
            failure = error.code
            output = TurnOutput(
                error.messages, None, stop_reason=error.code,
                epoch_id=error.epoch_id, full_history_replaced=error.full_history_replaced,
            )
        finally:
            cancel_event.set()
            for task in (watcher_task, interrupt_task):
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            await finalize_title_task(title_task, timeout_seconds=1.5)
            await stream_writer.close()

        packed = _pack_final_history(history, output, request.policy.epoch_id)
        if packed is None:
            return self._finish(run_id, None, "agent_history_limit")
        raw, effective_epoch = packed
        checked, handoff, failure = self._build_finish_handoff(request, output, failure, materials)
        deferred = output.deferred
        pending = tuple((call.tool_call_id, deferred.metadata[call.tool_call_id]["operation_id"])
                        for call in deferred.calls) if deferred else ()
        return self._finish(run_id, raw, failure, pending, handoff, epoch_id=effective_epoch, checked=checked)

    def _build_finish_handoff(self, request: RuntimeStartRequest, output: TurnOutput, failure: str | None, materials):
        checked = None
        if materials is not None:
            if output.deployment is not None and not failure:
                verified = materials.verify(output.deployment)
                checked = (verified, materials.evidence())
                return checked, {
                    "reason": "deployment_analysis_ready", "summary": verified.summary,
                    "next_action": "核对文件依据和建议差异，选择交给开发的文件。",
                }, failure
            return None, None, failure or output.stop_reason or "deployment_output_missing"
        if request.policy.role == "operator":
            diagnosis = output.investigation
            if diagnosis is not None:
                return None, safe_context_value({
                    "reason": "agent_diagnosis_ready",
                    "summary": f"证据　{diagnosis.evidence}\n推断　{diagnosis.inferences}\n未知项　{diagnosis.unknowns}",
                    "next_action": diagnosis.suggestions, "requested_action": diagnosis.requested_action,
                }), failure
            return None, None, failure or output.stop_reason or "agent_diagnosis_missing"
        if request.context.review:
            return None, review_handoff(output.review, output.stop_reason), failure
        if request.context.verification:
            return None, verification_handoff(output.verification, output.stop_reason), failure
        return None, _build_continuous_handoff(output), failure

    def _finish(self, run_id, history, failure, pending=(), handoff=None, *, epoch_id=None,
                preparation_uow=None, checked=None):
        return finish_agent_run(
            self.engine, self.client, run_id, history, failure, pending, handoff,
            epoch_id=epoch_id, preparation_uow=preparation_uow, checked=checked,
            engineering_registration=self.engineering_registration,
            preview_installation=self.preview_installation,
            subagent_bridge=self.subagent_bridge,
        )
