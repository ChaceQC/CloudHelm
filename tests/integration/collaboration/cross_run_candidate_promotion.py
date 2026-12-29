"""验证跨轮等待后候选自动晋升、延迟候选操作预读取、安全错误码脱敏与单工作项候选恢复。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import importlib
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import select, update

from database.uow import UnitOfWork
from modules.agent_runtime.admission import RuntimeAdmission
from modules.agent_runtime.agent_waits import notify_operation_in_uow
from modules.agent_runtime.harness_loop import (
    ProgressTracker,
    _candidate_op_from_result,
    run_harness_loop,
)
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.registration import read_agent_workspace, start_run
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.agent_runtime.turn_finish import finish_agent_run
from modules.artifacts.content_store import ArtifactStore
from modules.bootstrap_hooks import register_all_hooks
from modules.builds.commands import BuildApplication, resolve_build_operation_in_uow
from modules.builds.definition import definition_for_candidate
from modules.builds.queries import build_view, read_build_intent
from modules.builds.receipts import register_verified_build_observation, verify_build_observation
from modules.collaboration.application import TaskApplication
from modules.execution import engineering_registry as registry
from modules.integration.merge_tables import merge_queue
from modules.orchestration.deployment_adoption import create_project_task
from modules.orchestration.development_workflow import register_development_autopilot_handlers
from modules.orchestration.integration_handlers import register_integration_autopilot_handlers
from modules.projects.tables import projects
from modules.tasks.records import contract_digest
from modules.tasks.tables import work_items
from modules.workflow.autopilot import run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.releases.build_records import BuildExecutionObservation
from packages.contracts.releases.build_requests import RequestBuildRequest
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.requests import (
    MaterializeWorkspaceRequest,
    SubmitWorkspaceCandidateRequest,
)
from tests.contracts.artifact_content import digest as sha256_bytes
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.samples.__main__ import git, start
from tests.fixtures.workspace import edit, engineering, execute, status, workspace_guard
from tests.integration.delivery.deployment_requirements import _import
from tests.integration.releases.source_build_and_release import (
    COMPOSE_AUTO_V1,
    DESCRIPTOR_AUTO_NONE,
    SAMPLE_DOCKERFILE,
    _complete_build_in_hub,
    _publish_oci_to_store,
)

register_all_hooks()
register_development_autopilot_handlers()
register_integration_autopilot_handlers()

RESOURCE_RUNTIME = importlib.import_module("services.dev-runner.resource_runtime")
PROJECT = "handbook"


def _unit_check_candidate_op_and_harness_loop() -> None:
    # 1. _candidate_op_from_result 覆盖直出、嵌套 query_operation、失效、非候选与编辑清除
    assert _candidate_op_from_result(
        "await_operation",
        {"operation_id": "workspace-candidate-op1", "registration": {"applicable": True}},
    ) == (True, "workspace-candidate-op1")
    assert _candidate_op_from_result(
        "query_operation",
        {"operation_id": "workspace-candidate-op2", "result": {"registration": {"applicable": True}}},
    ) == (True, "workspace-candidate-op2")
    assert _candidate_op_from_result(
        "await_operation",
        {"operation_id": "workspace-candidate-stale", "registration": {"applicable": False}},
    ) == (False, None)
    assert _candidate_op_from_result(
        "await_operation",
        {"operation_id": "build-operation-123", "registration": {"applicable": True}},
    ) == (False, None)
    assert _candidate_op_from_result("await_operation", ToolFailed("interrupted")) == (False, None)
    assert _candidate_op_from_result("workspace.apply_patch", {"status": "applied"}) == (True, None)

    # 2. run_harness_loop 预读取 deferred_results 里的 workspace-candidate-* 注册结果
    async def _plain_summary_stream(_messages, _info: AgentInfo):
        yield "候选冻结结果已确认，本次修改已完成。"

    history = [
        ModelRequest(parts=[UserPromptPart(content="请完成修改并冻结候选")]),
        ModelResponse(parts=[
            ToolCallPart(
                tool_name="await_operation",
                args={"operation_id": "workspace-candidate-deferred-1"},
                tool_call_id="call-cand-1",
            ),
        ]),
    ]
    cand_deferred = DeferredToolResults(calls={
        "call-cand-1": {
            "operation_id": "workspace-candidate-deferred-1",
            "state": "registered",
            "registration": {"applicable": True},
        },
    })
    agent = Agent(FunctionModel(stream_function=_plain_summary_stream), output_type=[str, DeferredToolRequests])

    tracker = ProgressTracker(max_no_progress_calls=4)
    out_with_tracker = asyncio.run(run_harness_loop(
        agent=agent,
        model_settings={},
        model_name="mock-model",
        api_protocol="openai_chat_completions",
        role="developer",
        admitted=None,
        prompt=None,
        message_history=history,
        deferred_results=cand_deferred,
        progress_tracker=tracker,
    ))
    assert out_with_tracker.candidate_operation_id == "workspace-candidate-deferred-1", out_with_tracker
    assert tracker.candidate_operation_id == "workspace-candidate-deferred-1"
    assert out_with_tracker.assistant_text == "候选冻结结果已确认，本次修改已完成。"

    out_no_tracker = asyncio.run(run_harness_loop(
        agent=agent,
        model_settings={},
        model_name="mock-model",
        api_protocol="openai_chat_completions",
        role="developer",
        admitted=None,
        prompt=None,
        message_history=history,
        deferred_results=cand_deferred,
        progress_tracker=None,
    ))
    assert out_no_tracker.candidate_operation_id == "workspace-candidate-deferred-1", out_no_tracker

    # 非候选或 applicable=False 的 deferred_results 不应写入 candidate_operation_id
    non_cand_deferred = DeferredToolResults(calls={
        "call-cand-1": {
            "operation_id": "build-operation-xyz",
            "state": "registered",
            "registration": {"applicable": True},
        },
    })
    out_build = asyncio.run(run_harness_loop(
        agent=agent,
        model_settings={},
        model_name="mock-model",
        api_protocol="openai_chat_completions",
        role="developer",
        admitted=None,
        prompt=None,
        message_history=history,
        deferred_results=non_cand_deferred,
        progress_tracker=ProgressTracker(max_no_progress_calls=4),
    ))
    assert out_build.candidate_operation_id is None

    stale_cand_deferred = DeferredToolResults(calls={
        "call-cand-1": {
            "operation_id": "workspace-candidate-stale",
            "state": "registered",
            "registration": {"applicable": False},
        },
    })
    out_stale = asyncio.run(run_harness_loop(
        agent=agent,
        model_settings={},
        model_name="mock-model",
        api_protocol="openai_chat_completions",
        role="developer",
        admitted=None,
        prompt=None,
        message_history=history,
        deferred_results=stale_cand_deferred,
        progress_tracker=ProgressTracker(max_no_progress_calls=4),
    ))
    assert out_stale.candidate_operation_id is None

    # 预读取到候选后，若同轮后续再次编辑工作区，应清空 candidate_operation_id
    edit_turn_step = {"count": 0}

    async def _edit_after_deferred_stream(_messages, _info: AgentInfo):
        edit_turn_step["count"] += 1
        if edit_turn_step["count"] == 1:
            yield {0: DeltaToolCall(name="workspace_apply_patch", json_args='{"path":"app.py"}', tool_call_id="edit-1")}
        else:
            yield "我又修改了文件，旧候选已失效。"

    edit_agent = Agent(FunctionModel(stream_function=_edit_after_deferred_stream), output_type=[str, DeferredToolRequests])

    @edit_agent.tool_plain
    def workspace_apply_patch(path: str) -> dict[str, str]:
        return {"status": "applied", "path": path}

    edit_tracker = ProgressTracker(max_no_progress_calls=4)
    out_edited = asyncio.run(run_harness_loop(
        agent=edit_agent,
        model_settings={},
        model_name="mock-model",
        api_protocol="openai_chat_completions",
        role="developer",
        admitted=None,
        prompt=None,
        message_history=history,
        deferred_results=cand_deferred,
        progress_tracker=edit_tracker,
    ))
    assert out_edited.candidate_operation_id is None, out_edited
    assert edit_tracker.candidate_operation_id is None


def _unit_check_safe_error_code() -> None:
    safe_code = RESOURCE_RUNTIME._safe_error_code

    class _CodedError(Exception):
        def __init__(self, message: str, code: str | None) -> None:
            super().__init__(message)
            self.code = code

    assert safe_code(_CodedError("secret=sk-12345 should not leak", "resource_start_lease_expired")) == (
        "resource_start_lease_expired"
    )
    assert safe_code(_CodedError("Authorization: Bearer sk-secret-999", "bad code with spaces")) == "_CodedError"
    assert safe_code(ValueError("resource_capability_missing")) == "resource_capability_missing"
    assert safe_code(RuntimeError("Bearer sk-secret-token-abcdef at /etc/shadow")) == "RuntimeError"
    assert safe_code(ValueError("")) == "ValueError"
    assert safe_code(ValueError("123_invalid_leading_digit")) == "ValueError"
    assert safe_code(ValueError("a" * 97)) == "ValueError"

    # 验证 start() 闸门关闭时日志只记录安全错误码，不泄露原始异常中的敏感文本
    saved_calls: list[dict] = []

    class _FakeLedger:
        registration = SimpleNamespace(backend="linux-development-r1", executor_instance_id="exec-1")

        def locked(self):
            class _Ctx:
                def __enter__(self):
                    return object()

                def __exit__(self, *args):
                    return False

            return _Ctx()

        def read(self, _db, _reservation_id):
            req = SimpleNamespace(identity=SimpleNamespace(executor_instance_id="exec-1"))
            prev = SimpleNamespace(state="accepted", sequence=1)
            return req, prev

    runner = RESOURCE_RUNTIME.ResourceRunner(_FakeLedger(), SimpleNamespace(backend="linux-development-r1"))
    runner._save = lambda _db, _req, _prev, **vals: saved_calls.append(vals) or vals

    captured_records: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_records.append(record.getMessage())

    handler = _CaptureHandler()
    RESOURCE_RUNTIME.logger.addHandler(handler)
    try:
        def _deny_with_secret():
            raise RuntimeError("db_password=super-secret-value-9999 denied")

        runner.start("res-secret-check", _deny_with_secret)
    finally:
        RESOURCE_RUNTIME.logger.removeHandler(handler)

    assert len(saved_calls) == 1 and saved_calls[0]["state"] == "closed_unstarted"
    assert len(captured_records) == 1
    assert "code=RuntimeError" in captured_records[0], captured_records[0]
    assert "super-secret-value-9999" not in captured_records[0], captured_records[0]
    assert "db_password" not in captured_records[0], captured_records[0]


def run_unit_checks() -> list[str]:
    passed: list[str] = []
    _unit_check_candidate_op_and_harness_loop()
    passed.append("harness_loop_deferred_candidate_and_invalidation")
    _unit_check_safe_error_code()
    passed.append("resource_runtime_safe_error_code_and_log_redaction")
    return passed


def _setup_buildable_repo(hub):
    """创建包含有效 compose.yaml / cloudhelm.project.json / Dockerfile 的测试 Git 仓库并导入。"""
    repo = hub.directory / "buildable-repo"
    repo.mkdir()
    files = {
        "compose.yaml": COMPOSE_AUTO_V1,
        "cloudhelm.project.json": json.dumps(DESCRIPTOR_AUTO_NONE, ensure_ascii=False, indent=2),
        "Dockerfile": SAMPLE_DOCKERFILE,
        "app.py": "def greet():\n    return 'v0'\n",
    }
    for rel, text in files.items():
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    assert source.source_ref.revision == git(repo, "rev-parse", "main")
    config = UpsertModelConfigRequest(
        config_id="offline-check",
        display_name="离线模型",
        auth_mode="none",
        base_url="https://offline.invalid/v1",
        default_model_name="offline",
        set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="model-cfg",
    )
    assert code == 201, saved.code
    with UnitOfWork(hub.api.normal) as uow:
        uow.connection.execute(
            update(projects).where(projects.c.project_id == PROJECT).values(
                delivery_policy=DeliveryPolicy(
                    target_branch="main",
                    acceptance="project",
                    release="manual",
                    auto_deploy=False,
                    monitoring="disabled",
                ).model_dump(mode="json"),
                default_human_test="disabled",
            )
        )
        project_rev = int(uow.connection.scalar(select(projects.c.revision).where(
            projects.c.project_id == PROJECT,
        )))
    base_files = {rel: text.encode("utf-8") for rel, text in files.items()}
    return source, project_rev, base_files


def _fail_build_in_hub(hub, operation_id: str) -> None:
    """按真实核对链登记一条 exit_code=1 的失败构建观测，使 build_view.state 成为 failed。"""
    with UnitOfWork(hub.worker.control) as uow:
        record = resolve_build_operation_in_uow(uow, operation_id)
    method_ref = EngineeringRef(
        kind="method",
        object_id="candidate-build-method-fail",
        revision="1",
        authority="builds",
        digest=sha256_bytes(b"candidate-build-method-fail"),
        digest_algorithm="sha256",
    )
    observation = BuildExecutionObservation(
        observation_id="obs-" + uuid4().hex[:24],
        operation_id=record.operation_id,
        request_digest=record.request_digest,
        build_input_digest=record.build_input_digest,
        executor_instance_id="candidate-local-builder",
        executor_generation=1,
        closure="ended_reconciled",
        exit_code=1,
        artifacts=(),
        method_ref=method_ref,
        observed_at=datetime.now(UTC),
    )
    producer = SimpleNamespace(read_verified_build_observation=lambda op_id, predecessor=False: observation)
    verified_obs = verify_build_observation(record.operation_id, producer)
    with UnitOfWork(hub.worker.normal) as uow:
        register_verified_build_observation(uow, operation_id, verified_obs)


def _create_run1_freeze_and_wait_build(hub, worker, source, project_rev: int, base_files: dict[str, bytes], *, tag: str, app_bytes: bytes):
    """创建单工作项任务，在活跃 Run 1 内冻结候选、提交 candidate build 并以 waiting_condition 结束 Run 1。"""
    actor = hub.actor
    created = create_project_task(
        hub.agents,
        actor,
        PROJECT,
        CreateProjectTask(
            title=f"跨轮候选晋升验证-{tag}",
            goal=f"修改 app.py 并构建候选镜像（{tag}）",
            budget={"amount": "1", "currency": "USD"},
            expected_project_revision=project_rev,
            source_ref=source.source_ref,
            resource_policy="project-development",
            human_test="disabled",
            target_branch="main",
        ),
        f"create-{tag}",
    )
    tasks_worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    assert tasks_worker.run_initial(created.task.command_id).outcome == "ready"
    task_id = created.task.task_id
    inputs = created.input_set_ref

    task = hub.tasks.query(actor, task_id)
    (item,) = task.work_items
    code, run1 = hub.agents.start(
        actor,
        task_id,
        StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id),
        idempotency_key=f"start-run1-{tag}",
    )
    assert code == 202, run1.code
    RuntimeAdmission(hub.worker.normal, run1.run_id).begin()

    with hub.api.normal.connect() as db:
        binding = read_agent_workspace(db, task_id, item.work_item_id)
    workspace_id = binding.workspace_id
    execute(
        hub,
        worker,
        hub.spaces.materialize(
            actor,
            workspace_id,
            MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs)),
            idempotency_key=f"mat-{tag}",
        ),
    )
    edit(hub, worker, workspace_id, inputs, "app.py", app_bytes)
    cur_ws = status(hub, workspace_id)
    saved = execute(
        hub,
        worker,
        hub.spaces.submit_candidate(
            actor,
            workspace_id,
            SubmitWorkspaceCandidateRequest(
                **workspace_guard(hub, cur_ws.binding, inputs),
                expected_manifest_digest=cur_ws.current_manifest_digest,
            ),
            idempotency_key=f"freeze-{tag}",
        ),
    )
    snapshot = saved.snapshot

    # 单工作项在活跃 Run 1 内冻结候选：work_item 进入 submitted、不写 submitted_candidate_id、不提前入队 task.after_candidate
    with hub.api.control.connect() as db:
        wi_row = db.execute(select(work_items.c.state, work_items.c.run_requirements_json).where(
            work_items.c.task_id == task_id,
            work_items.c.work_item_id == item.work_item_id,
        )).mappings().one()
        after_cand_jobs = db.scalars(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.subject_id == task_id,
            autopilot_jobs.c.action == "task.after_candidate",
        )).all()
    assert wi_row["state"] == "submitted", wi_row
    assert (wi_row["run_requirements_json"] or {}).get("submitted_candidate_id") is None, wi_row
    assert after_cand_jobs == [], after_cand_jobs

    # 受理针对该候选的异步 candidate build
    build_app = BuildApplication(hub.api.normal, hub.api.control, enqueue_operation=None)
    cur_task = hub.tasks.query(actor, task_id)
    cand_definition = definition_for_candidate(
        {**base_files, "app.py": app_bytes},
        acceptance_ref=cur_task.declaration.acceptance_assets_ref,
        platform="linux/amd64",
    )
    build_res = build_app.request(
        actor,
        PROJECT,
        RequestBuildRequest(
            **guard(cur_task),
            input_set_ref=inputs,
            source_kind="candidate",
            task_id=task_id,
            candidate_id=snapshot.candidate_id,
            definition=cand_definition,
            build_args={},
        ),
        idempotency_key=f"build-{tag}",
    )
    assert build_res.status_code == 202 and build_res.body.outcome == "accepted", (
        build_res.status_code,
        build_res.body,
    )
    build_op_id = build_res.body.operation_id

    # Run 1 注册对 candidate build 的等待并以 waiting_condition 收尾
    res1 = finish_agent_run(
        hub.worker.normal,
        hub.client,
        run1.run_id,
        None,
        None,
        pending=((f"call-build-{tag}", build_op_id),),
        handoff=None,
    )
    assert res1["state"] == "succeeded", res1
    assert res1["turn"]["outcome"] == "waiting_condition", res1
    assert res1["turn"]["reason_code"] == "agent_operation_waiting", res1
    with hub.api.control.connect() as db:
        sess_state = db.scalar(select(agent_sessions.c.state).where(
            agent_sessions.c.session_id == run1.session_id,
        ))
    assert sess_state == "waiting_external", sess_state
    return task_id, item.work_item_id, run1.session_id, snapshot, build_op_id


def _wake_and_begin_run2(hub, session_id: str, build_op_id: str) -> str:
    """在构建落定后触发等待唤醒，校验新续跑 Run 2 已入队并推进至 running。"""
    with UnitOfWork(hub.worker.normal) as uow:
        notify_operation_in_uow(uow, hub.client, build_op_id)
    with hub.api.control.connect() as db:
        run2_id = db.scalars(select(agent_runs.c.run_id).where(
            agent_runs.c.session_id == session_id,
            agent_runs.c.state == "queued",
        )).one()
    RuntimeAdmission(hub.worker.normal, run2_id).begin()
    return run2_id


def _enqueue_and_begin_same_session_run(hub, session_id: str, prev_run_id: str, new_run_id: str) -> str:
    """在保持 work_item 为 submitted 状态的前提下，为同一会话通过 start_run 登记后续 Run。"""
    with hub.api.control.connect() as db:
        prev_row = db.execute(select(agent_runs.c.source_command_id, agent_runs.c.start_json).where(
            agent_runs.c.run_id == prev_run_id,
        )).mappings().one()
        sess = db.execute(select(agent_sessions).where(
            agent_sessions.c.session_id == session_id,
        )).mappings().one()
        old = RuntimeStartRequest.model_validate(prev_row["start_json"])
        wi_rev = int(db.scalar(select(work_items.c.revision).where(
            work_items.c.task_id == old.runtime_input.task_id,
            work_items.c.work_item_id == old.context.work_item_id,
        )))
    history = EngineeringRef(
        kind="history",
        object_id=session_id,
        revision=str(sess["version"]),
        digest=sess["history_key"],
        digest_algorithm="sha256",
    )
    context = old.context.model_copy(update={
        "context_id": f"context-{new_run_id}",
        "context_revision": "1",
        "run_id": new_run_id,
        "starting_history_ref": history,
        "work_item_revision": wi_rev,
        "human_message": "补充说明一下刚才的改动",
    })
    context_ref = EngineeringRef(
        kind="context",
        object_id=context.context_id,
        revision=context.context_revision,
        digest=contract_digest(context),
        digest_algorithm="sha256",
    )
    incoming = old.runtime_input.model_copy(update={
        "run_id": new_run_id,
        "expected_session_version": sess["version"],
        "context_package": context_ref,
        "committed_history": history,
        "pending_messages": None,
        "deferred_results": None,
    })
    req = RuntimeStartRequest(
        runtime_input=incoming,
        context=context,
        policy=old.policy.model_copy(update={"epoch_id": sess["epoch_id"]}),
    )
    started = start_run(hub.worker.normal, hub.client, prev_row["source_command_id"], req)
    assert started["run_id"] == new_run_id and started["state"] == "queued", started
    RuntimeAdmission(hub.worker.normal, new_run_id).begin()
    return new_run_id


def run_db_integration_checks() -> list[str]:
    passed: list[str] = []
    with isolated_hub() as source_db, services(*source_db) as hub:
        source, project_rev, base_files = _setup_buildable_repo(hub)
        artifacts_dir = hub.directory / "artifacts"
        artifacts_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            with (
                engineering(hub) as worker,
                patch.object(registry, "EngineeringRegistry", return_value=worker.registry),
                ArtifactStore(artifacts_dir) as store,
            ):
                worker.registry.storage.observe = lambda: None
                api_content, _ = _publish_oci_to_store(store, hub.directory, "cross-run-api")

                # ------------------------------------------------------------------
                # 场景 a：Run 1 冻结候选 + candidate build 成功 -> Run 2 纯文本收尾自动晋升并入合并队列
                # ------------------------------------------------------------------
                task_a, wi_a, sess_a, snap_a, build_a = _create_run1_freeze_and_wait_build(
                    hub, worker, source, project_rev, base_files,
                    tag="pass", app_bytes=b"def greet():\n    return 'v1-pass'\n",
                )
                _complete_build_in_hub(hub, store, build_a, {"api": api_content})
                with UnitOfWork(hub.api.control) as uow:
                    _, build_a_rec = read_build_intent(uow.connection, build_a)
                    assert build_view(uow.connection, build_a_rec).state == "succeeded"

                run2_a = _wake_and_begin_run2(hub, sess_a, build_a)
                res2_a = finish_agent_run(
                    hub.worker.normal,
                    hub.client,
                    run2_a,
                    None,
                    None,
                    handoff={
                        "reason": "agent_waiting_input",
                        "summary": "镜像构建验证通过，本次修改已就绪。",
                        "next_action": "如需继续修改请发送消息。",
                        "candidate_operation_id": None,
                    },
                )
                assert res2_a["state"] == "succeeded", res2_a
                assert res2_a["turn"]["reason_code"] == "agent_candidate_ready", res2_a
                assert res2_a["turn"]["outcome"] == "submitted", res2_a
                assert len(res2_a["turn"]["delivery_refs"]) == 1, res2_a
                assert res2_a["handoff"]["reason"] == "agent_candidate_ready", res2_a
                assert res2_a["handoff"]["candidate"]["candidate_id"] == snap_a.candidate_id, res2_a
                assert res2_a["handoff"]["candidate_operation_id"] == snap_a.freeze_operation_id, res2_a

                with hub.api.control.connect() as db:
                    sess_a_state = db.scalar(select(agent_sessions.c.state).where(
                        agent_sessions.c.session_id == sess_a,
                    ))
                    job_a_wf = db.scalars(select(autopilot_jobs.c.workflow_id).where(
                        autopilot_jobs.c.subject_id == task_a,
                        autopilot_jobs.c.action == "task.after_agent_run",
                        autopilot_jobs.c.dedupe_key == f"auto-after-run-{run2_a}",
                    )).one()
                assert sess_a_state == "idle", sess_a_state

                autopilot_a = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, job_a_wf)
                assert autopilot_a["reason_code"] == "merge_enqueued", autopilot_a
                with hub.api.control.connect() as db:
                    queued_entries = db.execute(select(
                        merge_queue.c.entry_id,
                        merge_queue.c.state,
                        merge_queue.c.record_json["candidate"]["candidate_id"].astext.label("candidate_id"),
                    ).where(merge_queue.c.task_id == task_a)).mappings().all()
                assert len(queued_entries) == 1, queued_entries
                assert queued_entries[0]["candidate_id"] == snap_a.candidate_id, queued_entries
                passed.append("single_work_item_cross_run_promotion_and_merge_enqueue")

                # ------------------------------------------------------------------
                # 场景 c：已公告过 agent_candidate_ready 的同候选，Run 3 保持 submitted 再以
                # agent_waiting_input 收尾 -> 命中 already_announced，不重复晋升
                # ------------------------------------------------------------------
                run3_a = _enqueue_and_begin_same_session_run(hub, sess_a, run2_a, f"agent-run3-{uuid4().hex[:12]}")
                with hub.api.control.connect() as db:
                    wi_state_before_run3 = db.scalar(select(work_items.c.state).where(
                        work_items.c.task_id == task_a,
                        work_items.c.work_item_id == wi_a,
                    ))
                assert wi_state_before_run3 == "submitted", wi_state_before_run3

                res3_a = finish_agent_run(
                    hub.worker.normal,
                    hub.client,
                    run3_a,
                    None,
                    None,
                    handoff={
                        "reason": "agent_waiting_input",
                        "summary": "已补充解释改动细节，等待进一步指令。",
                        "next_action": "如需继续请发消息。",
                        "candidate_operation_id": None,
                    },
                )
                assert res3_a["state"] == "succeeded", res3_a
                assert res3_a["turn"]["reason_code"] == "agent_waiting_input", res3_a
                assert res3_a["turn"]["outcome"] == "continue_required", res3_a
                assert res3_a["turn"]["delivery_refs"] == [], res3_a
                assert res3_a["handoff"]["reason"] == "agent_waiting_input", res3_a
                with hub.api.control.connect() as db:
                    sess_a_state_3 = db.scalar(select(agent_sessions.c.state).where(
                        agent_sessions.c.session_id == sess_a,
                    ))
                    job_run3 = db.scalars(select(autopilot_jobs.c.workflow_id).where(
                        autopilot_jobs.c.dedupe_key == f"auto-after-run-{run3_a}",
                    )).all()
                assert sess_a_state_3 == "waiting_input", sess_a_state_3
                assert job_run3 == [], job_run3
                passed.append("already_announced_candidate_not_repromoted")

                # ------------------------------------------------------------------
                # 场景 d：单工作项后续开发 Run 未改工作区即失败（带错误 handoff）-> 恢复 submitted
                # ------------------------------------------------------------------
                task_a_view = hub.tasks.query(hub.actor, task_a)
                with hub.api.control.connect() as db:
                    sess_a_ver = int(db.scalar(select(agent_sessions.c.version).where(
                        agent_sessions.c.session_id == sess_a,
                    )))
                code4, run4_a = hub.agents.start(
                    hub.actor,
                    task_a,
                    StartTaskAgentRequest(
                        **guard(task_a_view),
                        work_item_id=wi_a,
                        session_id=sess_a,
                        expected_session_version=sess_a_ver,
                    ),
                    idempotency_key="start-run4-restore",
                )
                assert code4 == 202, run4_a.code
                with hub.api.control.connect() as db:
                    assert db.scalar(select(work_items.c.state).where(
                        work_items.c.task_id == task_a,
                        work_items.c.work_item_id == wi_a,
                    )) == "running"
                RuntimeAdmission(hub.worker.normal, run4_a.run_id).begin()
                res4_a = finish_agent_run(
                    hub.worker.normal,
                    hub.client,
                    run4_a.run_id,
                    None,
                    "model_request_failed",
                    handoff={
                        "reason": "model_request_failed",
                        "summary": "模型调用异常中断。",
                        "next_action": "请重试。",
                        "candidate_operation_id": None,
                    },
                )
                assert res4_a["state"] == "failed", res4_a
                assert res4_a["turn"]["delivery_refs"] == [], res4_a
                with hub.api.control.connect() as db:
                    wi_state_after_fail = db.scalar(select(work_items.c.state).where(
                        work_items.c.task_id == task_a,
                        work_items.c.work_item_id == wi_a,
                    ))
                assert wi_state_after_fail == "submitted", wi_state_after_fail
                passed.append("single_work_item_restore_untouched_candidate_on_failure")

                # ------------------------------------------------------------------
                # 场景 b：同候选存在失败的 candidate build -> Run 2 不自动晋升，维持 agent_waiting_input
                # ------------------------------------------------------------------
                task_b, _, sess_b, _, build_b = _create_run1_freeze_and_wait_build(
                    hub, worker, source, project_rev, base_files,
                    tag="fail", app_bytes=b"def greet():\n    return 'v2-fail'\n",
                )
                _fail_build_in_hub(hub, build_b)
                with UnitOfWork(hub.api.control) as uow:
                    _, build_b_rec = read_build_intent(uow.connection, build_b)
                    assert build_view(uow.connection, build_b_rec).state == "failed"

                run2_b = _wake_and_begin_run2(hub, sess_b, build_b)
                res2_b = finish_agent_run(
                    hub.worker.normal,
                    hub.client,
                    run2_b,
                    None,
                    None,
                    handoff={
                        "reason": "agent_waiting_input",
                        "summary": "镜像构建失败，请确认修复方向。",
                        "next_action": "请决定如何处理构建报错。",
                        "candidate_operation_id": None,
                    },
                )
                assert res2_b["state"] == "succeeded", res2_b
                assert res2_b["turn"]["reason_code"] == "agent_waiting_input", res2_b
                assert res2_b["turn"]["outcome"] == "continue_required", res2_b
                assert res2_b["turn"]["delivery_refs"] == [], res2_b
                assert res2_b["handoff"]["reason"] == "agent_waiting_input", res2_b
                with hub.api.control.connect() as db:
                    sess_b_state = db.scalar(select(agent_sessions.c.state).where(
                        agent_sessions.c.session_id == sess_b,
                    ))
                    jobs_b = db.scalars(select(autopilot_jobs.c.workflow_id).where(
                        autopilot_jobs.c.subject_id == task_b,
                        autopilot_jobs.c.action == "task.after_agent_run",
                    )).all()
                    merge_b = db.scalars(select(merge_queue.c.entry_id).where(
                        merge_queue.c.task_id == task_b,
                    )).all()
                assert sess_b_state == "waiting_input", sess_b_state
                assert jobs_b == [], jobs_b
                assert merge_b == [], merge_b
                passed.append("failed_candidate_build_blocks_auto_promotion")
        finally:
            for item in sorted(artifacts_dir.rglob("*"), reverse=True):
                if item.is_dir():
                    item.chmod(0o700)
                else:
                    item.chmod(0o600)
            artifacts_dir.chmod(0o700)

    return passed


def main() -> int:
    unit_passed = run_unit_checks()
    db_passed = run_db_integration_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": unit_passed,
        "db_integration_checks": db_passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
