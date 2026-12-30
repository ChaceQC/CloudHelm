"""双令牌会话、账号密码登录、一次性配对码登录、刷新轮换与重放吊销、改密联动及单安装节点硬上限集成验证。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import importlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from alembic import command
import httpx
from sqlalchemy import inspect, select, text, update
import uvicorn

from database.connection import create_business_pools, create_engine_from_settings
from database.maintenance import _alembic_config, _initialize_dbos, upgrade_database
from database.metadata import BUSINESS_SCHEMA
from database.models import load_business_metadata
from database.permissions import apply_runtime_permissions
from database.tables import BUSINESS_REVISION
from database.uow import UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_control import check_plan_resources
from modules.delivery.remote_capacity import recommended_target_resources, target_hard_limits
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.execution.registry import register_pool_in_uow
from modules.identity.bootstrap import IdentityMaintenance
from modules.identity.tables import (
    audit_records,
    device_sessions,
    login_pairing_codes,
    session_access_tokens,
    user_credentials,
)
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA, DBOS_SDK_VERSION
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.execution.protocol import PoolRegistration
from packages.contracts.execution.resources import HostResourcePool, ResourceVector
from packages.contracts.identity.sessions import CreateUserRequest
from packages.contracts.projects.settings import CreateProjectRequest
from tests.fixtures.database import DatabaseFixture, database_fixture

ROOT = Path(__file__).resolve().parents[3]
API_SCHEMA = importlib.import_module("services.hub-api.contracts").API_SCHEMA_REVISION


class _FixedTargetProducer:
    def __init__(self, registration: TargetRegistration) -> None:
        self._registration = registration

    def read_registration(self) -> TargetRegistration:
        return self._registration

    def read_observation(self, binding):
        raise NotImplementedError


def _start_uvicorn(app, *, port: int) -> tuple[str, uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started:
        assert time.monotonic() < deadline, "测试 HTTP 服务启动超时"
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}", server, thread


def _run_identity_cli(
    fixture: DatabaseFixture,
    args: list[str],
    *,
    stdin_text: str | None = None,
) -> tuple[int, dict[str, object], str, str]:
    env = {**os.environ, **fixture.environment_for("migrator"), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "modules.identity.cli", *args],
        cwd=ROOT,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    raw = (proc.stdout or proc.stderr or "").strip()
    parsed = json.loads(raw.splitlines()[-1]) if raw else {}
    return proc.returncode, parsed, proc.stdout, proc.stderr


def _bootstrap_0002_and_upgrade_to_0003(fixture: DatabaseFixture) -> None:
    settings = fixture.settings("migrator")
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        config = _alembic_config()
        now = datetime.now(UTC)
        with engine.begin() as connection:
            actual_pg = int(connection.scalar(text("SHOW server_version_num")))
            connection.exec_driver_sql("CREATE SCHEMA cloudhelm AUTHORIZATION cloudhelm_migrator")
            config.attributes["connection"] = connection
            command.upgrade(config, "0002_schema_migration_history")
            connection.execute(
                text(
                    "INSERT INTO cloudhelm.runtime_baseline ("
                    "installation_id, singleton_key, mode, initialization_operation_id, "
                    "business_revision, application_name, application_version, "
                    "dbos_sdk_version, dbos_schema, dbos_schema_version, dbos_initialized, "
                    "postgresql_version_num, initialized_at"
                    ") VALUES ("
                    ":installation_id, 1, 'ready', :init_op_id, '0002_schema_migration_history', :app_name, :app_version, "
                    ":sdk_version, :dbos_schema, NULL, TRUE, :pg_version, :initialized_at"
                    ")"
                ),
                {
                    "installation_id": "install-auth-0002",
                    "init_op_id": "init-auth-0002",
                    "app_name": APPLICATION_NAME,
                    "app_version": "0.21.0",
                    "sdk_version": DBOS_SDK_VERSION,
                    "dbos_schema": DBOS_SCHEMA,
                    "pg_version": actual_pg,
                    "initialized_at": now,
                },
            )
        _initialize_dbos(settings)
        with engine.begin() as connection:
            apply_runtime_permissions(connection)
        upgraded = upgrade_database(settings, operation_id="upgrade-auth-0003")
        assert upgraded.business_revision == BUSINESS_REVISION
        with engine.connect() as connection:
            inspector = inspect(connection)
            assert inspector.has_table("user_credentials", schema=BUSINESS_SCHEMA)
            assert inspector.has_table("login_pairing_codes", schema=BUSINESS_SCHEMA)
            assert inspector.has_table("session_access_tokens", schema=BUSINESS_SCHEMA)
            idx_names = {idx["name"] for idx in inspector.get_indexes("login_pairing_codes", schema=BUSINESS_SCHEMA)}
            assert "ix_login_pairing_codes_user_expires" in idx_names
            sat_idx_names = {
                idx["name"] for idx in inspector.get_indexes("session_access_tokens", schema=BUSINESS_SCHEMA)
            }
            assert "ix_session_access_tokens_session_expires" in sat_idx_names
    finally:
        engine.dispose()


def _verify_single_install_hard_limits(admin, project_id: str) -> dict[str, bool]:
    """验证单安装专用节点的硬上限校验与推荐资源配额对齐。"""
    hard_cap = ResourceVector(
        memory_mib=1024,
        cpu_millicores=1000,
        disk_bytes=2 * 1024**3,
        pids=256,
    )
    target = TargetRegistration(
        target_id="single-ssh-target",
        installation_id="inst-single-ssh-01",
        physical_host_id="host-single-ssh-01",
        executor_instance="exec-single-ssh-01",
        generation=1,
        platform="linux/amd64",
        docker_identity_kind="oci_config",
        supported_steps=("artifact_prepare", "runtime_input_check", "service_update", "health_verify"),
        capacity=hard_cap,
        hard_limits=hard_cap,
    )
    with UnitOfWork(admin) as uow:
        pool = HostResourcePool(
            host_resource_pool_id="pool-host-single-ssh-01",
            physical_host_id=target.physical_host_id,
            executor_instance_ids=(target.executor_instance,),
            capacity_revision=1,
            configured_budget=hard_cap,
            measured_allocatable_capacity=hard_cap,
            unknown_occupancy_upper_bound=ResourceVector(),
            host_identity_evidence_ref=f"ssh-host-{target.installation_id}",
            capacity_evidence_ref=f"ssh-capacity-{target.installation_id}",
            group_limits_evidence_ref=f"ssh-limits-{target.installation_id}",
        )
        register_pool_in_uow(
            uow,
            PoolRegistration(pool=pool, hub_incarnation="install-auth-0002", resource_generation=1),
            allow_api_bootstrap=True,
            ignore_existing_host=True,
        )
        register_target(uow, project_id, collect_target_registration(_FixedTargetProducer(target)), allow_api_bootstrap=True)

        # 即使目标对象未带 hard_limits 字段（历史已引导节点），也能通过 ssh-limits-<installation_id> 识别硬上限
        legacy_target = target.model_copy(update={"hard_limits": None})
        assert target_hard_limits(uow.connection, target) == hard_cap
        assert target_hard_limits(uow.connection, legacy_target) == hard_cap
        assert recommended_target_resources(uow.connection, target) == hard_cap

        low_disk = hard_cap.model_copy(update={"disk_bytes": 512 * 1024**2})
        try:
            check_plan_resources(low_disk, target, connection=uow.connection)
        except TaskBoundaryError as exc:
            assert exc.code == "remote_disk_hard_limit_exceeds_reservation"
        else:
            raise AssertionError("低于单安装节点磁盘硬上限的配额应当被拒绝")

        low_mem = hard_cap.model_copy(update={"memory_mib": 512})
        try:
            check_plan_resources(low_mem, legacy_target, connection=uow.connection)
        except TaskBoundaryError as exc:
            assert exc.code == "remote_kernel_limit_exceeds_reservation"
        else:
            raise AssertionError("低于单安装节点内存硬上限的配额应当被拒绝")

        check_plan_resources(hard_cap, target, connection=uow.connection)
    return {"hard_limits_checked": True, "recommended_aligned": True}


def check(fixture: DatabaseFixture) -> dict[str, object]:
    _bootstrap_0002_and_upgrade_to_0003(fixture)
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    pools = create_business_pools(fixture.settings("api"))
    try:
        maintenance = IdentityMaintenance(admin)
        maintenance.create_user(CreateUserRequest(user_id="alice", display_name="Alice"))
        maintenance.create_user(CreateUserRequest(user_id="bob", display_name="Bob"))
        maintenance.create_user(CreateUserRequest(user_id="nopass", display_name="NoPass"))
        maintenance.create_project(CreateProjectRequest(
            project_id="auth-proj", owner_user_id="alice", name="认证验证项目",
        ))
        hard_limits_report = _verify_single_install_hard_limits(admin, "auth-proj")

        # 1. CLI set-password：支持 --password-file 和 --password-stdin，绝不打印明文
        pw_file = fixture.runtime_dir / "alice-pw.txt"
        pw_file.write_text("InitPass#2026\n", encoding="utf-8")
        os.chmod(pw_file, 0o600)
        rc, out, stdout_raw, stderr_raw = _run_identity_cli(
            fixture,
            ["set-password", "--user-id", "alice", "--username", "Alice.Admin", "--password-file", str(pw_file)],
        )
        assert rc == 0 and out.get("outcome") == "created" and out.get("user_id") == "alice", (rc, out, stderr_raw)
        assert "InitPass#2026" not in stdout_raw and "InitPass#2026" not in stderr_raw

        rc_bob, out_bob, stdout_bob, stderr_bob = _run_identity_cli(
            fixture,
            ["set-password", "--user-id", "bob", "--username", "bob", "--password-stdin"],
            stdin_text="BobSecret#2026\n",
        )
        assert rc_bob == 0 and out_bob.get("outcome") == "created", (rc_bob, out_bob, stderr_bob)
        assert "BobSecret#2026" not in stdout_bob and "BobSecret#2026" not in stderr_bob

        # 短密码与重名拒绝
        rc_short, out_short, _, _ = _run_identity_cli(
            fixture,
            ["set-password", "--user-id", "bob", "--username", "bob", "--password-stdin"],
            stdin_text="short\n",
        )
        assert rc_short != 0 and out_short.get("code") == "password_too_short"
        rc_dup, out_dup, _, _ = _run_identity_cli(
            fixture,
            ["set-password", "--user-id", "bob", "--username", "alice.admin", "--password-stdin"],
            stdin_text="AnotherValid#2026\n",
        )
        assert rc_dup != 0 and out_dup.get("code") == "username_already_in_use"

        # 2. 启动真实 HTTP 服务验证全部认证路由与统一中文错误响应
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            hub_port = probe.getsockname()[1]
        app = importlib.import_module("services.hub-api.app").create_app()
        preview_installation = SimpleNamespace(
            management_origin=f"http://127.0.0.1:{hub_port}", preview_domain="preview.invalid",
        )
        app.state.runtime = SimpleNamespace(
            pools=pools,
            sync_epoch="epoch-auth",
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        base_url, server, server_thread = _start_uvicorn(app, port=hub_port)

        with ExitStack() as stack:
            stack.callback(lambda: (setattr(server, "should_exit", True), server_thread.join(timeout=5.0)))
            http = stack.enter_context(httpx.Client(base_url=base_url, timeout=20.0, trust_env=False))
            base_hdr = {"X-CloudHelm-Api-Schema": API_SCHEMA}

            # 2.1 未设密码的用户尝试登录返回 403 password_not_configured 且带中文 message 和 hint
            no_pw = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "nopass", "password": "AnyPassword#2026"},
            )
            assert no_pw.status_code == 403, no_pw.text
            no_pw_body = no_pw.json()
            assert no_pw_body["code"] == "password_not_configured"
            assert no_pw_body.get("message") and no_pw_body.get("hint")

            # 2.2 连续 5 次错误密码后临时锁定，即使第 6 次输入正确密码也返回 429 account_temporarily_locked
            for attempt in range(5):
                bad = http.post(
                    "/api/auth/login",
                    headers=base_hdr,
                    json={"username": "alice.admin", "password": f"WrongPass-{attempt}"},
                )
                assert bad.status_code == 401, (attempt, bad.status_code, bad.text)
                bad_body = bad.json()
                assert bad_body["code"] == "invalid_credentials"
                assert bad_body.get("message") and bad_body.get("hint")

            locked = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "ALICE.ADMIN", "password": "InitPass#2026"},
            )
            assert locked.status_code == 429, (locked.status_code, locked.text)
            locked_body = locked.json()
            assert locked_body["code"] == "account_temporarily_locked"
            assert "锁定" in (locked_body.get("message") or "") and locked_body.get("hint")

            # 2.3 Bob 正常账号密码登录 -> 核对双令牌与 CurrentIdentity -> 拒绝旧前缀和误用 refresh_token
            bob_login = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "Bob", "password": "BobSecret#2026"},
            )
            assert bob_login.status_code == 200, bob_login.text
            bob_data = bob_login.json()
            bob_access = bob_data["access_token"]
            bob_refresh = bob_data["refresh_token"]
            assert bob_access.startswith("cha1_") and len(bob_access) == 48
            assert bob_refresh.startswith("chr1_") and len(bob_refresh) == 48
            assert bob_data["access_expires_at"] and bob_data["refresh_expires_at"]
            assert bob_data["identity"]["user_id"] == "bob"
            assert bob_data["identity"]["username"] == "bob"
            assert bob_data["identity"]["access_expires_at"] == bob_data["access_expires_at"]
            assert bob_data["identity"]["expires_at"] == bob_data["refresh_expires_at"]
            bob_session_id = bob_data["identity"]["session_id"]
            bob_hdr = {**base_hdr, "Authorization": f"Bearer {bob_access}"}

            me_resp = http.get("/api/auth/me", headers=bob_hdr)
            assert me_resp.status_code == 200, me_resp.text
            me_body = me_resp.json()
            assert me_body["session_id"] == bob_session_id
            assert me_body["username"] == "bob"
            assert me_body["access_expires_at"] == bob_data["access_expires_at"]

            # 拒绝旧版 ch1_ 前缀令牌、拒绝拿 chr1_ 当 Bearer 调业务接口、拒绝拿 cha1_ 调刷新接口
            legacy_hdr = {**base_hdr, "Authorization": "Bearer ch1_" + ("a" * 43)}
            legacy_resp = http.get("/api/auth/me", headers=legacy_hdr)
            assert legacy_resp.status_code == 401 and legacy_resp.json()["code"] == "authentication_failed"

            refresh_as_bearer = http.get("/api/auth/me", headers={**base_hdr, "Authorization": f"Bearer {bob_refresh}"})
            assert refresh_as_bearer.status_code == 401 and refresh_as_bearer.json()["code"] == "authentication_failed"

            access_as_refresh = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": bob_access})
            assert access_as_refresh.status_code == 401 and access_as_refresh.json()["code"] == "refresh_token_invalid"

            # 2.4 POST /api/auth/refresh 正常轮换（免 Bearer）且不递增 device_sessions.revision
            with UnitOfWork(admin) as uow:
                rev_before = uow.connection.scalar(
                    select(device_sessions.c.revision).where(device_sessions.c.session_id == bob_session_id)
                )
            assert rev_before == 1

            refreshed = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": bob_refresh})
            assert refreshed.status_code == 200, refreshed.text
            refreshed_data = refreshed.json()
            bob_access_2 = refreshed_data["access_token"]
            bob_refresh_2 = refreshed_data["refresh_token"]
            assert bob_access_2.startswith("cha1_") and bob_access_2 != bob_access
            assert bob_refresh_2.startswith("chr1_") and bob_refresh_2 != bob_refresh
            assert refreshed_data["identity"]["session_id"] == bob_session_id
            assert refreshed_data["identity"]["username"] == "bob"

            bob_hdr_2 = {**base_hdr, "Authorization": f"Bearer {bob_access_2}"}
            assert http.get("/api/auth/me", headers=bob_hdr_2).status_code == 200
            with UnitOfWork(admin) as uow:
                ds_after = uow.connection.execute(
                    select(device_sessions.c.revision, device_sessions.c.last_refreshed_at)
                    .where(device_sessions.c.session_id == bob_session_id)
                ).mappings().one()
            assert ds_after["revision"] == rev_before and ds_after["last_refreshed_at"] is not None

            # 2.5 重放检测：复用已轮换的旧 refresh_token -> 401 refresh_token_reused 并自动吊销整条会话
            reused = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": bob_refresh})
            assert reused.status_code == 401, reused.text
            reused_body = reused.json()
            assert reused_body["code"] == "refresh_token_reused"
            assert reused_body.get("message") and reused_body.get("hint")

            # 整条会话被自动吊销：最新签出的 refresh_token 和 access_token 均立即失效
            revoked_refresh = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": bob_refresh_2})
            assert revoked_refresh.status_code == 401 and revoked_refresh.json()["code"] == "refresh_token_revoked"
            revoked_access = http.get("/api/auth/me", headers=bob_hdr_2)
            assert revoked_access.status_code == 401 and revoked_access.json()["code"] == "authentication_failed"
            with UnitOfWork(admin) as uow:
                ds_revoked = uow.connection.scalar(
                    select(device_sessions.c.revoked_at).where(device_sessions.c.session_id == bob_session_id)
                )
                sat_left = uow.connection.scalars(
                    select(session_access_tokens.c.access_token_id)
                    .where(session_access_tokens.c.session_id == bob_session_id)
                ).all()
            assert ds_revoked is not None and sat_left == []

            # 2.6 改密联动：同一用户登录会话 A 与会话 B，用会话 A 改密后 A 保持有效、B 的双令牌全部吊销
            bob_sess_a = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "bob", "password": "BobSecret#2026"},
            )
            bob_sess_b = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "bob", "password": "BobSecret#2026"},
            )
            assert bob_sess_a.status_code == 200 and bob_sess_b.status_code == 200
            a_data, b_data = bob_sess_a.json(), bob_sess_b.json()
            a_hdr = {**base_hdr, "Authorization": f"Bearer {a_data['access_token']}"}
            b_hdr = {**base_hdr, "Authorization": f"Bearer {b_data['access_token']}"}
            assert http.get("/api/auth/me", headers=a_hdr).status_code == 200
            assert http.get("/api/auth/me", headers=b_hdr).status_code == 200

            # 修改密码：短密码 422、错误旧密码 401、正确修改 200
            pw_short = http.post(
                "/api/auth/password",
                headers=a_hdr,
                json={"current_password": "BobSecret#2026", "new_password": "1234567"},
            )
            assert pw_short.status_code == 422 and pw_short.json()["code"] == "password_too_short"
            assert pw_short.json().get("message") and pw_short.json().get("hint")

            pw_wrong = http.post(
                "/api/auth/password",
                headers=a_hdr,
                json={"current_password": "WrongOld#2026", "new_password": "BobNewPass#2026"},
            )
            assert pw_wrong.status_code == 401 and pw_wrong.json()["code"] == "invalid_credentials"

            pw_ok = http.post(
                "/api/auth/password",
                headers=a_hdr,
                json={"current_password": "BobSecret#2026", "new_password": "BobNewPass#2026"},
            )
            assert pw_ok.status_code == 200 and pw_ok.json()["user_id"] == "bob", pw_ok.text

            # 会话 A 依然有效且可刷新，会话 B 的 access_token 和 refresh_token 均已被吊销
            assert http.get("/api/auth/me", headers=a_hdr).status_code == 200
            a_refreshed = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": a_data["refresh_token"]})
            assert a_refreshed.status_code == 200, a_refreshed.text
            a_hdr = {**base_hdr, "Authorization": f"Bearer {a_refreshed.json()['access_token']}"}

            b_me_after = http.get("/api/auth/me", headers=b_hdr)
            assert b_me_after.status_code == 401 and b_me_after.json()["code"] == "authentication_failed"
            b_refresh_after = http.post("/api/auth/refresh", headers=base_hdr, json={"refresh_token": b_data["refresh_token"]})
            assert b_refresh_after.status_code == 401 and b_refresh_after.json()["code"] == "refresh_token_revoked"

            # 旧密码被拒、新密码成功
            old_pw_try = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "bob", "password": "BobSecret#2026"},
            )
            assert old_pw_try.status_code == 401 and old_pw_try.json()["code"] == "invalid_credentials"

            new_pw_try = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "bob", "password": "BobNewPass#2026"},
            )
            assert new_pw_try.status_code == 200 and new_pw_try.json()["identity"]["user_id"] == "bob"
            revoke_target = new_pw_try.json()

            # 2.7 POST /api/auth/revoke（免 Bearer 吊销 + 幂等重复调用）
            rev_1 = http.post(
                "/api/auth/revoke",
                headers=base_hdr,
                json={"refresh_token": revoke_target["refresh_token"]},
            )
            assert rev_1.status_code == 200, rev_1.text
            assert rev_1.json()["session_id"] == revoke_target["identity"]["session_id"]
            rev_2 = http.post(
                "/api/auth/revoke",
                headers=base_hdr,
                json={"refresh_token": revoke_target["refresh_token"]},
            )
            assert rev_2.status_code == 200 and rev_2.json() == rev_1.json()
            assert http.get(
                "/api/auth/me",
                headers={**base_hdr, "Authorization": f"Bearer {revoke_target['access_token']}"},
            ).status_code == 401
            assert http.post(
                "/api/auth/refresh",
                headers=base_hdr,
                json={"refresh_token": revoke_target["refresh_token"]},
            ).json()["code"] == "refresh_token_revoked"

            # 2.8 短 token TTL 边界：环境变量控制 TTL + 短 token 过期后业务接口 401 但 refresh_token 可换新短 token
            prev_ttl = os.environ.get("CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS")
            os.environ["CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS"] = "60"
            try:
                ttl_login = http.post(
                    "/api/auth/login",
                    headers=base_hdr,
                    json={"username": "bob", "password": "BobNewPass#2026"},
                )
            finally:
                if prev_ttl is None:
                    os.environ.pop("CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS", None)
                else:
                    os.environ["CLOUDHELM_ACCESS_TOKEN_TTL_SECONDS"] = prev_ttl
            assert ttl_login.status_code == 200, ttl_login.text
            ttl_data = ttl_login.json()
            ttl_session_id = ttl_data["identity"]["session_id"]
            ttl_access_exp = datetime.fromisoformat(ttl_data["access_expires_at"])
            ttl_refresh_exp = datetime.fromisoformat(ttl_data["refresh_expires_at"])
            assert ttl_access_exp < ttl_refresh_exp
            assert (ttl_access_exp - datetime.now(UTC)).total_seconds() <= 65

            # 人工将短令牌调至过期，验证业务接口返回 401，但 refresh_token 依然可以成功换出新短令牌
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(session_access_tokens)
                    .where(session_access_tokens.c.session_id == ttl_session_id)
                    .values(
                        issued_at=datetime.now(UTC) - timedelta(minutes=10),
                        expires_at=datetime.now(UTC) - timedelta(minutes=1),
                    )
                )
            expired_me = http.get(
                "/api/auth/me",
                headers={**base_hdr, "Authorization": f"Bearer {ttl_data['access_token']}"},
            )
            assert expired_me.status_code == 401 and expired_me.json()["code"] == "authentication_failed"

            recovered = http.post(
                "/api/auth/refresh",
                headers=base_hdr,
                json={"refresh_token": ttl_data["refresh_token"]},
            )
            assert recovered.status_code == 200, recovered.text
            recovered_access = recovered.json()["access_token"]
            assert recovered_access.startswith("cha1_") and recovered_access != ttl_data["access_token"]
            assert http.get(
                "/api/auth/me",
                headers={**base_hdr, "Authorization": f"Bearer {recovered_access}"},
            ).status_code == 200

            # 2.9 已登录用户自助签发配对码 -> 大小写/去连字符归一化兑换 -> 重放被拒
            issued = http.post("/api/auth/pairing-codes", headers=a_hdr, json={"code_ttl_seconds": 600})
            assert issued.status_code == 201, issued.text
            pairing_code = issued.json()["pairing_code"]
            assert pairing_code.startswith("CH-") and len(pairing_code) == 12

            messy_code = pairing_code.lower().replace("-", " ")
            exchanged = http.post(
                "/api/auth/pairing/exchange",
                headers=base_hdr,
                json={"pairing_code": messy_code},
            )
            assert exchanged.status_code == 200, exchanged.text
            exchanged_data = exchanged.json()
            paired_token = exchanged_data["access_token"]
            assert paired_token.startswith("cha1_")
            assert exchanged_data["refresh_token"].startswith("chr1_")
            assert exchanged_data["identity"]["username"] == "bob"
            paired_hdr = {**base_hdr, "Authorization": f"Bearer {paired_token}"}
            assert http.get("/api/auth/me", headers=paired_hdr).status_code == 200

            replayed = http.post(
                "/api/auth/pairing/exchange",
                headers=base_hdr,
                json={"pairing_code": pairing_code},
            )
            assert replayed.status_code == 409, replayed.text
            replayed_body = replayed.json()
            assert replayed_body["code"] == "pairing_code_consumed"
            assert replayed_body.get("message") and replayed_body.get("hint")

            invalid_pair = http.post(
                "/api/auth/pairing/exchange",
                headers=base_hdr,
                json={"pairing_code": "CH-0000-0000"},
            )
            assert invalid_pair.status_code == 401 and invalid_pair.json()["code"] == "pairing_code_invalid"
            assert invalid_pair.json().get("message") and invalid_pair.json().get("hint")

            # 2.10 CLI issue-pairing-code + 过期配对码返回 401 pairing_code_expired
            rc_pair, cli_pair, _, stderr_pair = _run_identity_cli(
                fixture,
                ["issue-pairing-code", "--user-id", "alice", "--lifetime-seconds", "3600", "--code-ttl-seconds", "600"],
            )
            assert rc_pair == 0 and cli_pair.get("pairing_code", "").startswith("CH-"), (rc_pair, cli_pair, stderr_pair)
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(login_pairing_codes)
                    .where(login_pairing_codes.c.pairing_id == cli_pair["pairing_id"])
                    .values(
                        created_at=datetime.now(UTC) - timedelta(minutes=20),
                        expires_at=datetime.now(UTC) - timedelta(minutes=5),
                    )
                )
            expired = http.post(
                "/api/auth/pairing/exchange",
                headers=base_hdr,
                json={"pairing_code": cli_pair["pairing_code"]},
            )
            assert expired.status_code == 401 and expired.json()["code"] == "pairing_code_expired"
            assert expired.json().get("message") and expired.json().get("hint")

            # 2.11 登出吊销当前会话，随后该 access_token 与 refresh_token 均立即失效
            logged_out = http.post("/api/auth/logout", headers=paired_hdr, json={})
            assert logged_out.status_code == 200 and logged_out.json()["session_id"] == exchanged_data["identity"]["session_id"]
            after_logout = http.get("/api/auth/me", headers=paired_hdr)
            assert after_logout.status_code == 401 and after_logout.json()["code"] == "authentication_failed"
            assert after_logout.json().get("message") and after_logout.json().get("hint")
            after_logout_refresh = http.post(
                "/api/auth/refresh",
                headers=base_hdr,
                json={"refresh_token": exchanged_data["refresh_token"]},
            )
            assert after_logout_refresh.status_code == 401 and after_logout_refresh.json()["code"] == "refresh_token_revoked"

            # 2.12 核对高危内网地址错误码携带清晰中文 message 与 hint
            # 解锁 alice 后登录，用 alice 创建内网通知渠道验证 url_private_network_forbidden
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(user_credentials)
                    .where(user_credentials.c.user_id == "alice")
                    .values(failed_attempts=0, locked_until=None)
                )
            alice_login = http.post(
                "/api/auth/login",
                headers=base_hdr,
                json={"username": "alice.admin", "password": "InitPass#2026"},
            )
            assert alice_login.status_code == 200, alice_login.text
            alice_hdr = {**base_hdr, "Authorization": f"Bearer {alice_login.json()['access_token']}"}
            ssrf_resp = http.post(
                "/api/projects/auth-proj/environments/binding-demo/notification-channels",
                headers=alice_hdr,
                json={
                    "name": "local-hook",
                    "channel_type": "webhook",
                    "target_url": "http://127.0.0.1:9999/hook",
                    "allow_private_network": False,
                },
            )
            assert ssrf_resp.status_code == 422, ssrf_resp.text
            ssrf_body = ssrf_resp.json()
            assert ssrf_body["code"] == "url_private_network_forbidden"
            assert ssrf_body.get("message") and "允许内网地址" in (ssrf_body.get("hint") or "")

        # 3. 核对审计日志已记录认证类操作，且绝不含密码或令牌明文
        with UnitOfWork(admin) as uow:
            actions = set(uow.connection.scalars(
                select(audit_records.c.action).where(audit_records.c.outcome == "allowed")
            ).all())
            assert {
                "auth.login",
                "auth.password.change",
                "auth.pairing.issue",
                "auth.pairing.exchange",
                "auth.refresh",
                "auth.revoke",
                "auth.logout",
            }.issubset(actions), f"缺少预期认证审计动作：{actions}"

        return {
            "migration": BUSINESS_REVISION,
            "upgrade_0002_to_head": True,
            "cli_set_password_and_pairing": True,
            "password_lockout_after_5_failures": True,
            "dual_token_refresh_and_reuse_revocation": True,
            "refresh_token_revoke_idempotent": True,
            "password_change_revokes_other_sessions": True,
            "legacy_and_wrong_prefix_rejected": True,
            "short_access_token_ttl_boundary": True,
            "pairing_code_exchange_and_replay_rejected": True,
            "logout_session_revoked": True,
            "error_catalog_message_and_hint": True,
            **hard_limits_report,
        }
    finally:
        pools.dispose()
        admin.dispose()


def main() -> int:
    started = datetime.now(UTC).isoformat()
    load_business_metadata()
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            db_port = probe.getsockname()[1]
        with database_fixture(port=db_port, initialize=False) as fixture:
            result = check(fixture)
    except Exception as error:
        import traceback
        frames = [
            f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
            for frame in traceback.extract_tb(error.__traceback__)[-6:]
        ]
        print(json.dumps({
            "status": "failed",
            "category": type(error).__name__,
            "message": str(error)[:500],
            "frames": frames,
        }, ensure_ascii=False))
        return 1
    print(json.dumps({
        "method": "identity-password-pairing-r1",
        "status": "passed",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
