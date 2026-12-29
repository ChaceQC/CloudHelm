"""会话级流式日志与工作区摘要验证：25 秒空闲实测、活跃流与消息/停止/撤权、任务摘要 1 vs 8 工作区对比。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime
import importlib
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.connection import create_engine_from_settings
from database.notifications import AGENT_STREAM_CHANNEL, PostgresNotificationHub, notify_in_uow
from database.uow import UnitOfWork
from modules.agent_runtime.subagents import SubagentGateway
from modules.agent_runtime.tables import agent_run_stream_chunks, agent_sessions
from modules.collaboration.task_entry import TaskAgentApplication
from modules.workspaces.workspace_views import read_task_workspace_descriptor
from modules.collaboration.application import TaskApplication
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.projects.commands import ProjectApplication
from modules.orchestration.deployment_adoption import create_project_task
from modules.projects.tables import projects
from modules.queries.application import QueryApplication
from modules.workspaces.application import WorkspaceApplication
from modules.workspaces.tables import current_workspaces as workspaces_tbl
from packages.contracts.agent.sessions import (
    AGENT_SESSION_STREAM_SCHEMA_REVISION,
    SendSessionMessageRequest,
    StartTaskAgentRequest,
    StopAgentSessionRequest,
)
from packages.contracts.agent.subagents import AgentSpawnRequest
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.tasks.requests import CancelTaskRequest
from packages.contracts.workspaces.candidates import workspace_runtime_scope_id
from packages.contracts.workspaces.git import WorkspaceBinding
from packages.contracts.workspaces.requests import MaterializeWorkspaceRequest
from tests.fixtures.hub import guard
from tests.fixtures.task_project import PROJECT, task_project
from tests.fixtures.workspace import engineering, execute, workspace_guard
from tests.integration.queries._support import (
    API_SCHEMA,
    DualPoolAuditProbe,
    iter_sse_events,
    reserve_free_port,
    start_uvicorn,
    stop_uvicorn,
)


def _append_chunk_in_tx(engine, session_id: str, run_id: str, seq: int, text_value: str) -> float:
    """用独立事务写入单条展示日志片段并通过 pg_notify 唤醒会话流订阅者，返回提交完成时间戳。"""
    with UnitOfWork(engine) as uow:
        session_seq = int(
            uow.connection.scalar(
                update(agent_sessions)
                .where(agent_sessions.c.session_id == session_id)
                .values(last_stream_seq=agent_sessions.c.last_stream_seq + 1)
                .returning(agent_sessions.c.last_stream_seq)
            )
        )
        uow.connection.execute(
            pg_insert(agent_run_stream_chunks).values(
                run_id=run_id,
                seq=seq,
                session_id=session_id,
                session_seq=session_seq,
                kind="text_delta",
                payload_json={"text": text_value},
            ).on_conflict_do_nothing()
        )
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, run_id)
        notify_in_uow(uow.connection, AGENT_STREAM_CHANNEL, session_id)
    return time.perf_counter()


def run_stream_and_workspace_queries(fixture, hub) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    maintenance = IdentityMaintenance(admin)
    projects_app = ProjectApplication(hub.api.normal)
    registry_module = importlib.import_module("modules.execution.engineering_registry")

    try:
        maintenance.create_user(CreateUserRequest(user_id="stream-reader", display_name="日志订阅成员"))
        reader_cred = fixture.runtime_dir / "stream-reader-session"
        maintenance.issue_session(IssueSessionRequest(user_id="stream-reader", credential_file=str(reader_cred)))
        reader_bearer = SecretStr(Path(reader_cred).read_text(encoding="utf-8").strip())
        owner_bearer = SecretStr((fixture.runtime_dir / "owner-session").read_text(encoding="utf-8").strip())
        with UnitOfWork(hub.api.control) as uow:
            reader_actor = authenticate_current(uow, reader_bearer)

        with task_project(hub) as body, engineering(hub) as executor:
            # 1) 创建任务 1 并启动主会话的一轮保持 queued 的真实 AgentRun
            created_main = create_project_task(hub.agents, hub.actor, PROJECT, body, "stream-main-task")
            worker_tasks = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
            assert worker_tasks.run_initial(created_main.task.command_id).outcome == "ready"
            main_task = hub.tasks.query(hub.actor, created_main.task.task_id)
            main_item = main_task.work_items[0]
            code, run_res = hub.agents.start(
                hub.actor,
                main_task.task_id,
                StartTaskAgentRequest(**guard(main_task), work_item_id=main_item.work_item_id),
                idempotency_key="stream-start-run",
            )
            assert code == 202, run_res
            session_id = run_res.session_id
            run_id = run_res.run_id
            assert session_id and run_id, run_res

            # 创建任务 2（仅用于第 2 秒并发控制命令 POST /cancel，避免改动被测任务的 run）
            created_cancel_target = create_project_task(hub.agents, hub.actor, PROJECT, body, "stream-cancel-target")
            cancel_task_id = created_cancel_target.task.task_id
            cancel_task_view = hub.tasks.query(hub.actor, cancel_task_id)

            # 创建带真实 descriptor_reader 的 TaskAgentApplication
            agents_with_desc = TaskAgentApplication(
                hub.api.normal,
                hub.api.control,
                hub.client,
                descriptor_reader=read_task_workspace_descriptor,
            )

            # ---- 2.1 空闲 25 秒日志 SSE + 第 2 秒并发控制命令（复刻 baseline.md 口径）----
            hub_port = reserve_free_port()
            notifier = PostgresNotificationHub(fixture.settings("api").url.get_secret_value())
            app = importlib.import_module("services.hub-api.app").create_app()
            auth = importlib.import_module("services.hub-api.auth")
            app.state.runtime = SimpleNamespace(
                pools=hub.api,
                client=hub.client,
                projects=projects_app,
                tasks=hub.tasks,
                agents=agents_with_desc,
                queries=QueryApplication(hub.api.normal, "stream-epoch"),
                notifier=notifier,
                sync_epoch="stream-epoch",
                preview_environments=SimpleNamespace(
                    installation=SimpleNamespace(
                        management_origin=f"http://127.0.0.1:{hub_port}",
                        preview_domain="preview.invalid",
                    ),
                ),
            )
            # 按 baseline.md 口径：空闲测量时直接传入夹具已认证的项目所有者，保留完整业务授权检查。
            app.dependency_overrides[auth.normal_actor] = lambda: hub.actor
            app.dependency_overrides[auth.control_actor] = lambda: hub.actor

            base_url, _, server, server_thread = start_uvicorn(app, port=hub_port)
            probe = DualPoolAuditProbe(hub.api.normal, hub.api.control, admin)

            concurrent_cmd_result: dict[str, object] = {}

            with ExitStack() as stack:
                stack.callback(notifier.close)
                stack.callback(stop_uvicorn, server, server_thread)
                stack.enter_context(patch.object(registry_module, "EngineeringRegistry", return_value=executor.registry))
                stack.enter_context(patch.object(registry_module, "load_registration", return_value=None))

                # 在 t=2s 并发发送一条真实走 control 池的取消命令，并精准扣除该并发控制命令自身的统计量，
                # 以同时证明：（a）日志 SSE 自身占用 control 池 SQL 严格为 0；（b）并发控制命令迅速完成不阻塞。
                def _fire_concurrent_control_cmd() -> None:
                    time.sleep(2.0)
                    cmd_t0 = time.perf_counter()
                    with probe._lock:
                        ctrl_sql_before = probe._counters["control"].sql_count
                        ctrl_tx_before = probe._counters["control"].tx_count
                    with httpx.Client(base_url=base_url, timeout=5.0, trust_env=False) as c_http:
                        resp = c_http.post(
                            f"/api/tasks/{cancel_task_id}/cancel",
                            headers={
                                "X-CloudHelm-Api-Schema": API_SCHEMA,
                                "Idempotency-Key": "stream-concurrent-cancel",
                            },
                            json=CancelTaskRequest(
                                expected_version=cancel_task_view.version,
                                expected_control_revision=cancel_task_view.control_revision,
                                cancel_reason="stream_concurrent_control_probe",
                            ).model_dump(mode="json"),
                        )
                    elapsed_ms = (time.perf_counter() - cmd_t0) * 1000.0
                    with probe._lock:
                        ctrl_sql_after = probe._counters["control"].sql_count
                        ctrl_tx_after = probe._counters["control"].tx_count
                    concurrent_cmd_result.update({
                        "status_code": resp.status_code,
                        "latency_ms": round(elapsed_ms, 2),
                        "cmd_control_sql": ctrl_sql_after - ctrl_sql_before,
                        "cmd_control_tx": ctrl_tx_after - ctrl_tx_before,
                    })

                cmd_thread = threading.Thread(target=_fire_concurrent_control_cmd, daemon=True)
                idle_frames: list[tuple[str, dict]] = []
                with probe.measure() as idle_raw:
                    cmd_thread.start()
                    with httpx.Client(base_url=base_url, timeout=40.0, trust_env=False) as http:
                        with http.stream(
                            "GET",
                            f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/stream",
                            headers={"X-CloudHelm-Api-Schema": API_SCHEMA},
                        ) as resp:
                            assert resp.status_code == 200, resp.status_code
                            for ev_name, payload in iter_sse_events(resp):
                                idle_frames.append((ev_name, payload))
                    cmd_thread.join(timeout=5.0)

                assert not cmd_thread.is_alive(), "并发控制命令线程未完成"
                assert concurrent_cmd_result["status_code"] == 202, concurrent_cmd_result
                assert float(concurrent_cmd_result["latency_ms"]) < 2000.0, (
                    f"空闲日志订阅期间并发控制命令耗时过长：{concurrent_cmd_result}"
                )

                # 计算空闲日志流自身的精确指标（扣除 t=2s 并发控制命令在 control 池的 SQL 与事务及审计）
                # 说明：cancel 命令自身写 2 条审计行（resource.read + task.command）；此处一并记录含与不含的数值。
                sse_control_sql = int(idle_raw["control"]["sql_count"]) - int(concurrent_cmd_result["cmd_control_sql"])
                sse_normal_sql = int(idle_raw["normal"]["sql_count"])
                sse_normal_tx = int(idle_raw["normal"]["tx_count"])
                total_sql_all = int(idle_raw["total_sql"])
                total_audit_all = int(idle_raw["audit_rows_added"])

                assert sse_control_sql == 0, f"日志 SSE 不应占用 control 池，实际 SQL={sse_control_sql}"
                assert float(idle_raw["wall_seconds"]) >= 24.0, f"空闲 SSE 未保持完整 25 秒：{idle_raw['wall_seconds']}s"
                assert sse_normal_tx <= 10, f"25 秒空闲日志事务数超标：{sse_normal_tx} > 10"
                assert sse_normal_sql <= 120, f"25 秒空闲日志 SQL 数超标：{sse_normal_sql} > 120"
                assert total_audit_all <= 25, f"25 秒空闲日志审计行数超标：{total_audit_all} > 25"
                assert all(ev == "status" for ev, _ in idle_frames) and len(idle_frames) >= 1, idle_frames
                assert idle_frames[0][1].get("schema_revision") == AGENT_SESSION_STREAM_SCHEMA_REVISION, idle_frames[0]
                assert idle_frames[0][1].get("session_id") == session_id, idle_frames[0]

                idle_metrics = {
                    "wall_seconds": idle_raw["wall_seconds"],
                    "sse_batches_tx": sse_normal_tx,
                    "sse_normal_sql": sse_normal_sql,
                    "sse_control_sql": sse_control_sql,
                    "total_sql_including_concurrent_cmd": total_sql_all,
                    "total_tx_ms": idle_raw["normal"]["tx_ms_total"],
                    "avg_tx_ms": idle_raw["normal"]["tx_ms_avg"],
                    "checkout_wait_ms_total": idle_raw["normal"]["checkout_wait_ms_total"],
                    "checkout_wait_ms_max": idle_raw["normal"]["checkout_wait_ms_max"],
                    "audit_rows_added": total_audit_all,
                    "frames_received": len(idle_frames),
                    "concurrent_control_command": concurrent_cmd_result,
                }

                # ---- 2.2 活跃日志 SSE、断线补读与撤权停发（切换为真实 Bearer 鉴权）----
                app.dependency_overrides.clear()
                with UnitOfWork(hub.api.normal) as uow:
                    proj_rev = int(uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT)))
                    perm_rev = QueryApplication(hub.api.normal, "stream-epoch").overview(hub.actor, PROJECT).permission_revision
                granted = projects_app.grant_role(
                    hub.actor,
                    PROJECT,
                    GrantProjectRoleRequest(
                        expected_project_revision=proj_rev,
                        expected_permission_revision=perm_rev,
                        user_id="stream-reader",
                        role="developer",
                        actions=("resource.read", "operation.query"),
                    ),
                    idempotency_key="stream-grant-reader",
                )
                assert granted.status_code == 200, granted.body
                reader_binding_id = granted.body.role_binding.binding_id
                reader_headers = {
                    "Authorization": "Bearer " + reader_bearer.get_secret_value(),
                    "X-CloudHelm-Api-Schema": API_SCHEMA,
                }
                owner_headers = {
                    "Authorization": "Bearer " + owner_bearer.get_secret_value(),
                    "X-CloudHelm-Api-Schema": API_SCHEMA,
                }

                # 2.2a 活跃写入 6 条日志：测首条可见延迟 < 1.5s 且按 seq 1..6 顺序无漏
                active_chunks: list[dict] = []
                first_chunk_at: list[float] = []
                stream_ready = threading.Event()
                stop_active = threading.Event()

                def _consume_active() -> None:
                    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as s_http:
                        with s_http.stream(
                            "GET",
                            f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/stream",
                            headers=reader_headers,
                        ) as resp:
                            assert resp.status_code == 200
                            for ev_name, payload in iter_sse_events(resp):
                                if ev_name == "status":
                                    stream_ready.set()
                                elif ev_name == "chunk":
                                    if not first_chunk_at:
                                        first_chunk_at.append(time.perf_counter())
                                    active_chunks.append(payload)
                                    if len(active_chunks) >= 6:
                                        stop_active.set()
                                        break

                t_active = threading.Thread(target=_consume_active, daemon=True)
                t_active.start()
                assert stream_ready.wait(timeout=5.0), "活跃会话流 SSE 首帧超时"
                first_write_ts = _append_chunk_in_tx(hub.worker.normal, session_id, run_id, 1, "chunk-1")
                for seq in range(2, 7):
                    _append_chunk_in_tx(hub.worker.normal, session_id, run_id, seq, f"chunk-{seq}")
                assert stop_active.wait(timeout=8.0), f"未在超时内收齐 6 条日志：{active_chunks}"
                t_active.join(timeout=5.0)
                first_chunk_latency_s = first_chunk_at[0] - first_write_ts
                assert first_chunk_latency_s < 1.5, f"首条日志可见延迟过高：{first_chunk_latency_s:.3f}s >= 1.5s"
                assert [c["seq"] for c in active_chunks] == [1, 2, 3, 4, 5, 6], active_chunks
                assert all(
                    c.get("schema_revision") == AGENT_SESSION_STREAM_SCHEMA_REVISION
                    and c.get("session_id") == session_id
                    and c.get("run_id") == run_id
                    for c in active_chunks
                ), active_chunks

                # 2.2b 断线重连补读 ?after=3，追加 7..8 并通过 POST /messages 入队消息验证实时推送
                # 2.2c 订阅活跃期间撤销权限，再追加 9..10，验证收到 access_revoked 且撤权后 0 条日志帧
                resume_chunks: list[dict] = []
                revoke_frames: list[tuple[str, dict]] = []
                caught_up_8 = threading.Event()
                saw_pending_input = threading.Event()
                revoked_done = threading.Event()
                revoked_at_seq_count: list[int] = []

                def _consume_resume_and_revoke() -> None:
                    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as s_http:
                        with s_http.stream(
                            "GET",
                            f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/stream",
                            headers=reader_headers,
                            params={"after": 3},
                        ) as resp:
                            assert resp.status_code == 200
                            for ev_name, payload in iter_sse_events(resp):
                                if ev_name == "chunk":
                                    resume_chunks.append(payload)
                                    if len(resume_chunks) >= 5:
                                        caught_up_8.set()
                                elif ev_name == "status":
                                    if int(payload.get("pending_input_count") or 0) >= 1:
                                        saw_pending_input.set()
                                elif ev_name == "access_revoked":
                                    revoke_frames.append((ev_name, payload))
                                    revoked_at_seq_count.append(len(resume_chunks))
                                    revoked_done.set()
                                    break

                t_resume = threading.Thread(target=_consume_resume_and_revoke, daemon=True)
                t_resume.start()
                time.sleep(0.2)
                _append_chunk_in_tx(hub.worker.normal, session_id, run_id, 7, "chunk-7")
                _append_chunk_in_tx(hub.worker.normal, session_id, run_id, 8, "chunk-8")
                assert caught_up_8.wait(timeout=8.0), f"断线补读未收齐 4..8：{resume_chunks}"
                assert [c["seq"] for c in resume_chunks] == [4, 5, 6, 7, 8], resume_chunks

                # 在活跃会话流订阅期间发送一条排队消息，验证 POST /messages 受理并实时推送 pending_inputs
                cur_main = hub.tasks.query(hub.actor, main_task.task_id)
                with httpx.Client(base_url=base_url, timeout=5.0, trust_env=False) as o_http:
                    msg_resp = o_http.post(
                        f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/messages",
                        headers={**owner_headers, "Idempotency-Key": "stream-queue-message"},
                        json=SendSessionMessageRequest(
                            **guard(cur_main),
                            content="补充流式验证排队说明",
                            mode="queue",
                        ).model_dump(mode="json"),
                    )
                assert msg_resp.status_code == 202 and msg_resp.json()["state"] == "queued", (
                    msg_resp.status_code, msg_resp.text,
                )
                assert saw_pending_input.wait(timeout=5.0), "POST /messages 后会话流未实时推送 pending_inputs"

                # 撤销权限 -> 立即触发 access_revoked，之后继续写 9..10 必须 0 条送达
                revoked = projects_app.revoke_role(
                    hub.actor,
                    PROJECT,
                    RevokeProjectRoleRequest(
                        expected_project_revision=granted.body.project.revision,
                        expected_permission_revision=granted.body.project.permission_revision,
                        binding_id=reader_binding_id,
                    ),
                    idempotency_key="stream-revoke-reader",
                )
                assert revoked.status_code == 200, revoked.body
                assert revoked_done.wait(timeout=8.0), "撤权后会话流 SSE 未收到 access_revoked"
                t_resume.join(timeout=5.0)
                _append_chunk_in_tx(hub.worker.normal, session_id, run_id, 9, "chunk-9-after-revoke")
                _append_chunk_in_tx(hub.worker.normal, session_id, run_id, 10, "chunk-10-after-revoke")
                assert len(revoke_frames) == 1 and revoke_frames[0][0] == "access_revoked"
                assert [c["seq"] for c in resume_chunks] == [4, 5, 6, 7, 8], "撤权后不得收到后续日志帧"

                # 撤权后新连接立即 403，随后由所有者通过 POST /stop 停止该会话的排队执行与待消费消息
                with httpx.Client(base_url=base_url, timeout=5.0, trust_env=False) as s_http:
                    denied_stream = s_http.get(
                        f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/stream",
                        headers=reader_headers,
                    )
                    assert denied_stream.status_code == 403, denied_stream.status_code

                    cur_main_stop = hub.tasks.query(hub.actor, main_task.task_id)
                    stop_resp = s_http.post(
                        f"/api/tasks/{main_task.task_id}/agent-sessions/{session_id}/stop",
                        headers={**owner_headers, "Idempotency-Key": "stream-stop-session"},
                        json=StopAgentSessionRequest(
                            **guard(cur_main_stop),
                            reason="会话流测试完成并停止排队执行",
                        ).model_dump(mode="json"),
                    )
                assert stop_resp.status_code == 200 and stop_resp.json()["state"] == "stopped", (
                    stop_resp.status_code, stop_resp.text,
                )

                # ---- 2.3 任务摘要 1 个工作区 vs 8 个工作区测量（主工作区 + 7 个动态写代码子 Agent 工作区）----
                # 切回已认证所有者覆盖，确保聚焦于 agent-summary 自身业务 SQL 与权限查询
                app.dependency_overrides[auth.normal_actor] = lambda: hub.actor
                app.dependency_overrides[auth.control_actor] = lambda: hub.actor
                with hub.api.control.connect() as db:
                    latest_proj_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == PROJECT)))
                body_ws = body.model_copy(update={"expected_project_revision": latest_proj_rev})

                # 创建任务 A（1 个工作区：通过 agents.start 自动建主工作区并真实物化到磁盘）
                t1_created = create_project_task(hub.agents, hub.actor, PROJECT, body_ws, "stream-ws1-task")
                t1_id = t1_created.task.task_id
                assert worker_tasks.run_initial(t1_created.task.command_id).outcome == "ready"
                t1_view = hub.tasks.query(hub.actor, t1_id)
                st1_code, st1_res = hub.agents.start(
                    hub.actor,
                    t1_id,
                    StartTaskAgentRequest(**guard(t1_view), work_item_id=t1_view.work_items[0].work_item_id),
                    idempotency_key="stream-ws1-start",
                )
                assert st1_code == 202, st1_res
                with hub.api.control.connect() as db:
                    ws1_binding = WorkspaceBinding.model_validate(
                        db.scalars(select(workspaces_tbl.c.binding_json).where(workspaces_tbl.c.task_id == t1_id)).one()
                    )
                execute(
                    hub,
                    executor,
                    hub.spaces.materialize(
                        hub.actor,
                        ws1_binding.workspace_id,
                        MaterializeWorkspaceRequest(**workspace_guard(hub, ws1_binding, t1_created.input_set_ref)),
                        idempotency_key="stream-ws1-mat",
                    ),
                )

                # 创建任务 B（1 个主工作区 + 通过 agent_spawn 动态派生 7 个隔离写代码子 Agent，共真实物化 8 个工作区）
                t8_created = create_project_task(hub.agents, hub.actor, PROJECT, body_ws, "stream-ws8-task")
                t8_id = t8_created.task.task_id
                assert worker_tasks.run_initial(t8_created.task.command_id).outcome == "ready"
                t8_view = hub.tasks.query(hub.actor, t8_id)
                st8_code, st8_res = hub.agents.start(
                    hub.actor,
                    t8_id,
                    StartTaskAgentRequest(**guard(t8_view), work_item_id=t8_view.work_items[0].work_item_id),
                    idempotency_key="stream-ws8-start-primary",
                )
                assert st8_code == 202 and st8_res.run_id, (st8_code, st8_res)
                with hub.api.control.connect() as db:
                    t8_primary_ws = WorkspaceBinding.model_validate(
                        db.scalars(select(workspaces_tbl.c.binding_json).where(
                            workspaces_tbl.c.task_id == t8_id,
                            workspaces_tbl.c.work_item_id == t8_view.work_items[0].work_item_id,
                        )).one()
                    )
                execute(
                    hub,
                    executor,
                    hub.spaces.materialize(
                        hub.actor,
                        t8_primary_ws.workspace_id,
                        MaterializeWorkspaceRequest(**workspace_guard(hub, t8_primary_ws, t8_created.input_set_ref)),
                        idempotency_key="stream-ws8-mat-primary",
                    ),
                )

                subagent_gw = SubagentGateway(
                    hub.worker.normal,
                    hub.client,
                    subagent_bridge=executor.subagent_bridge(),
                )
                for idx in range(1, 8):
                    spawn_res = subagent_gw.spawn(
                        st8_res.run_id,
                        f"stream-ws8-spawn-{idx}",
                        AgentSpawnRequest(
                            title=f"模块 {idx} 写代码子代理",
                            goal=f"负责第 {idx} 个模块改动",
                            access_mode="write_isolated",
                            writable_globs=(f"site/src/mod_{idx}.js",),
                            base_from="parent_current",
                        ),
                    )
                    assert spawn_res.get("status") == "spawned", (idx, spawn_res)

                with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as http:
                    with probe.measure() as summary_1_metrics:
                        s1_resp = http.get(
                            f"/api/tasks/{t1_id}/agent-summary",
                            headers={"X-CloudHelm-Api-Schema": API_SCHEMA},
                        )
                    assert s1_resp.status_code == 200, s1_resp.text
                    assert len(s1_resp.json()["work_items"]) == 1

                    with probe.measure() as summary_8_metrics:
                        s8_resp = http.get(
                            f"/api/tasks/{t8_id}/agent-summary",
                            headers={"X-CloudHelm-Api-Schema": API_SCHEMA},
                        )
                    assert s8_resp.status_code == 200, s8_resp.text
                    s8_body = s8_resp.json()
                    assert len(s8_body["work_items"]) == 8, len(s8_body["work_items"])
                    assert len(s8_body["sessions"]) == 8, len(s8_body["sessions"])

                auth_sql_1 = int(summary_1_metrics["normal"]["auth_sql_count"]) + int(summary_1_metrics["control"]["auth_sql_count"])
                auth_sql_8 = int(summary_8_metrics["normal"]["auth_sql_count"]) + int(summary_8_metrics["control"]["auth_sql_count"])
                total_sql_1 = int(summary_1_metrics["total_sql"])
                total_sql_8 = int(summary_8_metrics["total_sql"])
                audit_1 = int(summary_1_metrics["audit_rows_added"])
                audit_8 = int(summary_8_metrics["audit_rows_added"])

                assert auth_sql_1 == auth_sql_8, (
                    f"1 vs 8 工作区权限查询次数必须完全相等：{auth_sql_1} vs {auth_sql_8}"
                )
                assert audit_1 == audit_8, f"1 vs 8 工作区审计行数必须完全相等：{audit_1} vs {audit_8}"
                assert abs(total_sql_8 - total_sql_1) <= 10 and total_sql_8 < 60, (
                    f"8 工作区任务摘要 SQL 未达到常数级优化：1ws={total_sql_1}, 8ws={total_sql_8}"
                )

                return {
                    "group": "stream_and_workspace_queries",
                    "ok": True,
                    "idle_25s_sse": idle_metrics,
                    "active_sse": {
                        "first_chunk_latency_seconds": round(first_chunk_latency_s, 4),
                        "initial_seqs": [c["seq"] for c in active_chunks],
                        "resumed_after_3_seqs": [c["seq"] for c in resume_chunks],
                        "pending_input_pushed": True,
                        "access_revoked_received": True,
                        "post_revoke_chunks": 0,
                        "post_revoke_http_status": denied_stream.status_code,
                        "stop_session_state": stop_resp.json()["state"],
                    },
                    "agent_summary_1_vs_8": {
                        "workspaces_1": {
                            **summary_1_metrics,
                            "auth_sql_total": auth_sql_1,
                        },
                        "workspaces_8": {
                            **summary_8_metrics,
                            "auth_sql_total": auth_sql_8,
                        },
                        "auth_sql_equal": auth_sql_1 == auth_sql_8,
                        "sql_diff": total_sql_8 - total_sql_1,
                    },
                }
    finally:
        admin.dispose()
