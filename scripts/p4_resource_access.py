"""用临时 PostgreSQL 检查任务资源查询在 Runner 上报前的结果和项目权限。"""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from importlib import import_module
from secrets import token_urlsafe
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import insert, select

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.execution.application import ResourceApplication
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.identity.authentication import TOKEN_PREFIX, _token_digest
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import audit_records, device_sessions
from packages.contracts.p1.identity_requests import CreateUserRequest
from packages.contracts.p1.resource_protocol import ReserveResourcesRequest
from scripts.p4_runner_check import configuration, request
from scripts.p4_sessions_fixture import create_pair, guard, isolated_hub, services


def main():
    with isolated_hub() as source, services(*source) as hub, ExitStack() as cleanup:
        task_id, _ = create_pair(hub)
        fixture, _ = source
        admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
        cleanup.callback(admin.dispose)
        IdentityMaintenance(admin).create_user(CreateUserRequest(user_id="outsider", display_name="项目外用户"))
        entry = configuration().registrations[0]
        expiry = datetime.now(UTC) + timedelta(minutes=10)
        headers = {}
        with UnitOfWork(admin) as uow:
            register_pool_in_uow(uow, entry.pool)
            register_runner_in_uow(uow, entry.runner)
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
        path = f"/api/tasks/{task_id}/resource-reservations"
        resources = request("pending", SimpleNamespace(registration=entry.runner))
        body = ReserveResourcesRequest(**guard(hub.tasks.query(hub.actor, task_id)),
                                       expires_at_utc=expiry, resources=resources)
        reserved = api.post(path, headers=headers["owner"] | {"Idempotency-Key": "reserve"},
                            json=body.model_dump(mode="json"))
        assert reserved.status_code == 202, reserved.status_code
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
    print("项目负责人可查到 1 笔未上报的资源预留，项目外用户收到 403，拒绝记录已写入审计表。")


if __name__ == "__main__":
    main()
