"""概览快照与增量事件流集成测试：验证概览快照、事务提交分派、翻页并发增删、权限变更撤销与零客户端推进。"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
import hashlib
import importlib
import json
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
from pydantic import SecretStr
import rfc8785
from sqlalchemy import func, select, text, update
import uvicorn

from database.connection import create_business_pools, create_engine_from_settings
from database.notifications import PostgresNotificationHub, SYNC_EVENTS_CHANNEL
from database.uow import UnitOfWork
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.collaboration.project_inputs import project_checks, register_project_inputs
from modules.tasks.records import contract_digest, register_fact_source, register_reference
from modules.identity.actors import AuthoritativeResource
from modules.identity.authentication import authenticate_current
from modules.identity.authorization import authorize_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.common.errors import IdentityError
from modules.identity.tables import project_policies
from modules.projects.commands import ProjectApplication
from modules.queries.application import QueryApplication
from modules.sync.application import SyncApplication
from modules.sync.dispatch import dispatch_pending, stream_head
from modules.common.errors import SyncBoundaryError
from modules.sync.events import append_event
from modules.sync.tables import dispatch_events, event_log, outbox, streams
from packages.contracts.common.primitives import Contract
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    DisableUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.projects.settings import CreateProjectRequest, RenameProjectRequest
from packages.contracts.queries.sync import SYNC_SCHEMA
from packages.contracts.tasks.facts import MethodMetadata, RegisteredReference, SourceMetadata, TaskFactSource
from packages.contracts.tasks.requests import CreateTaskRequest, DeleteTaskRequest, TaskBudget, TaskDeclaration
from tests.fixtures.database import database_fixture

ROOT = Path(__file__).resolve().parents[3]
API_SCHEMA = importlib.import_module("services.hub-api.contracts").API_SCHEMA_REVISION
FORBIDDEN_SYNC_IMPORTS = (
    "modules.queries",
    "modules.collaboration",
    "modules.delivery",
    "modules.operations",
    "modules.agent_runtime",
    "modules.releases",
    "modules.workspaces",
)


def expect_code(call, code: str) -> None:
    try:
        call()
    except (TaskBoundaryError, IdentityError, SyncBoundaryError) as error:
        assert error.code == code, f"期望错误码 {code}，实际得到 {error.code}"
    else:
        raise AssertionError(f"期望抛出 {code}，但调用未失败")


def assert_sync_import_boundaries() -> dict[str, object]:
    """静态检查 modules/sync/ 全部源码，确保不反向导入查询或其他业务领域模块。"""
    sync_dir = ROOT / "modules" / "sync"
    checked_files: list[str] = []
    violations: list[str] = []
    for path in sorted(sync_dir.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        checked_files.append(rel)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in FORBIDDEN_SYNC_IMPORTS:
                        if alias.name == forbidden or alias.name.startswith(forbidden + "."):
                            violations.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for forbidden in FORBIDDEN_SYNC_IMPORTS:
                    if mod == forbidden or mod.startswith(forbidden + "."):
                        violations.append(f"{rel}:{node.lineno}: from {mod} import ...")
    assert not violations, f"modules/sync 存在反向依赖：{violations}"
    return {"checked_files": len(checked_files), "violations": 0}


def _start_uvicorn(app, *, port: int | None = None) -> tuple[str, uvicorn.Server, threading.Thread]:
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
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


def _iter_sse_events(response: httpx.Response):
    event_name: str | None = None
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if event_name is not None or data_lines:
                raw_data = "\n".join(data_lines)
                yield event_name or "message", json.loads(raw_data) if raw_data else {}
                event_name = None
                data_lines = []
            continue
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())


def _register_sync_source(engine, actor, project_id: str) -> EngineeringRef:
    commit = hashlib.sha1(f"sync-source-{project_id}".encode("utf-8")).hexdigest()
    source_meta = SourceMetadata(commit=commit)
    source_bytes = rfc8785.dumps(source_meta.model_dump(mode="json"))
    source_ref = EngineeringRef(
        kind="source",
        object_id="sync-repo",
        revision=commit,
        authority="projects",
        digest="sha256:" + hashlib.sha256(source_bytes).hexdigest(),
        digest_algorithm="sha256",
    )
    method_meta = MethodMetadata(description="同步测试源码登记方法")
    method_ref = EngineeringRef(
        kind="method",
        object_id="sync-source-method",
        revision="1",
        authority="projects",
        digest=contract_digest(method_meta),
        digest_algorithm="sha256",
    )
    with UnitOfWork(engine) as uow:
        resource = AuthoritativeResource(project_id, "project", project_id)
        manage = authorize_current(uow, actor, resource, "project.manage")
        archive = authorize_current(uow, actor, resource, "fact.archive")
        fact_source = TaskFactSource(
            project_id=project_id,
            source_id="sync-src-provider",
            producer_domain="projects",
            authority="projects",
            principal=actor.principal,
            purpose="product",
            method_ref=method_ref,
        )
        register_fact_source(uow.connection, fact_source, authorization=manage.envelope)
        register_reference(
            uow.connection,
            RegisteredReference(
                project_id=project_id,
                registration_id="sync-src-reg-1",
                source_id="sync-src-provider",
                source_record_id="sync-repo-1",
                reference=source_ref,
                metadata=source_meta,
                observed_at_utc=datetime.now(UTC),
            ),
            source_bytes=source_bytes,
            authorization=archive.envelope,
        )
    return source_ref


def _create_draft_task(
    engine,
    tasks_app: TaskApplication,
    actor,
    project_id: str,
    project_revision: int,
    source_ref: EngineeringRef,
    title: str,
    key: str,
):
    with UnitOfWork(engine) as uow:
        _, refs = register_project_inputs(
            uow,
            actor,
            project_id,
            key,
            source_ref,
            project_checks(None),
            f"敏感正文哨兵-不应出现在同步事件-{key}",
            (),
            "disabled",
        )
    decl = TaskDeclaration(
        title=title,
        goal=f"敏感正文哨兵-不应出现在同步事件-{key}",
        budget=TaskBudget(amount="1", currency="USD"),
        **refs,
    )
    res = tasks_app.create(
        actor,
        project_id,
        CreateTaskRequest(expected_project_revision=project_revision, declaration=decl),
        idempotency_key=f"sync-create-{key}",
    )
    assert res.status_code == 201, (res.status_code, res.body)
    return res.body


def _auth_headers(bearer: SecretStr) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + bearer.get_secret_value(),
        "X-CloudHelm-Api-Schema": API_SCHEMA,
    }


def check(fixture) -> dict[str, object]:
    import_boundary = assert_sync_import_boundaries()
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    pools = create_business_pools(fixture.settings("api"))
    try:
        maintenance = IdentityMaintenance(admin)
        actors, bearers = {}, {}
        for user in ("sync-owner", "sync-member", "sync-outsider"):
            maintenance.create_user(CreateUserRequest(user_id=user, display_name=user))
            path = fixture.runtime_dir / (user + "-session")
            maintenance.issue_session(IssueSessionRequest(user_id=user, credential_file=str(path)))
            bearer = SecretStr(Path(path).read_text(encoding="utf-8").strip())
            with UnitOfWork(pools.control) as uow:
                actors[user] = authenticate_current(uow, bearer)
            bearers[user] = bearer

        project_id = "sync-project"
        maintenance.create_project(CreateProjectRequest(
            project_id=project_id, owner_user_id="sync-owner", name="Initial",
        ))
        owner, member, outsider = actors["sync-owner"], actors["sync-member"], actors["sync-outsider"]

        queries = QueryApplication(pools.normal, "epoch-a")
        sync = SyncApplication(pools.normal, "epoch-a")
        projects_app = ProjectApplication(pools.normal)
        tasks_app = TaskApplication(pools.normal, pools.control, None)

        # 1. 初始概览与已提交变更的 REPEATABLE READ 一致性
        first = queries.overview(owner, project_id)
        assert first.cursor == 0 and first.project.name == "Initial", "初始概览游标或名称不正确"
        assert first.permission_revision == 1 and first.counts.tasks_total == 0
        assert "resource.read" in first.available_actions and first.environments == ()

        # 业务事务回滚不产生事件和游标变化
        try:
            with UnitOfWork(pools.normal) as uow:
                uow.connection.execute(text("SELECT 1"))
                raise RuntimeError("biz_rollback_probe")
        except RuntimeError as exc:
            assert str(exc) == "biz_rollback_probe"
        with UnitOfWork(pools.control) as uow:
            assert uow.connection.scalar(select(func.count()).select_from(event_log)) == 0
            assert uow.connection.scalar(select(func.count()).select_from(outbox)) == 0

        rename = projects_app.rename(
            owner,
            project_id,
            RenameProjectRequest(expected_project_revision=1, name="Committed"),
            idempotency_key="sync-rename",
        )
        assert rename.status_code == 200, "项目重命名未提交"
        before_dispatch = queries.overview(owner, project_id)
        assert before_dispatch.cursor == 0 and before_dispatch.project.name == "Committed", "未分派提交对概览不可见"

        # 2. dispatch_pending 事务回滚不产生游标事件、并发 dispatch_pending 严格去重
        try:
            with UnitOfWork(pools.control) as uow:
                head = stream_head(uow.connection, project_id, lock=True)
                dispatch_pending(uow.connection, head)
                raise RuntimeError("rollback_probe")
        except RuntimeError as error:
            assert str(error) == "rollback_probe", "分派回滚探针异常"
        with UnitOfWork(pools.control) as uow:
            assert uow.connection.scalar(select(func.count()).select_from(dispatch_events)) == 0, "分派回滚未撤回事件"
            assert uow.connection.scalar(
                select(func.count()).select_from(outbox).where(outbox.c.dispatched_at.is_(None))
            ) == 1

        poll_args = (owner, project_id, first.stream_id, 0, first.permission_revision)
        with ThreadPoolExecutor(max_workers=2) as executor:
            batches = list(executor.map(lambda _: sync.poll(*poll_args), range(2)))
        assert all(len(batch.events) == 1 and batch.cursor == 1 for batch in batches), "并发分派游标不一致"
        with UnitOfWork(pools.control) as uow:
            assert uow.connection.scalar(select(func.count()).select_from(dispatch_events)) == 1, "并发分派重复写库"

        after = queries.overview(owner, project_id)
        assert after.cursor == 1 and after.project.revision == 2, "分派后概览游标与项目版本不一致"
        assert not sync.poll(owner, project_id, after.stream_id, 1, 1).events, "重放边界未收敛"

        # 越界游标与 API 重启（sync_epoch 变更）均返回 snapshot_required；外部用户无权读概览
        expect_code(lambda: sync.poll(owner, project_id, after.stream_id, 2, 1), "snapshot_required")
        expect_code(lambda: SyncApplication(pools.normal, "epoch-b").poll(*poll_args), "snapshot_required")
        expect_code(lambda: queries.overview(outsider, project_id), "permission_denied")

        # 3. 启动真实 Uvicorn HTTP 服务与真实 PostgresNotificationHub，验证 HTTP 与实时 SSE 行为
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            hub_port = probe.getsockname()[1]
        notifier = PostgresNotificationHub(fixture.settings("api").url.get_secret_value())
        app = importlib.import_module("services.hub-api.app").create_app()
        preview_installation = SimpleNamespace(
            management_origin=f"http://127.0.0.1:{hub_port}", preview_domain="preview.invalid",
        )
        app.state.runtime = SimpleNamespace(
            pools=pools,
            sync_epoch="epoch-a",
            queries=queries,
            notifier=notifier,
            projects=projects_app,
            tasks=tasks_app,
            preview_environments=SimpleNamespace(installation=preview_installation),
        )
        base_url, server, server_thread = _start_uvicorn(app, port=hub_port)

        with ExitStack() as stack:
            stack.callback(notifier.close)
            stack.callback(lambda: (setattr(server, "should_exit", True), server_thread.join(timeout=5.0)))
            http = stack.enter_context(httpx.Client(base_url=base_url, timeout=35.0, trust_env=False))

            owner_hdr = _auth_headers(bearers["sync-owner"])
            outsider_hdr = _auth_headers(bearers["sync-outsider"])
            member_hdr = _auth_headers(bearers["sync-member"])

            # 3.1 旧 /snapshot 彻底删除返回 404；新 /overview 匿名返回 401，无权返回 403，有权返回 200
            anon_snap = http.get(f"/api/projects/{project_id}/snapshot")
            assert anon_snap.status_code == 404, f"匿名旧 /snapshot 预期 404，实际 {anon_snap.status_code}: {anon_snap.text}"
            auth_snap = http.get(f"/api/projects/{project_id}/snapshot", headers=owner_hdr)
            assert auth_snap.status_code == 404, f"已认证旧 /snapshot 预期 404，实际 {auth_snap.status_code}: {auth_snap.text}"
            anon_ov = http.get(f"/api/projects/{project_id}/overview")
            assert anon_ov.status_code == 401, f"匿名访问 /overview 预期 401，实际 {anon_ov.status_code}: {anon_ov.text}"
            out_ov = http.get(f"/api/projects/{project_id}/overview", headers=outsider_hdr)
            assert out_ov.status_code == 403, f"无权访问 /overview 预期 403，实际 {out_ov.status_code}: {out_ov.text}"

            ov_resp = http.get(f"/api/projects/{project_id}/overview", headers=owner_hdr)
            assert ov_resp.status_code == 200, ov_resp.text
            ov_json = ov_resp.json()
            for field in ("stream_id", "cursor", "permission_revision", "project", "available_actions", "counts", "environments"):
                assert field in ov_json, f"/overview 缺少字段 {field}"
            assert ov_json["cursor"] == 1 and ov_json["stream_id"] == after.stream_id
            assert ov_json["project"]["name"] == "Committed" and ov_json["permission_revision"] == 1

            # 3.1b 真实 HTTP 写命令响应头携带 X-CloudHelm-Command-Id 与 X-CloudHelm-Affected-Domains，幂等重放保持一致
            http_rename = http.patch(
                f"/api/projects/{project_id}",
                headers={**owner_hdr, "Idempotency-Key": "sync-http-rename-1"},
                json={"expected_project_revision": 2, "name": "Committed-HTTP"},
            )
            assert http_rename.status_code == 200, http_rename.text
            rename_body = http_rename.json()
            assert http_rename.headers.get("x-cloudhelm-command-id") == rename_body["command_id"], (
                f"响应头 X-CloudHelm-Command-Id 不匹配：{http_rename.headers}"
            )
            rename_domains = (http_rename.headers.get("x-cloudhelm-affected-domains") or "").split(",")
            assert {"overview", "project"}.issubset(set(rename_domains)), (
                f"响应头 X-CloudHelm-Affected-Domains 缺少预期影响域：{rename_domains}"
            )
            http_rename_replay = http.patch(
                f"/api/projects/{project_id}",
                headers={**owner_hdr, "Idempotency-Key": "sync-http-rename-1"},
                json={"expected_project_revision": 2, "name": "Committed-HTTP"},
            )
            assert http_rename_replay.status_code == 200
            assert http_rename_replay.headers.get("x-cloudhelm-command-id") == rename_body["command_id"]
            http_rename_back = http.patch(
                f"/api/projects/{project_id}",
                headers={**owner_hdr, "Idempotency-Key": "sync-http-rename-back"},
                json={"expected_project_revision": 3, "name": "Committed"},
            )
            assert http_rename_back.status_code == 200
            # 把重命名推进同步游标，并记录后续任务创建的项目版本
            post_rename_batch = sync.poll(owner, project_id, after.stream_id, 1, 1)
            assert post_rename_batch.cursor == 3
            assert all("project" in ev.affected_domains and "overview" in ev.affected_domains for ev in post_rename_batch.events)

            # 3.2 HTTP GET /events 对游标越界和 API 重启（epoch 变化）返回 409 snapshot_required
            oob_resp = http.get(
                f"/api/projects/{project_id}/events",
                headers=owner_hdr,
                params={"stream_id": after.stream_id, "after": 999, "permission_revision": 1},
            )
            assert oob_resp.status_code == 409 and oob_resp.json()["code"] == "snapshot_required", (
                f"游标越界预期 409 snapshot_required，实际得到 {oob_resp.status_code}: {oob_resp.text}"
            )
            bad_epoch_resp = http.get(
                f"/api/projects/{project_id}/events",
                headers=owner_hdr,
                params={"stream_id": after.stream_id.replace("epoch-a", "epoch-old"), "after": 3, "permission_revision": 1},
            )
            assert bad_epoch_resp.status_code == 409 and bad_epoch_resp.json()["code"] == "snapshot_required", (
                f"API 重启 epoch 变更预期 409 snapshot_required，实际得到 {bad_epoch_resp.status_code}: {bad_epoch_resp.text}"
            )

            # 3.3 翻页期间新建和删除任务：翻页不重复不漏项，删除任务产生轻量 task.deleted 事件（无内容正文）
            source_ref = _register_sync_source(pools.normal, owner, project_id)
            initial_tasks = []
            for idx in range(5):
                created = _create_draft_task(
                    pools.normal, tasks_app, owner, project_id, 4, source_ref, f"同步分页任务-{idx}", f"init-{idx}",
                )
                initial_tasks.append(created)
                time.sleep(0.01)

            # 同步游标推进到创建 5 个任务之后
            pre_del_batch = sync.poll(owner, project_id, after.stream_id, 3, 1)
            cursor_before_mutation = pre_del_batch.cursor
            assert cursor_before_mutation >= 8

            # 翻页第 1 页（limit=2）
            page1 = http.get(f"/api/projects/{project_id}/tasks", headers=owner_hdr, params={"limit": 2})
            assert page1.status_code == 200, page1.text
            page1_body = page1.json()
            assert len(page1_body["items"]) == 2 and page1_body["next_cursor"] is not None
            seen_ids = [item["task_id"] for item in page1_body["items"]]

            # 翻页期间：新建 1 个任务（更新于第 1 页），并删除位于后续页的 oldest 任务 initial_tasks[0]
            new_during_paging = _create_draft_task(
                pools.normal, tasks_app, owner, project_id, 4, source_ref, "翻页期间新建任务", "during-page-new",
            )
            target_delete = initial_tasks[0]
            deleted = tasks_app.delete(
                owner,
                target_delete.task_id,
                DeleteTaskRequest(
                    expected_version=target_delete.version,
                    expected_control_revision=target_delete.control_revision,
                    expected_input_validity_revision=target_delete.input_validity_revision,
                ),
                idempotency_key="sync-delete-during-paging",
            )
            assert deleted.status_code == 200 and deleted.body.outcome == "deleted", deleted.body

            # 继续沿 next_cursor 翻到底部
            cursor_tok = page1_body["next_cursor"]
            while cursor_tok is not None:
                resp = http.get(
                    f"/api/projects/{project_id}/tasks",
                    headers=owner_hdr,
                    params={"limit": 2, "after": cursor_tok},
                )
                assert resp.status_code == 200, resp.text
                body = resp.json()
                seen_ids.extend(item["task_id"] for item in body["items"])
                cursor_tok = body["next_cursor"]

            assert len(seen_ids) == len(set(seen_ids)), f"翻页出现重复任务 ID：{seen_ids}"
            expected_remaining_initial = {t.task_id for t in initial_tasks[1:]}
            assert expected_remaining_initial == set(seen_ids), (
                f"翻页漏项或包含已删除任务：actual={seen_ids}, expected={expected_remaining_initial}"
            )
            assert target_delete.task_id not in seen_ids, "已删除任务不应出现在后续分页中"
            assert new_during_paging.task_id not in seen_ids, "新创建任务不应破坏已有向后游标"

            # 核对 task.deleted 轻量同步事件与无内容正文约束
            del_batch = sync.poll(owner, project_id, after.stream_id, cursor_before_mutation, 1)
            deleted_events = [
                ev for ev in del_batch.events
                if ev.aggregate_kind == "task" and ev.aggregate_id == target_delete.task_id and ev.event_type == "task.deleted"
            ]
            assert len(deleted_events) == 1, f"未收到预期的轻量 task.deleted 事件：{del_batch.events}"
            dumped_ev = deleted_events[0].model_dump(mode="json")
            assert set(dumped_ev.keys()) == {
                "cursor", "event_id", "project_id", "aggregate_kind",
                "aggregate_id", "aggregate_version", "event_type", "schema_version",
                "affected_domains", "affected_binding_ids",
            }
            assert set(deleted_events[0].affected_domains) == {"deliveries", "inbox", "overview", "tasks"}
            assert deleted_events[0].affected_binding_ids == ()
            assert "payload" not in dumped_ev and "敏感正文哨兵" not in json.dumps(dumped_ev, ensure_ascii=False)

            # 3.3b 验证环境类同步事件携带精准 affected_domains 与 affected_binding_ids
            class _EnvConfigEventPayload(Contract):
                binding_id: str
                summary: str

            with UnitOfWork(pools.normal) as uow:
                append_event(
                    uow.connection,
                    command_id=rename_body["command_id"],
                    project_id=project_id,
                    aggregate_kind="delivery_config",
                    aggregate_id="binding-sync-demo",
                    aggregate_version=1,
                    event_type="delivery.config_needed",
                    schema_version="deployment-prepare-r1",
                    payload=_EnvConfigEventPayload(
                        binding_id="binding-sync-demo",
                        summary="敏感正文哨兵-不应外泄",
                    ),
                )
            env_batch = sync.poll(owner, project_id, after.stream_id, del_batch.cursor, 1)
            env_events = [ev for ev in env_batch.events if ev.aggregate_kind == "delivery_config"]
            assert len(env_events) == 1
            assert set(env_events[0].affected_domains) == {"deliveries", "deployments", "environments", "inbox", "overview"}
            assert env_events[0].affected_binding_ids == ("binding-sync-demo",)
            assert "敏感正文哨兵" not in json.dumps(env_events[0].model_dump(mode="json"), ensure_ascii=False)

            # 3.4 实时 SSE 接收增量 batch（含 task.deleted 轻量帧，无正文）与 SSE reset
            sse_cursor = env_batch.cursor
            extra_task = _create_draft_task(
                pools.normal, tasks_app, owner, project_id, 4, source_ref, "实时推送待删任务", "live-del",
            )
            sse_received: list[tuple[str, dict]] = []
            sse_ready = threading.Event()

            def _stream_until_reset() -> None:
                with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as s_http:
                    with s_http.stream(
                        "GET",
                        f"/api/projects/{project_id}/events",
                        headers=owner_hdr,
                        params={"stream_id": after.stream_id, "after": sse_cursor, "permission_revision": 1},
                    ) as resp:
                        assert resp.status_code == 200
                        for ev_name, payload in _iter_sse_events(resp):
                            sse_received.append((ev_name, payload))
                            sse_ready.set()
                            if ev_name == "reset":
                                break

            reset_thread = threading.Thread(target=_stream_until_reset, daemon=True)
            reset_thread.start()
            assert sse_ready.wait(timeout=5.0), "SSE 首帧未到达"
            # 删除任务，触发实时 batch，再推进 retained_from 模拟游标过期触发 SSE reset
            del2 = tasks_app.delete(
                owner,
                extra_task.task_id,
                DeleteTaskRequest(
                    expected_version=extra_task.version,
                    expected_control_revision=extra_task.control_revision,
                    expected_input_validity_revision=extra_task.input_validity_revision,
                ),
                idempotency_key="sync-delete-live",
            )
            assert del2.status_code == 200
            time.sleep(0.3)
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(streams)
                    .where(streams.c.project_id == project_id)
                    .values(
                        last_cursor=streams.c.last_cursor + 5,
                        retained_from=streams.c.last_cursor + 5,
                    )
                )
                uow.connection.execute(
                    text("SELECT pg_notify(:ch, :pid)"),
                    {"ch": SYNC_EVENTS_CHANNEL, "pid": project_id},
                )
            reset_thread.join(timeout=8.0)
            assert not reset_thread.is_alive(), "SSE 未因游标过期发出 reset 并结束"
            assert any(name == "reset" and data.get("code") == "snapshot_required" for name, data in sse_received), (
                f"SSE 未收到 reset snapshot_required：{sse_received}"
            )
            batch_text = json.dumps(sse_received, ensure_ascii=False)
            assert "task.deleted" in batch_text and "payload" not in batch_text and "敏感正文哨兵" not in batch_text

            # 恢复 retained_from 以便继续后续权限与停用测试
            with UnitOfWork(admin) as uow:
                uow.connection.execute(
                    update(streams).where(streams.c.project_id == project_id).values(retained_from=0)
                )

            # 3.5 权限变更与撤销：授权 member -> 订阅 SSE -> 修改/撤销权限触发 409 authorization_changed 与 SSE access_revoked -> 重拉 /overview 重建可见范围
            ov_before_grant = queries.overview(owner, project_id)
            granted = projects_app.grant_role(
                owner,
                project_id,
                GrantProjectRoleRequest(
                    expected_project_revision=ov_before_grant.project.revision,
                    expected_permission_revision=ov_before_grant.permission_revision,
                    user_id="sync-member",
                    role="reviewer",
                    actions=("resource.read",),
                ),
                idempotency_key="sync-grant-member",
            )
            assert granted.status_code == 200, granted.body
            member_binding_id = granted.body.role_binding.binding_id
            perm_rev_after_grant = granted.body.project.permission_revision
            assert perm_rev_after_grant == ov_before_grant.permission_revision + 1

            # owner 携带旧 permission_revision 调用 /events 返回 409 authorization_changed
            stale_perm_resp = http.get(
                f"/api/projects/{project_id}/events",
                headers=owner_hdr,
                params={
                    "stream_id": ov_before_grant.stream_id,
                    "after": ov_before_grant.cursor,
                    "permission_revision": ov_before_grant.permission_revision,
                },
            )
            assert stale_perm_resp.status_code == 409 and stale_perm_resp.json()["code"] == "authorization_changed", (
                f"权限修订过期预期 409 authorization_changed，实际得到 {stale_perm_resp.status_code}: {stale_perm_resp.text}"
            )
            expect_code(
                lambda: sync.poll(
                    owner, project_id, ov_before_grant.stream_id,
                    ov_before_grant.cursor, ov_before_grant.permission_revision,
                ),
                "authorization_changed",
            )

            # member 打开 /overview 与实时 SSE 订阅，随后撤销其角色绑定，验证立即收到 access_revoked
            member_ov = http.get(f"/api/projects/{project_id}/overview", headers=member_hdr)
            assert member_ov.status_code == 200, member_ov.text
            m_ov = member_ov.json()
            assert m_ov["permission_revision"] == perm_rev_after_grant
            assert m_ov["available_actions"] == ["resource.read"]

            revoke_events: list[tuple[str, dict]] = []
            member_ready = threading.Event()

            def _member_sse() -> None:
                with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as m_http:
                    with m_http.stream(
                        "GET",
                        f"/api/projects/{project_id}/events",
                        headers=member_hdr,
                        params={
                            "stream_id": m_ov["stream_id"],
                            "after": m_ov["cursor"],
                            "permission_revision": m_ov["permission_revision"],
                        },
                    ) as resp:
                        assert resp.status_code == 200
                        for ev_name, payload in _iter_sse_events(resp):
                            revoke_events.append((ev_name, payload))
                            member_ready.set()
                            if ev_name in {"access_revoked", "reset"}:
                                break

            member_thread = threading.Thread(target=_member_sse, daemon=True)
            member_thread.start()
            assert member_ready.wait(timeout=5.0), "member SSE 首帧未到达"

            revoked = projects_app.revoke_role(
                owner,
                project_id,
                RevokeProjectRoleRequest(
                    expected_project_revision=granted.body.project.revision,
                    expected_permission_revision=perm_rev_after_grant,
                    binding_id=member_binding_id,
                ),
                idempotency_key="sync-revoke-member",
            )
            assert revoked.status_code == 200, revoked.body
            member_thread.join(timeout=8.0)
            assert not member_thread.is_alive(), "撤权后 member SSE 未立即关闭"
            assert any(name == "access_revoked" for name, _ in revoke_events), (
                f"撤权后未收到 SSE access_revoked：{revoke_events}"
            )
            assert http.get(f"/api/projects/{project_id}/overview", headers=member_hdr).status_code == 403

            # owner 重拉 /overview 重建可见范围（拿到最新 permission_revision），重新订阅有效
            rebuilt_ov = http.get(f"/api/projects/{project_id}/overview", headers=owner_hdr)
            assert rebuilt_ov.status_code == 200
            rebuilt = rebuilt_ov.json()
            assert rebuilt["permission_revision"] == revoked.body.project.permission_revision

            # 3.6 停用用户后立即拒绝（既有 SSE 收到 access_revoked，新请求返回 401）
            regranted = projects_app.grant_role(
                owner,
                project_id,
                GrantProjectRoleRequest(
                    expected_project_revision=rebuilt["project"]["revision"],
                    expected_permission_revision=rebuilt["permission_revision"],
                    user_id="sync-member",
                    role="reviewer",
                    actions=("resource.read",),
                ),
                idempotency_key="sync-regrant-member",
            )
            assert regranted.status_code == 200
            rebuilt_member = http.get(f"/api/projects/{project_id}/overview", headers=member_hdr).json()
            disable_events: list[tuple[str, dict]] = []
            disable_ready = threading.Event()

            def _member_disable_sse() -> None:
                with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as m_http:
                    with m_http.stream(
                        "GET",
                        f"/api/projects/{project_id}/events",
                        headers=member_hdr,
                        params={
                            "stream_id": rebuilt_member["stream_id"],
                            "after": rebuilt_member["cursor"],
                            "permission_revision": rebuilt_member["permission_revision"],
                        },
                    ) as resp:
                        assert resp.status_code == 200
                        for ev_name, payload in _iter_sse_events(resp):
                            disable_events.append((ev_name, payload))
                            disable_ready.set()
                            if ev_name in {"access_revoked", "reset"}:
                                break

            disable_thread = threading.Thread(target=_member_disable_sse, daemon=True)
            disable_thread.start()
            assert disable_ready.wait(timeout=5.0), "停用测试 SSE 首帧未到达"
            maintenance.disable_user(DisableUserRequest(user_id="sync-member"))
            disable_thread.join(timeout=8.0)
            assert not disable_thread.is_alive(), "停用用户后 SSE 未立即关闭"
            assert any(name == "access_revoked" for name, _ in disable_events), (
                f"停用用户后未收到 access_revoked：{disable_events}"
            )
            assert http.get(f"/api/projects/{project_id}/overview", headers=member_hdr).status_code == 401
            expect_code(
                lambda: sync.poll(
                    member, project_id, rebuilt_member["stream_id"],
                    rebuilt_member["cursor"], rebuilt_member["permission_revision"],
                ),
                "authentication_failed",
            )

        # 4. 零客户端连接与零监听订阅时，后台写操作与事件追加照常提交推进
        with UnitOfWork(pools.control) as uow:
            event_count_before_bg = uow.connection.scalar(select(func.count()).select_from(event_log))
            outbox_pending_before_bg = uow.connection.scalar(
                select(func.count()).select_from(outbox).where(outbox.c.dispatched_at.is_(None))
            )
        bg_ov = queries.overview(owner, project_id)
        bg_rename = projects_app.rename(
            owner,
            project_id,
            RenameProjectRequest(expected_project_revision=bg_ov.project.revision, name="Offline-Progressed"),
            idempotency_key="sync-bg-rename",
        )
        assert bg_rename.status_code == 200
        bg_task = _create_draft_task(
            pools.normal,
            tasks_app,
            owner,
            project_id,
            bg_rename.body.project.revision,
            source_ref,
            "零客户端后台任务",
            "bg-task",
        )
        with UnitOfWork(pools.control) as uow:
            event_count_after_bg = uow.connection.scalar(select(func.count()).select_from(event_log))
            outbox_pending_after_bg = uow.connection.scalar(
                select(func.count()).select_from(outbox).where(outbox.c.dispatched_at.is_(None))
            )
        assert event_count_after_bg >= event_count_before_bg + 2, "零客户端时后台事件未正常提交"
        assert outbox_pending_after_bg >= outbox_pending_before_bg + 2, "零客户端时 outbox 未追加"
        bg_batch = sync.poll(owner, project_id, bg_ov.stream_id, bg_ov.cursor, bg_ov.permission_revision)
        assert any(ev.aggregate_id == bg_task.task_id for ev in bg_batch.events), "后台新提交事件未正常可拉取"
        final_ov = queries.overview(owner, project_id)
        assert final_ov.project.name == "Offline-Progressed" and final_ov.cursor == bg_batch.cursor

        return {
            "migration": fixture.baseline.business_revision,
            "import_boundary": import_boundary,
            "legacy_snapshot_removed_404": True,
            "repeatable_read_overview": True,
            "dispatch_rollback": True,
            "concurrent_dedup": True,
            "cursor_reset_and_sse": True,
            "paging_with_create_and_delete": True,
            "lightweight_task_deleted_event": True,
            "permission_change_and_revoke": True,
            "user_disable_revocation": True,
            "zero_client_background_progress": True,
        }
    finally:
        pools.dispose()
        admin.dispose()


def main() -> int:
    started = datetime.now(UTC).isoformat()
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            db_port = probe.getsockname()[1]
        with database_fixture(port=db_port) as fixture:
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
        "method": SYNC_SCHEMA,
        "status": "passed",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        **result,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
