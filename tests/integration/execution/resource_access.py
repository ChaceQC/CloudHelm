"""在临时 PostgreSQL 中核对预留权限、任务关联和首次申请工作盘失败时的回滚。"""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from importlib import import_module
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest import TestCase

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.runner_gateway.application import ResourceApplication
from modules.execution.dispatch import ResourceDispatcher
from modules.execution.operation_index import read_operation, register_operation
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.execution.tables import live_in_pool, resource_reservations
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import audit_records, device_sessions
from modules.orchestration.deployment_adoption import create_project_task
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    ExecutorReceipt,
    ReserveResourcesRequest,
    RunnerRegistration,
    STORAGE_BACKEND,
    canonical_digest,
    storage_operation_id,
)
from packages.contracts.execution.resources import ResourceVector, vector_sum
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.identity.sessions import CreateUserRequest
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.runner import configuration, request
from tests.fixtures.hub import isolated_hub, services


def register_host(uow, entry, *, preview=False):
    dev = import_module("services.dev-runner.resource_development")
    storage = import_module("services.dev-runner.resource_storage")
    ref = DevelopmentStorageRef(storage_id="dev-storage-" + "1" * 32, instance_revision="2" * 32, purpose="workspace")
    shared = dict(protocol_revision=LIFECYCLE_PROTOCOL, physical_host_id=entry.runner.physical_host_id,
        host_resource_pool_id="shared", hub_incarnation="hub", resource_generation=1, cpu_period_us=100000,
        storage=ref, capability_evidence_ref="evidence")
    backing = RunnerRegistration(**shared, executor_instance_id="disk", backend=STORAGE_BACKEND,
        maximum=ResourceVector(disk_bytes=8 * 1024**3), recipe_digest=storage.storage_recipe(ref))
    process = RunnerRegistration(**shared, executor_instance_id="dev", backend=DEVELOPMENT_BACKEND,
        storage_owner_reservation_id="owner", maximum=dev.PREVIEW_ENVELOPE if preview else dev.ENVELOPE,
        recipe_digest=dev.development_recipe(ref, "owner"))
    # 进程和工作盘刚好用完磁盘配额。先申请的临时盘只占 4 MiB，也会使第二笔申请失败。
    limit = vector_sum((backing.maximum, process.maximum, entry.runner.maximum.model_copy(update={"disk_bytes": 0})))
    pool = entry.pool.pool.model_copy(update={"executor_instance_ids": ("one", "dev", "disk"),
        "configured_budget": limit, "measured_allocatable_capacity": limit})
    register_pool_in_uow(uow, entry.pool.model_copy(update={"pool": pool}))
    for runner in (entry.runner, process, backing):
        register_runner_in_uow(uow, runner)
    return process, backing


def check_disk(hub, process, backing, runner, pending, expiry):
    worker = import_module("services.hub-worker.engineering_resources")
    service = worker.EngineeringResources(hub.worker.normal, hub.worker.control, None)

    def reserve(key):
        return service._reserve(process, backing, key, process.maximum, expiry, ("workspace",), backing.maximum.disk_bytes)[1]

    def close_unstarted(assigned, allocation):
        dispatcher = ResourceDispatcher(service.application, SimpleNamespace(registration=assigned))
        receipt = ExecutorReceipt(identity=allocation.identity, request_digest=allocation.creation_request_digest,
            sequence=1, state="closed_unstarted", disk_reclaimed=True)
        assert dispatcher.reconcile(allocation.identity.reservation_id, receipt=receipt).state == "released"

    with TestCase().assertRaisesRegex(ValueError, "shared_host_capacity_exceeded"):
        reserve("sandbox")
    disk_op = storage_operation_id(process.storage_owner_reservation_id)
    with hub.worker.control.connect() as db:
        assert read_operation(db, disk_op) is None
        assert list(db.scalars(select(resource_reservations.c.reservation_id))) == [pending.identity.reservation_id]
    close_unstarted(runner, service._existing(pending.identity.reservation_id)[1])
    allocation = reserve("sandbox")
    identity = allocation.identity
    assert len({identity.operation_id, identity.reservation_id, identity.resource_group_id}) == 3
    service.application.check_start(identity.reservation_id)
    _, owner = service._existing(process.storage_owner_reservation_id)
    assert owner.identity.operation_id == disk_op
    close_unstarted(process, allocation)
    # 新操作复用工作盘，不得再扣一次工作盘容量。
    reused = reserve("reuse")
    assert service._existing(process.storage_owner_reservation_id)[1] == owner
    close_unstarted(process, reused)
    close_unstarted(backing, owner)
    with TestCase().assertRaisesRegex(ValueError, "engineering_backing_ownership_unconfirmed"):
        reserve("retired")
    with hub.worker.control.connect() as db:
        assert db.scalar(select(resource_reservations.c.operation_id).where(live_in_pool("shared"))) is None
    print("工作盘空间不足时整组回滚。临时盘回收后重试成功，工作盘只计一次。")


