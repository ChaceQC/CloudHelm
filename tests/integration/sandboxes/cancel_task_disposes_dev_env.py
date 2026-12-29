"""验证任务取消时自动停止销毁托管开发环境、核对 ResourceHost 回执并释放资源预留。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import hashlib
from importlib import import_module
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.agent_runtime.operation_tables import agent_operation_waits
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.application import TaskApplication
from modules.execution.commands import reserve_in_uow
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import read_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.reservations import engineering_storage_reservation_id
from modules.execution.resource_envelopes import ENVELOPE
from modules.execution.tables import resource_reservations
from modules.identity.actors import _authenticated_actor, actor_for_command
from modules.identity.bootstrap import IdentityMaintenance
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.commands import ProjectApplication
from modules.projects.queries import get_project
from modules.sandboxes.development_application import WorkspaceDevelopmentApplication
from modules.sandboxes.development_receipts import register_trusted_controller_type
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
    workspace_development_environments as dev_environments,
)
from modules.tasks.records import reference_key
from modules.tasks.tables import task_wait_conditions
from modules.tasks.wait_conditions import open_wait
from packages.contracts.agent.sessions import StartTaskAgentRequest
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    STORAGE_BACKEND,
    ExecutorReceipt,
    PoolRegistration,
    ReserveResourcesRequest,
    RunnerRegistration,
    canonical_digest,
    engineering_group_id,
    resource_request_digest,
)
from packages.contracts.execution.resources import (
    AllocationIdentity,
    HostResourcePool,
    ResourceAllocation,
    ResourceRequest,
    ResourceVector,
)
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
)
from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentEnvironmentSpec,
    WorkspaceDevelopmentRunnerIdentity,
    WorkspaceDevelopmentRuntimeFact,
    workspace_development_operation_digest,
)
from packages.contracts.sandboxes.development_requests import PrepareWorkspaceDevelopmentRequest
from packages.contracts.tasks.requests import (
    CancelTaskRequest,
    DeleteTaskRequest,
    ReconcileTaskRequest,
)
from packages.contracts.workspaces.requests import (
    CreateWorkspaceRequest,
    MaterializeWorkspaceRequest,
)
from tests.fixtures.hub import guard, isolated_hub, services
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.workspace import engineering, execute, status, workspace_guard

CHECK = TestCase()
_DEV_BOUNDARY = import_module("services.dev-runner.resource_development")
_STORAGE_BOUNDARY = import_module("services.dev-runner.resource_storage")
_RESOURCE_LEDGER = import_module("services.dev-runner.resource_ledger")


class _StubReadyController:
    """用于将已受理的 prepare 操作登记为 ready 的受控观测适配器。"""

    def __init__(self, observations: dict[str, WorkspaceDevelopmentEnvironmentObservation]):
        self._observations = observations

    def query(self, operation_id: str) -> WorkspaceDevelopmentEnvironmentObservation:
        return self._observations[operation_id]


register_trusted_controller_type(_StubReadyController)


class _FakeDevelopmentResourceHost:
    """模拟严格遵守回执序列号、停止核对与磁盘回收协议的本地 ResourceHost。"""

    def __init__(self, registration: RunnerRegistration):
        self.registration = registration
        self.records: dict[str, tuple[ResourceRequest, ExecutorReceipt]] = {}
        self.calls: list[tuple[str, str]] = []
        self.unreachable = False
        self.stop_mode = "ok"

    def _check_reachable(self) -> None:
        if self.unreachable:
            raise OSError("resource_channel_response_unavailable")

    def accept(self, request: ResourceRequest, *, backend: str) -> ExecutorReceipt:
        self.calls.append(("accept", request.identity.reservation_id))
        self._check_reachable()
        if backend != self.registration.backend:
            raise ValueError("resource_channel_backend_mismatch")
        key = request.identity.reservation_id
        if key in self.records:
            return self.records[key][1]
        receipt = ExecutorReceipt(
            identity=request.identity,
            request_digest=request.request_digest,
            sequence=1,
            state="accepted",
        )
        self.records[key] = (request, receipt)
        return receipt

    def start(self, reservation_id: str, check_current_start) -> ExecutorReceipt:
        self.calls.append(("start", reservation_id))
        self._check_reachable()
        request, previous = self.records[reservation_id]
        check_current_start()
        binding = "resource-" + hashlib.sha256(reservation_id.encode("utf-8")).hexdigest()[:32]
        receipt = ExecutorReceipt(
            identity=request.identity,
            request_digest=request.request_digest,
            sequence=previous.sequence + 1,
            state="running",
            process_binding=binding,
            evidence={"daemon_pid": 4242, "docker_content_bounded": True},
        )
        self.records[reservation_id] = (request, receipt)
        return receipt

    def query(self, reservation_id: str) -> ExecutorReceipt | None:
        self.calls.append(("query", reservation_id))
        self._check_reachable()
        stored = self.records.get(reservation_id)
        return None if stored is None else stored[1]

    def stop(self, reservation_id: str) -> ExecutorReceipt:
        self.calls.append(("stop", reservation_id))
        self._check_reachable()
        request, previous = self.records[reservation_id]
        if previous.state == "accepted":
            receipt = ExecutorReceipt(
                identity=request.identity,
                request_digest=request.request_digest,
                sequence=previous.sequence + 1,
                state="closed_unstarted",
                disk_reclaimed=True,
                evidence={"closed_before_start": True},
            )
            self.records[reservation_id] = (request, receipt)
            return receipt
        if previous.state in {"closed_unstarted", "stopped"} and previous.disk_reclaimed:
            return previous
        if self.stop_mode == "unknown":
            receipt = ExecutorReceipt(
                identity=request.identity,
                request_digest=request.request_digest,
                sequence=previous.sequence + 1,
                state="unknown",
                process_binding=previous.process_binding,
                disk_reclaimed=False,
                evidence={"stop_unconfirmed": True},
            )
            self.records[reservation_id] = (request, receipt)
            return receipt
        if self.stop_mode == "disk_pending":
            receipt = ExecutorReceipt(
                protocol_revision=LIFECYCLE_PROTOCOL,
                identity=request.identity,
                request_digest=request.request_digest,
                sequence=previous.sequence + 1,
                state="stopped",
                process_binding=previous.process_binding,
                disk_reclaimed=False,
                disk_remaining_bytes=4096,
                evidence={"process_group_removed": True, "runtime_tmpfs_reclaimed": False},
            )
            self.records[reservation_id] = (request, receipt)
            return receipt
        receipt = ExecutorReceipt(
            protocol_revision=LIFECYCLE_PROTOCOL,
            identity=request.identity,
            request_digest=request.request_digest,
            sequence=previous.sequence + 1,
            state="stopped",
            process_binding=previous.process_binding,
            disk_reclaimed=True,
            disk_remaining_bytes=0,
            evidence={
                "process_group_removed": True,
                "runtime_tmpfs_reclaimed": True,
                "backing_owner_retained": True,
            },
        )
        self.records[reservation_id] = (request, receipt)
        return receipt


def _register_dev_pool(admin_engine, storage_ref: DevelopmentStorageRef):
    """注册仅可容纳 1 个开发容器槽位的共享资源池，便于精确验证配额占用与释放。"""
    owner_res_id = "engineering-storage-" + hashlib.sha256(storage_ref.storage_id.encode("utf-8")).hexdigest()[:24]
    pool_capacity = ENVELOPE.model_copy(update={"disk_bytes": 16 * 1024**3})
    pool = HostResourcePool(
        host_resource_pool_id="dev-cancel-pool",
        physical_host_id=_RESOURCE_LEDGER.observed_host_id(),
        executor_instance_ids=("dev-runner-1", "storage-runner-1"),
        capacity_revision=1,
        configured_budget=pool_capacity,
        measured_allocatable_capacity=pool_capacity,
        unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref="host-ev",
        capacity_evidence_ref="cap-ev",
        group_limits_evidence_ref="lim-ev",
    )
    pool_reg = PoolRegistration(pool=pool, hub_incarnation="hub-dev-cancel", resource_generation=1)
    dev_runner = RunnerRegistration(
        protocol_revision=LIFECYCLE_PROTOCOL,
        executor_instance_id="dev-runner-1",
        physical_host_id=pool.physical_host_id,
        host_resource_pool_id=pool.host_resource_pool_id,
        hub_incarnation=pool_reg.hub_incarnation,
        resource_generation=pool_reg.resource_generation,
        backend=DEVELOPMENT_BACKEND,
        maximum=pool_capacity,
        cpu_period_us=100000,
        capability_evidence_ref="dev-cap",
        recipe_digest=_DEV_BOUNDARY.development_recipe(storage_ref, owner_res_id),
        storage=storage_ref,
        storage_owner_reservation_id=owner_res_id,
    )
    storage_runner = RunnerRegistration(
        protocol_revision=LIFECYCLE_PROTOCOL,
        executor_instance_id="storage-runner-1",
        physical_host_id=pool.physical_host_id,
        host_resource_pool_id=pool.host_resource_pool_id,
        hub_incarnation=pool_reg.hub_incarnation,
        resource_generation=pool_reg.resource_generation,
        backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=16 * 1024**3),
        cpu_period_us=100000,
        capability_evidence_ref="storage-cap",
        recipe_digest=_STORAGE_BOUNDARY.storage_recipe(storage_ref),
        storage=storage_ref,
    )
    with UnitOfWork(admin_engine) as uow:
        register_pool_in_uow(uow, pool_reg)
        register_runner_in_uow(uow, dev_runner)
        register_runner_in_uow(uow, storage_runner)
    return dev_runner


def _create_developer_actor(admin_engine, hub, project_id: str, user_id: str):
    maintenance = IdentityMaintenance(admin_engine)
    maintenance.create_user(CreateUserRequest(user_id=user_id, display_name="测试开发者"))
    session = maintenance.issue_session(IssueSessionRequest(
        user_id=user_id,
        credential_file=str(hub.directory / f"{user_id}-session"),
    ))
    with UnitOfWork(hub.api.normal) as uow:
        project = get_project(uow, hub.actor, project_id)
    granted = ProjectApplication(hub.api.normal).grant_role(
        hub.actor,
        project_id,
        GrantProjectRoleRequest(
            expected_project_revision=project.revision,
            expected_permission_revision=project.permission_revision,
            user_id=user_id,
            role="developer",
            actions=(
                "resource.read",
                "task.command",
                "task.cancel",
                "workspace.write",
                "candidate.submit",
                "operation.request",
                "operation.query",
                "operation.stop",
                "operation.reconcile",
                "fact.archive",
            ),
        ),
        idempotency_key=f"grant-{user_id}",
    )
    assert granted.status_code == 200, granted.body
    return _authenticated_actor(user_id, session.session_id, 1)


def _create_workspace_for_task(hub, worker, owner_actor, dev_actor, body, tag: str):
    with UnitOfWork(hub.api.control) as uow:
        project = get_project(uow, owner_actor, PROJECT)
    req_body = body.model_copy(update={"expected_project_revision": project.revision})
    created = create_project_task(hub.agents, owner_actor, PROJECT, req_body, f"task-{tag}")
    task_id = created.task.task_id
    inputs = created.input_set_ref
    init_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    assert init_tasks.run_initial(created.task.command_id).outcome == "ready"
    task_view = hub.tasks.query(dev_actor, task_id)
    ws_created = hub.spaces.create(
        dev_actor,
        task_id,
        CreateWorkspaceRequest(**guard(task_view), input_set_ref=inputs),
        idempotency_key=f"ws-create-{tag}",
    )
    assert ws_created.status_code == 201, ws_created.body
    binding = ws_created.body.binding
    mat_req = MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs))
    execute(hub, worker, hub.spaces.materialize(dev_actor, binding.workspace_id, mat_req, idempotency_key=f"ws-mat-{tag}"))
    ws_stat = status(hub, binding.workspace_id)
    return task_id, inputs, ws_stat.binding, ws_stat.current_manifest_digest


def _make_dev_app(hub, storage_ref: DevelopmentStorageRef, manifest_digest: str, *, observations=None):
    def _spec_resolver(*, binding, request, command_id, environment_id, current_environment):
        del request, command_id, current_environment
        return WorkspaceDevelopmentEnvironmentSpec(
            environment_id=environment_id,
            binding=binding,
            storage_ref=storage_ref,
            profile_revision="container-dev-r1",
            source_manifest_digest=manifest_digest,
            services=("app",),
            dev_image="python:3.12-slim",
        )

    runtime_for = (lambda _op_id: _StubReadyController(observations)) if observations is not None else None
    return WorkspaceDevelopmentApplication(
        hub.api.normal,
        hub.api.control,
        prepared_spec_for=_spec_resolver,
        runtime_for=runtime_for,
    )


def _accept_prepare(hub, actor, task_id: str, binding, manifest_digest: str, storage_ref: DevelopmentStorageRef, tag: str):
    dev_app = _make_dev_app(hub, storage_ref, manifest_digest)
    t_view = hub.tasks.query(actor, task_id)
    accepted = dev_app.prepare(
        actor,
        binding.workspace_id,
        PrepareWorkspaceDevelopmentRequest(
            expected_version=t_view.version,
            expected_control_revision=t_view.control_revision,
        ),
        f"prep-{tag}",
    )
    assert accepted.status_code == 202 and accepted.body.outcome == "accepted", accepted.body
    return accepted.body


def _reserve_dev_env(hub, actor, dev_runner: RunnerRegistration, prepare_op_id: str, req_digest: str, workspace_id: str):
    res_id = engineering_storage_reservation_id(prepare_op_id, dev_runner.storage)
    identity = AllocationIdentity(
        reservation_id=res_id,
        operation_id=prepare_op_id,
        resource_group_id=engineering_group_id(prepare_op_id),
        resource_group_digest=dev_runner.recipe_digest,
        host_resource_pool_id=dev_runner.host_resource_pool_id,
        executor_instance_id=dev_runner.executor_instance_id,
        hub_incarnation=dev_runner.hub_incarnation,
        resource_generation=dev_runner.resource_generation,
        cpu_period_us=dev_runner.cpu_period_us,
        conflict_keys=(f"workspace-dev-{workspace_id}",),
    )
    resource = ResourceRequest(
        identity=identity,
        request_digest="sha256:" + "0" * 64,
        request_vector=ENVELOPE,
        accounted_vector=ENVELOPE,
        hard_limits=ENVELOPE,
    )
    resource = resource.model_copy(update={"request_digest": resource_request_digest(resource)})
    req = ReserveResourcesRequest(
        protocol_revision=LIFECYCLE_PROTOCOL,
        operation_request_digest=req_digest,
        expires_at_utc=datetime.now(UTC) + timedelta(hours=2),
        resources=resource,
        backend=DEVELOPMENT_BACKEND,
    )
    with UnitOfWork(hub.worker.normal) as uow:
        operation = read_operation(uow.connection, prepare_op_id)
        assert operation is not None
        recorded_actor = actor_for_command(uow, operation["command_id"])
        return reserve_in_uow(uow, recorded_actor, req, idempotency_key=res_id).allocation


def _activate_ready_dev_env(
    hub,
    worker,
    actor,
    dev_runner: RunnerRegistration,
    fake_host: _FakeDevelopmentResourceHost,
    accepted,
    binding,
    manifest_digest: str,
    storage_ref: DevelopmentStorageRef,
):
    allocation = _reserve_dev_env(
        hub, actor, dev_runner, accepted.operation_id, accepted.request_digest, binding.workspace_id,
    )
    res_id = allocation.identity.reservation_id
    dispatcher = ResourceDispatcher(worker.resources.application, fake_host)
    assert dispatcher.deliver(res_id).state == "reserved"
    assert dispatcher.start(res_id).state == "active"

    obs_id = uuid4().hex
    runner_id = WorkspaceDevelopmentRunnerIdentity(
        runner_id=dev_runner.executor_instance_id,
        runner_generation=dev_runner.resource_generation,
        observation_id=obs_id,
        observation_digest=canonical_digest({"obs": obs_id, "op": accepted.operation_id}),
        observed_at=datetime.now(UTC),
    )
    ready_obs = WorkspaceDevelopmentEnvironmentObservation(
        environment_id=accepted.environment_id,
        operation_id=accepted.operation_id,
        request_digest=accepted.request_digest,
        profile_revision="container-dev-r1",
        binding=binding,
        storage_ref=storage_ref,
        source_manifest_digest=manifest_digest,
        services=("app",),
        dev_image="python:3.12-slim",
        state="ready",
        runtime_fact=WorkspaceDevelopmentRuntimeFact(
            status="running",
            process_id="pid-dev-1001",
            runner=runner_id,
            binding=binding,
            source_manifest_digest=manifest_digest,
        ),
    )
    observations = {accepted.operation_id: ready_obs}
    dev_worker_app = WorkspaceDevelopmentApplication(
        hub.worker.normal,
        hub.worker.control,
        runtime_for=lambda _op_id: _StubReadyController(observations),
    )
    assert dev_worker_app.register_observation(accepted.operation_id).state == "ready"
    return res_id


def _reservation_state(hub, reservation_id: str) -> tuple[ResourceAllocation, ExecutorReceipt | None]:
    with hub.worker.control.connect() as db:
        row = db.execute(select(
            resource_reservations.c.allocation_json,
            resource_reservations.c.receipt_json,
        ).where(resource_reservations.c.reservation_id == reservation_id)).mappings().one()
    alloc = ResourceAllocation.model_validate(row["allocation_json"])
    receipt = None if row["receipt_json"] is None else ExecutorReceipt.model_validate(row["receipt_json"])
    return alloc, receipt


def _env_and_op_state(hub, environment_id: str, operation_id: str):
    with hub.worker.control.connect() as db:
        env_row = db.execute(select(dev_environments).where(
            dev_environments.c.environment_id == environment_id,
        )).mappings().one()
        op_row = db.execute(select(dev_operations).where(
            dev_operations.c.operation_id == operation_id,
        )).mappings().one()
    return env_row, op_row


def _check_scenario_1_ready_dev_env(hub, worker, owner_actor, dev_actor, dev_runner, fake_host, body, storage_ref):
    """场景 1：任务持有运行中的 ready 开发环境与 active/running 资源预留，取消任务后自动停止销毁并释放配额。"""
    task_id, _, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s1",
    )
    accepted = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "s1")
    res_id = _activate_ready_dev_env(
        hub, worker, dev_actor, dev_runner, fake_host, accepted, binding, manifest_digest, storage_ref,
    )

    # 确认槽位已被占满：此时新建同池任务申请预留会被拒绝。
    contender_task, _, contender_binding, contender_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s1-contender",
    )
    contender_prep = _accept_prepare(
        hub, dev_actor, contender_task, contender_binding, contender_digest, storage_ref, "s1-contender",
    )
    with CHECK.assertRaisesRegex(ValueError, "shared_host_capacity_exceeded"):
        _reserve_dev_env(
            hub, dev_actor, dev_runner, contender_prep.operation_id,
            contender_prep.request_digest, contender_binding.workspace_id,
        )

    # 项目负责人（无 workspace.write 角色，仅具备 owner 的 task.cancel / operation.stop）发起取消。
    before_view = hub.tasks.query(owner_actor, task_id)
    cancelled = hub.tasks.cancel(
        owner_actor,
        task_id,
        CancelTaskRequest(
            expected_version=before_view.version,
            expected_control_revision=before_view.control_revision,
            cancel_reason="user_cancelled_ready_dev_env",
        ),
        idempotency_key="cancel-s1",
    )
    assert cancelled.status_code == 202, cancelled.body

    worker_tasks = TaskApplication(
        hub.worker.normal, hub.worker.control, hub.client,
        build_control=worker, development_control=worker,
    )
    fake_host.calls.clear()
    outcome = worker_tasks.run_control(cancelled.body.command_id)
    assert outcome.outcome == "cancelled" and outcome.state == "cancelled", outcome
    assert ("query", res_id) in fake_host.calls and ("stop", res_id) in fake_host.calls, fake_host.calls

    alloc, receipt = _reservation_state(hub, res_id)
    assert alloc.state == "released", alloc
    assert alloc.hard_limits == ResourceVector() and alloc.accounted_vector == ResourceVector(), alloc
    assert receipt is not None and receipt.state == "stopped" and receipt.disk_reclaimed is True, receipt

    env_row, _ = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_row["state"] == "disposed", env_row["state"]
    assert env_row["stop_fact_json"]["outcome"] == "confirmed_stopped"
    assert env_row["runtime_fact_json"]["status"] == "stopped"

    after_view = hub.tasks.query(owner_actor, task_id)
    assert after_view.state == "cancelled" and not after_view.blockers

    # 释放后同池槽位立即可重新预留，且已取消任务可以正常删除。
    reused = _reserve_dev_env(
        hub, dev_actor, dev_runner, contender_prep.operation_id,
        contender_prep.request_digest, contender_binding.workspace_id,
    )
    assert reused.state == "reserved"
    # 清理竞争任务，避免影响后续场景槽位测试。
    c_view = hub.tasks.query(owner_actor, contender_task)
    c_cancel = hub.tasks.cancel(
        owner_actor, contender_task,
        CancelTaskRequest(
            expected_version=c_view.version,
            expected_control_revision=c_view.control_revision,
            cancel_reason="cleanup_contender",
        ),
        idempotency_key="cancel-s1-contender",
    )
    assert worker_tasks.run_control(c_cancel.body.command_id).outcome == "cancelled"
    c_alloc, c_receipt = _reservation_state(hub, reused.identity.reservation_id)
    assert c_alloc.state == "released" and c_receipt.state == "closed_unstarted"
    c_env, c_op = _env_and_op_state(hub, contender_prep.environment_id, contender_prep.operation_id)
    assert c_env["state"] == "disposed" and c_op["operation_state"] == "failed"

    deleted = hub.tasks.delete(
        owner_actor,
        task_id,
        DeleteTaskRequest(**guard(after_view)),
        idempotency_key="delete-s1",
    )
    assert deleted.status_code == 200 and deleted.body.outcome == "deleted", deleted.body
    print("场景 1 通过：ready 开发环境取消后经 ResourceHost 停止销毁、释放配额槽并收敛为 cancelled。", flush=True)


def _attach_waiting_condition(hub, actor, task_id: str, inputs, operation_id: str, tag: str) -> str:
    task_view = hub.tasks.query(actor, task_id)
    item = task_view.work_items[0]
    code, run = hub.agents.start(
        actor,
        task_id,
        StartTaskAgentRequest(**guard(task_view), work_item_id=item.work_item_id),
        idempotency_key=f"agent-run-{tag}",
    )
    assert code == 202, run
    wait_id = f"agent-wait-{tag}-" + uuid4().hex[:16]
    with UnitOfWork(hub.worker.normal) as uow:
        open_wait(uow.connection, task_id, wait_id, reference_key(PROJECT, inputs))
        uow.connection.execute(insert(agent_operation_waits).values(
            wait_condition_id=wait_id,
            session_id=run.session_id,
            from_run_id=run.run_id,
            tool_call_id=f"call-{tag}",
            operation_id=operation_id,
            control_revision=task_view.control_revision,
            input_validity_revision=task_view.input_validity_revision,
        ))
    return wait_id


def _check_scenario_2_pending_unstarted_and_stuck(hub, worker, owner_actor, dev_actor, body, storage_ref):
    """场景 2：未启动的 preparing/pending 操作直接取消收敛，以及历史卡住任务经 reconcile_task 平滑收敛。"""
    worker_tasks = TaskApplication(
        hub.worker.normal, hub.worker.control, hub.client,
        build_control=worker, development_control=worker,
    )

    # 子场景 2A：直接取消未启动的 preparing/pending（带关联 agent_waits）。
    task_a, inputs_a, binding_a, digest_a = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s2a",
    )
    prep_a = _accept_prepare(hub, dev_actor, task_a, binding_a, digest_a, storage_ref, "s2a")
    wait_a = _attach_waiting_condition(hub, dev_actor, task_a, inputs_a, prep_a.operation_id, "s2a")
    view_a = hub.tasks.query(owner_actor, task_a)
    cancel_a = hub.tasks.cancel(
        owner_actor,
        task_a,
        CancelTaskRequest(
            expected_version=view_a.version,
            expected_control_revision=view_a.control_revision,
            cancel_reason="user_cancelled_pending_prepare",
        ),
        idempotency_key="cancel-s2a",
    )
    assert cancel_a.status_code == 202, cancel_a.body
    res_a = worker_tasks.run_control(cancel_a.body.command_id)
    assert res_a.outcome == "cancelled" and res_a.state == "cancelled", res_a

    env_a, op_a = _env_and_op_state(hub, prep_a.environment_id, prep_a.operation_id)
    assert env_a["state"] == "disposed", env_a["state"]
    assert op_a["operation_state"] == "failed", op_a["operation_state"]
    assert op_a["observation_json"]["failure_code"] == "task_cancelled_before_start"
    with hub.worker.control.connect() as db:
        wait_row = db.execute(select(
            task_wait_conditions.c.state,
            task_wait_conditions.c.resume_blocked_reason,
        ).where(task_wait_conditions.c.wait_condition_id == wait_a)).mappings().one()
        assert wait_row["state"] == "closed" and wait_row["resume_blocked_reason"] is None

    # 子场景 2B：复现历史卡住的「取消中」任务，随后通过 reconcile_task(purpose='cancellation') 平滑收敛。
    task_b, inputs_b, binding_b, digest_b = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s2b",
    )
    prep_b = _accept_prepare(hub, dev_actor, task_b, binding_b, digest_b, storage_ref, "s2b")
    view_b = hub.tasks.query(owner_actor, task_b)
    cancel_b = hub.tasks.cancel(
        owner_actor,
        task_b,
        CancelTaskRequest(
            expected_version=view_b.version,
            expected_control_revision=view_b.control_revision,
            cancel_reason="legacy_stuck_cancel",
        ),
        idempotency_key="cancel-s2b",
    )
    assert cancel_b.status_code == 202, cancel_b.body

    legacy_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    stuck = legacy_tasks.run_control(cancel_b.body.command_id)
    assert stuck.outcome == "blocked" and stuck.state == "active", stuck
    assert prep_b.operation_id in {b.object_id for b in stuck.blockers}, stuck.blockers

    # 模拟旧任务残留的未关闭 wait。
    wait_b = "agent-wait-stuck-" + uuid4().hex[:16]
    with UnitOfWork(hub.worker.normal) as uow:
        open_wait(uow.connection, task_b, wait_b, reference_key(PROJECT, inputs_b))

    stuck_view = hub.tasks.query(owner_actor, task_b)
    reconcile_b = hub.tasks.reconcile(
        owner_actor,
        task_b,
        ReconcileTaskRequest(
            expected_version=stuck_view.version,
            expected_control_revision=stuck_view.control_revision,
            purpose="cancellation",
        ),
        idempotency_key="reconcile-s2b",
    )
    assert reconcile_b.status_code == 202, reconcile_b.body
    settled = worker_tasks.run_control(reconcile_b.body.command_id)
    assert settled.outcome == "cancelled" and settled.state == "cancelled", settled

    env_b, op_b = _env_and_op_state(hub, prep_b.environment_id, prep_b.operation_id)
    assert env_b["state"] == "disposed" and op_b["operation_state"] == "failed"
    with hub.worker.control.connect() as db:
        assert db.scalar(select(task_wait_conditions.c.state).where(
            task_wait_conditions.c.wait_condition_id == wait_b,
        )) == "closed"
    print("场景 2 通过：未启动 preparing/pending 操作直接取消与历史卡住任务 reconcile 均平滑收敛为 cancelled。", flush=True)


def _check_scenario_3_host_unreachable_then_recovers(
    hub, worker, owner_actor, dev_actor, dev_runner, fake_host, body, storage_ref,
):
    """场景 3：ResourceHost 不可达或停止结果不明时保持阻塞不释放配额，恢复后重新核对收敛为 cancelled。"""
    task_id, _, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s3",
    )
    accepted = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "s3")
    res_id = _activate_ready_dev_env(
        hub, worker, dev_actor, dev_runner, fake_host, accepted, binding, manifest_digest, storage_ref,
    )
    contender_task, _, contender_binding, contender_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s3-contender",
    )
    contender_prep = _accept_prepare(
        hub, dev_actor, contender_task, contender_binding, contender_digest, storage_ref, "s3-contender",
    )

    worker_tasks = TaskApplication(
        hub.worker.normal, hub.worker.control, hub.client,
        build_control=worker, development_control=worker,
    )

    # 3A: ResourceHost 不可达 -> 保持 blocked，预留变为 orphaned 且配额不可被抢占，环境不提前 disposed。
    fake_host.unreachable = True
    t_view = hub.tasks.query(owner_actor, task_id)
    c1 = hub.tasks.cancel(
        owner_actor,
        task_id,
        CancelTaskRequest(
            expected_version=t_view.version,
            expected_control_revision=t_view.control_revision,
            cancel_reason="cancel_while_host_down",
        ),
        idempotency_key="cancel-s3",
    )
    assert c1.status_code == 202, c1.body
    r1 = worker_tasks.run_control(c1.body.command_id)
    assert r1.outcome == "blocked" and r1.state == "active", r1

    alloc_1, _ = _reservation_state(hub, res_id)
    assert alloc_1.state == "orphaned" and alloc_1.accounted_vector == ENVELOPE, alloc_1
    env_1, _ = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_1["state"] == "ready", env_1["state"]
    with CHECK.assertRaisesRegex(ValueError, "shared_host_capacity_exceeded"):
        _reserve_dev_env(
            hub, dev_actor, dev_runner, contender_prep.operation_id,
            contender_prep.request_digest, contender_binding.workspace_id,
        )

    # 3B: ResourceHost 恢复连通但停止结果不明（state='unknown'）-> 仍保持 blocked，预留为 orphaned 且配额不释放。
    fake_host.unreachable = False
    fake_host.stop_mode = "unknown"
    v2 = hub.tasks.query(owner_actor, task_id)
    c2 = hub.tasks.reconcile(
        owner_actor,
        task_id,
        ReconcileTaskRequest(
            expected_version=v2.version,
            expected_control_revision=v2.control_revision,
            purpose="cancellation",
        ),
        idempotency_key="reconcile-s3-unknown",
    )
    assert c2.status_code == 202, c2.body
    r2 = worker_tasks.run_control(c2.body.command_id)
    assert r2.outcome == "blocked" and r2.state == "active", r2
    alloc_2, receipt_2 = _reservation_state(hub, res_id)
    assert alloc_2.state == "orphaned" and alloc_2.accounted_vector == ENVELOPE, alloc_2
    assert receipt_2 is not None and receipt_2.state == "unknown", receipt_2
    env_2, _ = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_2["state"] == "ready", env_2["state"]

    # 3C: ResourceHost 返回进程已停但磁盘未回收（disk_reclaimed=False）-> 仍保持 blocked。
    fake_host.stop_mode = "disk_pending"
    v3 = hub.tasks.query(owner_actor, task_id)
    c3 = hub.tasks.reconcile(
        owner_actor,
        task_id,
        ReconcileTaskRequest(
            expected_version=v3.version,
            expected_control_revision=v3.control_revision,
            purpose="cancellation",
        ),
        idempotency_key="reconcile-s3-disk",
    )
    assert c3.status_code == 202, c3.body
    r3 = worker_tasks.run_control(c3.body.command_id)
    assert r3.outcome == "blocked" and r3.state == "active", r3
    alloc_3, receipt_3 = _reservation_state(hub, res_id)
    assert alloc_3.state == "releasing" and receipt_3.state == "stopped" and receipt_3.disk_reclaimed is False
    env_3, _ = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_3["state"] == "ready", env_3["state"]

    # 3D: ResourceHost 恢复正常并确认容器停止且磁盘回收 -> 重新核对后释放预留、销毁环境并收敛为 cancelled。
    fake_host.stop_mode = "ok"
    v4 = hub.tasks.query(owner_actor, task_id)
    c4 = hub.tasks.reconcile(
        owner_actor,
        task_id,
        ReconcileTaskRequest(
            expected_version=v4.version,
            expected_control_revision=v4.control_revision,
            purpose="cancellation",
        ),
        idempotency_key="reconcile-s3-ok",
    )
    assert c4.status_code == 202, c4.body
    r4 = worker_tasks.run_control(c4.body.command_id)
    assert r4.outcome == "cancelled" and r4.state == "cancelled", r4

    alloc_4, receipt_4 = _reservation_state(hub, res_id)
    assert alloc_4.state == "released" and alloc_4.accounted_vector == ResourceVector(), alloc_4
    assert receipt_4.state == "stopped" and receipt_4.disk_reclaimed is True, receipt_4
    env_4, _ = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_4["state"] == "disposed" and env_4["stop_fact_json"]["outcome"] == "confirmed_stopped"

    # 释放后竞争任务可以成功拿到槽位，再将其取消释放以便后续场景测试。
    reused = _reserve_dev_env(
        hub, dev_actor, dev_runner, contender_prep.operation_id,
        contender_prep.request_digest, contender_binding.workspace_id,
    )
    assert reused.state == "reserved"
    cv = hub.tasks.query(owner_actor, contender_task)
    cc = hub.tasks.cancel(
        owner_actor,
        contender_task,
        CancelTaskRequest(
            expected_version=cv.version,
            expected_control_revision=cv.control_revision,
            cancel_reason="cleanup_s3_contender",
        ),
        idempotency_key="cancel-s3-contender",
    )
    assert worker_tasks.run_control(cc.body.command_id).outcome == "cancelled"
    print("场景 3 通过：ResourceHost 失联与停止结果不明期间严格阻塞不放配额，恢复后核对收敛为 cancelled。", flush=True)


def _check_scenario_4_preparing_accepted_reservation(
    hub, worker, owner_actor, dev_actor, dev_runner, fake_host, body, storage_ref,
):
    """场景 4：preparing/pending 操作已预留并送达 accepted（尚未启动）时取消，经 ResourceHost 关停为 closed_unstarted 并收敛。"""
    task_id, _, binding, manifest_digest = _create_workspace_for_task(
        hub, worker, owner_actor, dev_actor, body, "s4",
    )
    accepted = _accept_prepare(hub, dev_actor, task_id, binding, manifest_digest, storage_ref, "s4")
    alloc = _reserve_dev_env(
        hub, dev_actor, dev_runner, accepted.operation_id, accepted.request_digest, binding.workspace_id,
    )
    res_id = alloc.identity.reservation_id
    dispatcher = ResourceDispatcher(worker.resources.application, fake_host)
    assert dispatcher.deliver(res_id).state == "reserved"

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
            cancel_reason="cancel_accepted_unstarted",
        ),
        idempotency_key="cancel-s4",
    )
    assert cancelled.status_code == 202, cancelled.body
    res = worker_tasks.run_control(cancelled.body.command_id)
    assert res.outcome == "cancelled" and res.state == "cancelled", res

    final_alloc, final_receipt = _reservation_state(hub, res_id)
    assert final_alloc.state == "released" and final_alloc.accounted_vector == ResourceVector()
    assert final_receipt is not None and final_receipt.state == "closed_unstarted" and final_receipt.disk_reclaimed
    env_row, op_row = _env_and_op_state(hub, accepted.environment_id, accepted.operation_id)
    assert env_row["state"] == "disposed" and op_row["operation_state"] == "failed"
    print("场景 4 通过：已送达未启动的 preparing 预留经 ResourceHost 关停为 closed_unstarted 并收敛为 cancelled。", flush=True)


def run_all() -> None:
    storage_ref = DevelopmentStorageRef(
        storage_id="dev-storage-" + "a" * 32,
        instance_revision="1" * 32,
        purpose="workspace",
    )
    with TemporaryDirectory(prefix="ch-cancel-dev-env-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub() as source, services(*source) as hub, ExitStack() as stack:
            admin = create_engine_from_settings(source[0].settings("migrator"), purpose="maintenance")
            stack.callback(admin.dispose)
            dev_runner = _register_dev_pool(admin, storage_ref)
            fake_host = _FakeDevelopmentResourceHost(dev_runner)

            with task_project(hub) as body, engineering(hub) as worker:
                dev_actor = _create_developer_actor(admin, hub, PROJECT, "dev-cancel-tester")

                def _dispatcher_for(registration):
                    assert registration.executor_instance_id == dev_runner.executor_instance_id
                    return ResourceDispatcher(worker.resources.application, fake_host)

                with patch.object(worker.resources, "_dispatcher", side_effect=_dispatcher_for):
                    _check_scenario_1_ready_dev_env(
                        hub, worker, hub.actor, dev_actor, dev_runner, fake_host, body, storage_ref,
                    )
                    _check_scenario_2_pending_unstarted_and_stuck(
                        hub, worker, hub.actor, dev_actor, body, storage_ref,
                    )
                    _check_scenario_3_host_unreachable_then_recovers(
                        hub, worker, hub.actor, dev_actor, dev_runner, fake_host, body, storage_ref,
                    )
                    _check_scenario_4_preparing_accepted_reservation(
                        hub, worker, hub.actor, dev_actor, dev_runner, fake_host, body, storage_ref,
                    )


if __name__ == "__main__":
    run_all()
