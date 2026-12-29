"""验证开发环境准备前置异常自动落库、唤醒等待中的 Agent 与详情透传，绝不永久卡死 pending。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
import hashlib
import io
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.operations import _result_in_uow
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.engineering_registry import ENGINEERING_REGISTRATION_SCHEMA, EngineeringRegistration
from modules.execution.reservations import engineering_storage_reservation_id
from modules.execution.tables import resource_reservations
from modules.queries.operations import get_project_operation, list_project_operations
from modules.queries.project_operation_support import format_development_operation_presentation
from modules.sandboxes.development_queries import (
    PREFLIGHT_DIAGNOSTIC_SCHEMA,
    PREFLIGHT_EVENT_TYPE,
    query_development_environment_in_uow,
    query_development_operation_in_uow,
)
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
)
from modules.sync.tables import event_log
from modules.tasks.records import reference_key
from modules.tasks.tables import task_wait_conditions
from modules.tasks.wait_conditions import open_wait
from packages.contracts.agent.runtime import RuntimeStartRequest
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.execution.protocol import canonical_digest
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentRunnerIdentity,
    WorkspaceDevelopmentRuntimeFact,
)
from packages.contracts.tasks.requests import CancelTaskRequest
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.workspace import engineering
from tests.integration.sandboxes.cancel_task_disposes_dev_env import (
    _FakeDevelopmentResourceHost,
    _StubReadyController,
    _accept_prepare,
    _create_developer_actor,
    _create_workspace_for_task,
    _env_and_op_state,
    _register_dev_pool,
    _reservation_state,
    _reserve_dev_env,
)


@contextmanager
def _fake_admitted_storage(base_dir: Path, backing_bytes: int):
    """构造满足真实 WorkspaceDevelopmentJournal 校验的临时本地工作盘挂载视图。"""
    storage_dir = base_dir / "dev-storage-sim"
    work_dir = storage_dir / "workspaces"
    cache_dir = storage_dir / "cache"
    git_dir = storage_dir / "git"
    for path in (storage_dir, work_dir, cache_dir, git_dir):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
    fd = os.open(work_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        snapshot = SimpleNamespace(
            purpose="workspace",
            accounted_backing_bytes=backing_bytes,
        )
        admission = SimpleNamespace(
            directory=work_dir,
            directory_fd=fd,
            snapshot=snapshot,
        )
        storage = SimpleNamespace(
            workspace_root=work_dir,
            cache_root=cache_dir,
            git_root=git_dir,
            admission=admission,
            observe=lambda: snapshot,
        )
        yield storage
    finally:
        os.close(fd)


def _attach_resumable_wait(
    hub, actor, task_id: str, work_item_id: str, inputs, operation_id: str, tag: str,
) -> tuple[str, str, str]:
    """创建一个符合续跑前置条件的已暂停 Run 与 agent_operation_waits 等待记录。"""
    task_view = hub.tasks.query(actor, task_id)
    code, started = hub.agents.start(
        actor,
        task_id,
        StartTaskAgentRequest(**guard(task_view), work_item_id=work_item_id),
        idempotency_key=f"agent-run-preflight-{tag}",
    )
    assert code == 202, started
    wait_id = f"agent-wait-preflight-{tag}-" + uuid4().hex[:16]
    with UnitOfWork(hub.worker.normal) as uow:
        run_row = uow.connection.execute(select(agent_runs).where(
            agent_runs.c.run_id == started.run_id,
        )).mappings().one()
        start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
        uow.connection.execute(update(agent_runs).where(
            agent_runs.c.run_id == started.run_id,
        ).values(
            state="succeeded",
            result_json={
                "turn": {
                    "history_delta": {
                        "digest": start_req.runtime_input.committed_history.digest,
                    }
                }
            },
        ))
        uow.connection.execute(update(agent_sessions).where(
            agent_sessions.c.session_id == started.session_id,
        ).values(
            state="waiting_external",
            version=start_req.runtime_input.expected_session_version + 1,
        ))
        open_wait(uow.connection, task_id, wait_id, reference_key(PROJECT, inputs))
        uow.connection.execute(insert(agent_operation_waits).values(
            wait_condition_id=wait_id,
            session_id=started.session_id,
            from_run_id=started.run_id,
            tool_call_id=f"call-{tag}",
            operation_id=operation_id,
            control_revision=task_view.control_revision,
            input_validity_revision=task_view.input_validity_revision,
        ))
    return wait_id, started.session_id, started.run_id


def _capture_preflight_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("services.hub-worker.engineering_development")
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    return logger, handler, stream


def _check_scenario_1_unstarted_storage_owner_fails_and_wakes_agent(
    hub, worker, owner_actor, dev_actor, dev_runner, fake_dev_host, fake_storage_host, body, storage_ref,
):
    """场景 1（真实路径复现）：_reserve 落库后 _storage_owner 因旧 ResourceHost 拒接失败，自动落库 failed 并唤醒 Agent。"""
    task_id, inputs, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "pf-s1",
    )
    prep = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "pf-s1")

    # 校验 pending 状态下的操作详情已带清晰阶段与摘要
    pending_detail = get_project_operation(hub.api.control, dev_actor, PROJECT, prep.operation_id)
    assert pending_detail.summary.state == "pending"
    assert pending_detail.summary.code == "workspace_development_pending"
    assert "准备开发环境" in (pending_detail.summary.summary or "")
    assert pending_detail.detail["phase"] == "queued"

    wait_id, _, from_run_id = _attach_resumable_wait(
        hub, dev_actor, task_id, binding.work_item_id, inputs, prep.operation_id, "pf-s1",
    )

    # 复现线上事故：storage_host（旧版 ResourceHost）拒绝所有请求，导致 main-volume 被打成 orphaned 并中断 prepare
    fake_storage_host.unreachable = True
    fake_dev_host.unreachable = True
    logger, handler, log_stream = _capture_preflight_logs()
    try:
        result = worker.development_environment(prep.operation_id)
    finally:
        logger.removeHandler(handler)
        fake_storage_host.unreachable = False
        fake_dev_host.unreachable = False

    assert result["state"] == "failed", result
    assert result["code"] == "resource_channel_response_unavailable", result

    # 核对结构化脱敏诊断日志
    logged_lines = [line.strip() for line in log_stream.getvalue().splitlines() if line.strip()]
    assert logged_lines, "前置异常必须输出结构化诊断日志"
    logged = json.loads(logged_lines[-1])
    assert logged["event"] == "workspace_development_preflight_failed"
    assert logged["operation_id"] == prep.operation_id
    assert logged["phase"] == "resource_admission"
    assert logged["code"] == "resource_channel_response_unavailable"
    assert logged["error_type"] == "OSError"
    assert logged["confirmed_unstarted"] is True

    # 核对操作与环境落库为 failed，且不伪造 Runner runtime_fact/stop_fact
    env_row, op_row = _env_and_op_state(hub, prep.environment_id, prep.operation_id)
    assert op_row["operation_state"] == "failed", op_row
    assert op_row["closed_at"] is not None
    assert op_row["observation_json"]["failure_code"] == "resource_channel_response_unavailable"
    assert op_row["observation_json"]["runtime_fact"] is None
    assert op_row["observation_json"]["stop_fact"] is None
    assert env_row["state"] == "failed", env_row["state"]

    # 核对资源守恒：prepare 的 reserved 预留记录未被违规删除
    res_id = engineering_storage_reservation_id(prep.operation_id, storage_ref)
    saved_alloc, saved_receipt = _reservation_state(hub, res_id)
    assert saved_alloc.state == "reserved" and saved_receipt is None

    # 核对 event_log 记录了前置诊断事件，且等待中的 Agent 已被同一事务唤醒并关闭 wait_condition
    with hub.worker.control.connect() as db:
        diag_event = db.execute(select(event_log.c.payload).where(
            event_log.c.aggregate_kind == "workspace_development_environment",
            event_log.c.aggregate_id == prep.environment_id,
            event_log.c.event_type == PREFLIGHT_EVENT_TYPE,
        )).scalar_one_or_none()
        assert diag_event is not None
        assert diag_event["phase"] == "resource_admission"
        assert diag_event["error_code"] == "resource_channel_response_unavailable"

        wait_row = db.execute(select(
            agent_operation_waits.c.continuation_run_id,
            task_wait_conditions.c.state,
            task_wait_conditions.c.resume_blocked_reason,
        ).select_from(
            agent_operation_waits.join(task_wait_conditions)
        ).where(agent_operation_waits.c.wait_condition_id == wait_id)).mappings().one()
        assert wait_row["continuation_run_id"] is not None, wait_row
        assert wait_row["continuation_run_id"] != from_run_id
        assert wait_row["state"] == "closed", wait_row
        assert wait_row["resume_blocked_reason"] is None

    # 核对 ProjectOperationDetailView 与列表接口均清晰展示失败阶段、错误码和中文摘要
    failed_detail = get_project_operation(hub.api.control, dev_actor, PROJECT, prep.operation_id)
    assert failed_detail.summary.state == "failed"
    assert failed_detail.summary.code == "resource_channel_response_unavailable"
    assert "预留与接入宿主资源" in (failed_detail.summary.summary or "")
    assert "resource_channel_response_unavailable" in (failed_detail.summary.summary or "")
    assert failed_detail.detail["phase"] == "resource_admission"
    assert failed_detail.detail["phase_label"] == "预留与接入宿主资源"
    assert failed_detail.detail["error_code"] == "resource_channel_response_unavailable"
    assert failed_detail.detail["environment_state"] == "failed"
    assert failed_detail.detail["diagnostic"]["phase"] == "resource_admission"

    ops_list = list_project_operations(hub.api.control, dev_actor, PROJECT, kind="development")
    matched = next(item for item in ops_list.items if item.operation_id == prep.operation_id)
    assert matched.state == "failed"
    assert matched.code == "resource_channel_response_unavailable"
    assert "预留与接入宿主资源" in (matched.summary or "")

    # 核对 ResourceHost 恢复后取消该任务可安全关停未启动预留并释放资源槽位
    worker_tasks = TaskApplication(
        hub.worker.normal, hub.worker.control, hub.client,
        build_control=worker, development_control=worker,
    )
    tv = hub.tasks.query(owner_actor, task_id)
    cancelled = hub.tasks.cancel(
        owner_actor,
        task_id,
        CancelTaskRequest(
            expected_version=tv.version,
            expected_control_revision=tv.control_revision,
            cancel_reason="cleanup_after_preflight_failure",
        ),
        idempotency_key="cancel-pf-s1",
    )
    assert cancelled.status_code == 202, cancelled.body
    assert worker_tasks.run_control(cancelled.body.command_id).outcome == "cancelled"
    rel_alloc, rel_receipt = _reservation_state(hub, res_id)
    assert rel_alloc.state == "released" and rel_alloc.accounted_vector == ResourceVector()
    assert rel_receipt is not None and rel_receipt.state == "closed_unstarted"
    print("场景 1 通过：前置资源通道失败自动落库 failed、保留预留、唤醒 Agent 并清晰透传详情。", flush=True)


def _check_scenario_2_unconfirmed_start_marks_unknown_and_recovers(
    hub, worker, owner_actor, dev_actor, dev_runner, fake_dev_host, body, storage_ref,
):
    """场景 2：已送达 accepted 后 start 阶段断连（无法确认未启动）时落库 unknown，且恢复后可由真实观测收口。"""
    task_id, inputs, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "pf-s2",
    )
    prep = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "pf-s2")
    wait_id, _, _ = _attach_resumable_wait(
        hub, dev_actor, task_id, binding.work_item_id, inputs, prep.operation_id, "pf-s2",
    )

    alloc = _reserve_dev_env(
        hub, dev_actor, dev_runner, prep.operation_id, prep.request_digest, binding.workspace_id,
    )
    res_id = alloc.identity.reservation_id
    dispatcher = ResourceDispatcher(worker.resources.application, fake_dev_host)
    assert dispatcher.deliver(res_id).state == "reserved"

    # 模拟 start 期间 ResourceHost 不可达（此时已有 accepted 回执，后续 query 也不可达，不能断言未启动）
    fake_dev_host.unreachable = True
    try:
        with patch.object(
            worker.resources,
            "environment",
            side_effect=OSError("resource_channel_response_unavailable"),
        ):
            result = worker.development_environment(prep.operation_id)
    finally:
        fake_dev_host.unreachable = False

    assert result["state"] == "unknown", result
    assert result["code"] == "resource_channel_response_unavailable", result

    env_row, op_row = _env_and_op_state(hub, prep.environment_id, prep.operation_id)
    assert op_row["operation_state"] == "unknown", op_row
    assert op_row["closed_at"] is None
    assert op_row["observation_json"]["schema_revision"] == PREFLIGHT_DIAGNOSTIC_SCHEMA
    assert op_row["observation_json"]["error_code"] == "resource_channel_response_unavailable"
    assert op_row["observation_json"]["phase"] == "resource_admission"
    assert env_row["state"] == "preparing", env_row["state"]

    # unknown 态下不误唤醒 Agent，且查询接口均不因诊断 JSON 抛 ValidationError
    with UnitOfWork(hub.api.control) as uow:
        op_view = query_development_operation_in_uow(uow, dev_actor, prep.environment_id, prep.operation_id)
        assert op_view.operation_state == "unknown" and op_view.observation is None
        env_view = query_development_environment_in_uow(uow, dev_actor, prep.environment_id)
        assert env_view.state == "preparing" and env_view.latest_observation is None

    unknown_detail = get_project_operation(hub.api.control, dev_actor, PROJECT, prep.operation_id)
    assert unknown_detail.summary.state == "unknown"
    assert unknown_detail.summary.code == "resource_channel_response_unavailable"
    assert "结果待核对" in (unknown_detail.summary.summary or "")
    assert "预留与接入宿主资源" in (unknown_detail.summary.summary or "")
    assert unknown_detail.detail["phase"] == "resource_admission"
    assert unknown_detail.detail["error_code"] == "resource_channel_response_unavailable"
    assert unknown_detail.detail["diagnostic"]["error_code"] == "resource_channel_response_unavailable"

    with hub.worker.control.connect() as db:
        wait_row = db.execute(select(
            agent_operation_waits.c.continuation_run_id,
            task_wait_conditions.c.state,
        ).select_from(
            agent_operation_waits.join(task_wait_conditions)
        ).where(agent_operation_waits.c.wait_condition_id == wait_id)).mappings().one()
        assert wait_row["continuation_run_id"] is None
        assert wait_row["state"] == "waiting"

    # 恢复后，真实 Runner 观测可覆盖 unknown 诊断并正常收口为 succeeded / ready，并唤醒 Agent
    assert dispatcher.start(res_id).state == "active"
    obs_id = uuid4().hex
    runner_id = WorkspaceDevelopmentRunnerIdentity(
        runner_id=dev_runner.executor_instance_id,
        runner_generation=dev_runner.resource_generation,
        observation_id=obs_id,
        observation_digest=canonical_digest({"obs": obs_id, "op": prep.operation_id}),
        observed_at=datetime.now(UTC),
    )
    ready_obs = WorkspaceDevelopmentEnvironmentObservation(
        environment_id=prep.environment_id,
        operation_id=prep.operation_id,
        request_digest=prep.request_digest,
        profile_revision="container-dev-r1",
        binding=binding,
        storage_ref=storage_ref,
        source_manifest_digest=manifest_digest,
        services=("app",),
        dev_image="python:3.12-slim",
        state="ready",
        runtime_fact=WorkspaceDevelopmentRuntimeFact(
            status="running",
            process_id="pid-dev-2002",
            runner=runner_id,
            binding=binding,
            source_manifest_digest=manifest_digest,
        ),
    )
    prev_runtime_for = worker.development.runtime_for
    worker.development.runtime_for = lambda _op_id: _StubReadyController({prep.operation_id: ready_obs})
    try:
        registered = worker.development.register_observation(prep.operation_id)
    finally:
        worker.development.runtime_for = prev_runtime_for
    assert registered.state == "ready"

    env_after, op_after = _env_and_op_state(hub, prep.environment_id, prep.operation_id)
    assert env_after["state"] == "ready" and op_after["operation_state"] == "succeeded"

    with hub.worker.control.connect() as db:
        wait_after = db.execute(select(
            agent_operation_waits.c.continuation_run_id,
            task_wait_conditions.c.state,
        ).select_from(
            agent_operation_waits.join(task_wait_conditions)
        ).where(agent_operation_waits.c.wait_condition_id == wait_id)).mappings().one()
        assert wait_after["continuation_run_id"] is not None
        assert wait_after["state"] == "closed"

    # 清理释放资源槽位
    worker_tasks = TaskApplication(
        hub.worker.normal, hub.worker.control, hub.client,
        build_control=worker, development_control=worker,
    )
    tv = hub.tasks.query(owner_actor, task_id)
    cancelled = hub.tasks.cancel(
        owner_actor,
        task_id,
        CancelTaskRequest(
            expected_version=tv.version,
            expected_control_revision=tv.control_revision,
            cancel_reason="cleanup_pf_s2",
        ),
        idempotency_key="cancel-pf-s2",
    )
    assert worker_tasks.run_control(cancelled.body.command_id).outcome == "cancelled"
    print("场景 2 通过：结果不明的前置异常落库 unknown 并展示诊断，恢复后可被真实观测覆盖收口并唤醒 Agent。", flush=True)


def _check_scenario_3_none_observation_guard_and_presentations(
    hub, worker, owner_actor, dev_actor, body, storage_ref,
):
    """场景 3：_result_in_uow 在 observation 为 None 的失败诊断记录下不抛 AttributeError，并核对各态摘要。"""
    task_id, inputs, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "pf-s3",
    )
    prep = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "pf-s3")
    _, _, from_run_id = _attach_resumable_wait(
        hub, dev_actor, task_id, binding.work_item_id, inputs, prep.operation_id, "pf-s3",
    )

    # 模拟仅写入诊断对象（非 WorkspaceDevelopmentEnvironmentObservation）的 failed 操作记录
    diag_payload = {
        "schema_revision": PREFLIGHT_DIAGNOSTIC_SCHEMA,
        "operation_id": prep.operation_id,
        "environment_id": prep.environment_id,
        "request_digest": prep.request_digest,
        "operation_state": "failed",
        "phase": "resource_admission",
        "error_code": "resource_channel_request_rejected",
        "failure_code": "resource_channel_request_rejected",
        "error_type": "OSError",
        "detail": None,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    diag_digest = "sha256:" + hashlib.sha256(
        json.dumps(diag_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with UnitOfWork(hub.worker.normal) as uow:
        uow.connection.execute(update(dev_operations).where(
            dev_operations.c.operation_id == prep.operation_id,
        ).values(
            operation_state="failed",
            observation_json=diag_payload,
            observation_digest=diag_digest,
            closed_at=datetime.now(UTC),
        ))
        run_row = uow.connection.execute(select(agent_runs).where(
            agent_runs.c.run_id == from_run_id,
        )).mappings().one()
        start_req = RuntimeStartRequest.model_validate(run_row["start_json"])
        serialized = _result_in_uow(
            uow, run_row["source_command_id"], start_req, prep.operation_id, run=run_row,
        )

    assert serialized is not None
    assert serialized["state"] == "registered"
    assert serialized["registration"]["state"] == "failed"
    assert serialized["registration"]["observation"] is None
    assert serialized["registration"]["error_code"] == "resource_channel_request_rejected"
    assert serialized["registration"]["phase"] == "resource_admission"

    # 核对 pending / running / failed / unknown / succeeded 五种状态均有清晰中文摘要
    for state, expected_fragment in (
        ("pending", "等待执行器"),
        ("running", "正在执行"),
        ("failed", "失败"),
        ("unknown", "结果待核对"),
        ("succeeded", "已完成"),
    ):
        pres = format_development_operation_presentation(
            action="prepare",
            profile_revision="container-dev-r1",
            operation_state=state,
            failure_code="resource_channel_request_rejected" if state in {"failed", "unknown"} else None,
            diagnostic={"phase": "resource_admission"} if state in {"failed", "unknown"} else None,
        )
        assert expected_fragment in (pres["summary"] or ""), (state, pres)
        assert pres["phase"] and pres["phase_label"]
    print("场景 3 通过：observation=None 失败记录安全序列化不抛 AttributeError，各状态摘要与阶段完整。", flush=True)


def run_all() -> None:
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + "b" * 32,
        instance_revision="2" * 32,
        purpose="workspace",
    )
    backing_bytes = 8 * 1024**3
    with TemporaryDirectory(prefix="ch-preflight-dev-env-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub, ExitStack() as stack:
            admin = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
            stack.callback(admin.dispose)
            dev_runner = _register_dev_pool(admin, storage_ref)
            with UnitOfWork(admin) as uow:
                from modules.execution.registry import read_runner

                storage_runner = read_runner(uow, "storage-runner-1")
            fake_dev_host = _FakeDevelopmentResourceHost(dev_runner)
            fake_storage_host = _FakeDevelopmentResourceHost(storage_runner)

            with task_project(hub) as body, engineering(hub) as worker:
                dev_actor = _create_developer_actor(admin, hub, PROJECT, "dev-preflight-tester")
                worker.registry.registration = EngineeringRegistration(
                    schema_revision=ENGINEERING_REGISTRATION_SCHEMA,
                    storage=storage_ref,
                    resource_runner_id=dev_runner.executor_instance_id,
                    storage_runner_id=storage_runner.executor_instance_id,
                    storage_owner_reservation_id=dev_runner.storage_owner_reservation_id,
                )

                def _dispatcher_for(registration):
                    if registration.executor_instance_id == dev_runner.executor_instance_id:
                        return ResourceDispatcher(worker.resources.application, fake_dev_host)
                    assert registration.executor_instance_id == storage_runner.executor_instance_id
                    return ResourceDispatcher(worker.resources.application, fake_storage_host)

                with (
                    patch.object(worker.resources, "_dispatcher", side_effect=_dispatcher_for),
                    patch.object(
                        worker.resources,
                        "admitted",
                        side_effect=lambda: _fake_admitted_storage(Path(root), backing_bytes),
                    ),
                ):
                    _check_scenario_1_unstarted_storage_owner_fails_and_wakes_agent(
                        hub, worker, hub.actor, dev_actor, dev_runner, fake_dev_host, fake_storage_host, body, storage_ref,
                    )
                    _check_scenario_2_unconfirmed_start_marks_unknown_and_recovers(
                        hub, worker, hub.actor, dev_actor, dev_runner, fake_dev_host, body, storage_ref,
                    )
                    _check_scenario_3_none_observation_guard_and_presentations(
                        hub, worker, hub.actor, dev_actor, body, storage_ref,
                    )


if __name__ == "__main__":
    run_all()