def main():
    with isolated_hub() as source, services(*source) as hub, ExitStack() as cleanup:
        with task_project(hub) as body:
            task = create_project_task(hub.agents, hub.actor, PROJECT, body, "resource-access").task
        fixture, _ = source
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        cleanup.callback(admin.dispose)
        IdentityMaintenance(admin).create_user(CreateUserRequest(user_id="outsider", display_name="项目外用户"))
        entry = configuration().registrations[0]
        expiry = datetime.now(UTC) + timedelta(minutes=10)
        resources = request("pending", SimpleNamespace(registration=entry.runner))
        operation_id = resources.identity.operation_id
        digest = canonical_digest({"command": task.command_id, "operation": operation_id})
        headers = {}
        with UnitOfWork(admin) as uow:
            process, backing = register_host(uow, entry)
            for key in (operation_id, "sandbox", "reuse", "retired"):
                register_operation(uow.connection, project_id=PROJECT, operation_id=key, kind="sandbox",
                    owner_kind="task", owner_id=task.task_id, task_id=task.task_id, command_id=task.command_id,
                    request_digest=canonical_digest({"command": task.command_id, "operation": key}), record_id=key,
                    authorization_action="operation.request", input_version=str(task.input_validity_revision),
                    control_revision=task.control_revision)
            # 临时 HTTP 会话只在内存中生成凭据，数据库仅保存摘要。
            for user in ("owner", "outsider"):
                token = SecretStr(TOKEN_PREFIX + token_urlsafe(32))
                uow.connection.execute(insert(device_sessions).values(
                    session_id="resources-" + user, user_id=user,
                    token_digest=_token_digest(token), expires_at=expiry))
                headers[user] = {"Authorization": "Bearer " + token.get_secret_value()}

        app = FastAPI()
        app.include_router(import_module("services.hub-api.routes_resources").router)
        import_module("services.hub-api.errors").install_error_handlers(app)
        app.state.runtime = SimpleNamespace(
            pools=hub.api, resources=ResourceApplication(hub.api.normal, hub.api.control))
        api = cleanup.enter_context(TestClient(app))
        path = f"/api/tasks/{task.task_id}/resource-reservations"
        operation = f"/api/operations/{operation_id}/resource-reservations"
        body = ReserveResourcesRequest(operation_request_digest=digest, expires_at_utc=expiry, resources=resources)
        submitted = dict(headers=headers["owner"] | {"Idempotency-Key": "reserve"}, json=body.model_dump(mode="json"))
        reserved = api.post(operation, **submitted)
        assert reserved.status_code == 202, reserved.status_code
        assert api.post(operation, **submitted).json() == reserved.json()
        assert api.get(operation, headers=headers["owner"]).json() == reserved.json()["allocation"]
        listed = api.get(path, headers=headers["owner"])
        assert listed.status_code == 200, listed.status_code
        row, = listed.json()
        assert row["allocation"] == reserved.json()["allocation"] and row["allocation"]["state"] == "reserved"
        assert row["backend"] == entry.runner.backend and row["reserved_at"]
        assert row["receipt_sequence"] == 0 and row["receipt_state"] is None
        assert row["disk_reclaimed"] is None and row["disk_remaining_bytes"] is None

        denied = api.get(path, headers=headers["outsider"])
        assert denied.status_code == 403 and denied.json()["code"] == "permission_denied", denied.status_code
        with admin.connect() as db:
            audit = audit_records.c
            denial = db.execute(select(audit.action, audit.reason_code).where(
                audit.subject_id == "outsider", audit.outcome == "denied")).one()
            assert denial == ("resource.read", "permission_denied")
        check_disk(hub, process, backing, entry.runner, resources, expiry)
    print("项目负责人可查到 1 笔未上报的资源预留，项目外用户收到 403，拒绝记录已写入审计表。")


if __name__ == "__main__":
    main()
