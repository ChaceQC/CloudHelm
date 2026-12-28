"""规模查询与实时同步端到端验证：大规模分页/概览/日志 SSE/任务摘要开销与独立多进程断线重连、撤权清范围。"""

from __future__ import annotations

import json
import os
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch

import httpx
from pydantic import SecretStr
from sqlalchemy import select

from database.connection import create_business_pools, create_engine_from_settings
from database.uow import UnitOfWork
from modules.tasks.tables import work_items as work_items_tbl
from modules.identity.authentication import authenticate_current
from packages.contracts.identity.sessions import GrantProjectRoleRequest, RevokeProjectRoleRequest
from packages.contracts.projects.settings import CreateProjectApiRequest, RenameProjectRequest
from packages.contracts.tasks.requests import StartTaskRequest
from tests.fixtures.hub import isolated_hub, services
from tests.integration.queries._pagination_summary import run_pagination_and_overview_summary
from tests.integration.queries._stream_and_workspace_queries import run_stream_and_workspace_queries
from ._harness import HubApiProcess, HubWorkerProcess, isolated_stack, pick_free_port
from ._helpers import (
    auth_headers, create_draft_task_via_api, create_user_session, iter_sse_events,
    make_result, query_dbos_workflows, register_synthetic_source, utc_now_iso, wait_until,
)


def _run_pagination_summary_isolated() -> dict[str, object]:
    with TemporaryDirectory(prefix="ch-scale-pag-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            res = run_pagination_and_overview_summary(source[0], hub)
    assert res["ok"] is True, res
    ov = res["overview_metrics"]
    return {
        "overview_sql_1": ov["tasks_1"]["total_sql"],
        "overview_sql_110": ov["tasks_110"]["total_sql"],
        "overview_sql_diff": res["overview_sql_diff_1_vs_110"],
        "tasks_count": res["pagination"]["tasks"]["count"],
        "plans_count": res["pagination"]["deployment_plans"]["count"],
        "permission_revocation_403": res["permission_revocation_403"],
    }


def _run_stream_queries_isolated() -> dict[str, object]:
    with TemporaryDirectory(prefix="ch-scale-stream-") as root, patch.dict(os.environ, CLOUDHELM_STATE_ROOT=root):
        with isolated_hub(port=pick_free_port()) as source, services(*source) as hub:
            res = run_stream_and_workspace_queries(source[0], hub)
    assert res["ok"] is True, res
    idle = res["idle_25s_sse"]
    summary = res["agent_summary_1_vs_8"]
    return {
        "idle_25s_normal_sql": idle["sse_normal_sql"],
        "idle_25s_control_sql": idle["sse_control_sql"],
        "concurrent_cancel_ms": idle["concurrent_control_command"]["latency_ms"],
        "active_first_chunk_s": res["active_sse"]["first_chunk_latency_seconds"],
        "summary_ws1_sql": summary["workspaces_1"]["total_sql"],
        "summary_ws8_sql": summary["workspaces_8"]["total_sql"],
        "summary_ws1_auth_sql": summary["workspaces_1"]["auth_sql_total"],
        "summary_ws8_auth_sql": summary["workspaces_8"]["auth_sql_total"],
    }


def _work_item_state(engine, task_id: str) -> str | None:
    with engine.connect() as conn:
        return conn.scalar(select(work_items_tbl.c.state).where(work_items_tbl.c.task_id == task_id))


def _verify_disconnect_and_catchup(
    api_url: str, owner_bearer: SecretStr, api_engine, admin, owner_actor,
    project_id: str, proj_rev: int, source_ref, op_ids: list[str],
) -> dict[str, object]:
    with httpx.Client(base_url=api_url, timeout=15.0, trust_env=False) as http:
        ov = http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(owner_bearer)).json()
        with http.stream(
            "GET", f"/api/projects/{project_id}/events", headers=auth_headers(owner_bearer),
            params={"stream_id": ov["stream_id"], "after": ov["cursor"], "permission_revision": ov["permission_revision"]},
        ) as resp:
            assert resp.status_code == 200
            ev_name, first_batch = next(iter_sse_events(resp))
            assert ev_name == "batch"
            saved_cursor = int(first_batch["cursor"])
        task = create_draft_task_via_api(
            http, owner_bearer, api_engine, owner_actor, project_id, proj_rev, source_ref,
            title="场景I断线无人推进任务", key="sceni-bg-task",
        )
        start = http.post(
            f"/api/tasks/{task['task_id']}/start",
            headers=auth_headers(owner_bearer, idempotency_key="sceni-bg-start"),
            json=StartTaskRequest(
                expected_version=task["version"], expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
            ).model_dump(mode="json"),
        )
        assert start.status_code == 202, start.text
        wf_id = start.json()["workflow_id"]
        op_ids.append(start.json()["command_id"])
    # 所有客户端连接均已关闭，验证 Worker 在零客户端下自动推进完成
    wait_until(lambda: _work_item_state(admin, task["task_id"]) == "ready", timeout=25.0, label="sceni_bg_ready")
    assert query_dbos_workflows(admin, [wf_id])[0]["status"] == "SUCCESS"

    with httpx.Client(base_url=api_url, timeout=15.0, trust_env=False) as re_http:
        with re_http.stream(
            "GET", f"/api/projects/{project_id}/events", headers=auth_headers(owner_bearer),
            params={"stream_id": ov["stream_id"], "after": saved_cursor, "permission_revision": ov["permission_revision"]},
        ) as resp:
            assert resp.status_code == 200
            ev_name, batch = next(iter_sse_events(resp))
            assert ev_name == "batch"
        events = batch["events"]
        cursors = [int(item["cursor"]) for item in events]
        assert cursors == list(range(saved_cursor + 1, int(batch["cursor"]) + 1)), (saved_cursor, cursors)
        assert any(item["aggregate_id"] == task["task_id"] for item in events), events
        ov_after = re_http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(owner_bearer)).json()
        assert ov_after["counts"]["tasks_active"] >= 1 and ov_after["cursor"] >= int(batch["cursor"])
    return {"task_id": task["task_id"], "cursor_before": saved_cursor, "cursor_after": int(batch["cursor"]), "events": len(events)}


def _verify_live_revoke_and_clear(
    api_url: str, owner_bearer: SecretStr, member_bearer: SecretStr, project_id: str, binding_id: str,
    proj_rev: int, perm_rev: int,
) -> dict[str, object]:
    with httpx.Client(base_url=api_url, timeout=15.0, trust_env=False) as m_http:
        m_list_before = m_http.get("/api/projects", headers=auth_headers(member_bearer)).json()["items"]
        assert any(item["project_id"] == project_id for item in m_list_before)
        m_ov = m_http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(member_bearer)).json()

    frames: list[tuple[str, dict]] = []
    ready = threading.Event()

    def _subscribe_member() -> None:
        with httpx.Client(base_url=api_url, timeout=20.0, trust_env=False) as s_http:
            with s_http.stream(
                "GET", f"/api/projects/{project_id}/events", headers=auth_headers(member_bearer),
                params={"stream_id": m_ov["stream_id"], "after": m_ov["cursor"], "permission_revision": m_ov["permission_revision"]},
            ) as resp:
                assert resp.status_code == 200
                for ev_name, payload in iter_sse_events(resp):
                    frames.append((ev_name, payload))
                    ready.set()
                    if ev_name in {"access_revoked", "reset"}:
                        break

    sub_thread = threading.Thread(target=_subscribe_member, daemon=True)
    sub_thread.start()
    assert ready.wait(timeout=8.0), "成员 /events SSE 首帧未到达"

    with httpx.Client(base_url=api_url, timeout=15.0, trust_env=False) as o_http:
        revoked = o_http.post(
            f"/api/projects/{project_id}/role-bindings/revoke",
            headers=auth_headers(owner_bearer, idempotency_key="sceni-revoke-member"),
            json=RevokeProjectRoleRequest(
                expected_project_revision=proj_rev, expected_permission_revision=perm_rev, binding_id=binding_id,
            ).model_dump(mode="json"),
        )
        assert revoked.status_code == 200, revoked.text
        new_rev = int(revoked.json()["project"]["revision"])
        renamed = o_http.patch(
            f"/api/projects/{project_id}",
            headers=auth_headers(owner_bearer, idempotency_key="sceni-post-revoke-rename"),
            json=RenameProjectRequest(expected_project_revision=new_rev, name="撤权后改名不应推送").model_dump(mode="json"),
        )
        assert renamed.status_code == 200, renamed.text

    sub_thread.join(timeout=10.0)
    assert not sub_thread.is_alive(), f"撤权后 SSE 未断开：{frames}"
    assert frames[-1][0] == "access_revoked", frames
    assert not any(ev == "batch" and any(e.get("event_type") == "project.renamed" for e in data.get("events", ())) for ev, data in frames)

    with httpx.Client(base_url=api_url, timeout=15.0, trust_env=False) as m_http:
        assert m_http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(member_bearer)).status_code == 403
        assert m_http.get(f"/api/projects/{project_id}/tasks", headers=auth_headers(member_bearer)).status_code == 403
        m_list_after = m_http.get("/api/projects", headers=auth_headers(member_bearer)).json()["items"]
        assert m_list_after == [], m_list_after
    return {"access_revoked_received": True, "post_revoke_http_403": True, "visible_projects_cleared": True}


def _run_multiprocess_sync_part(op_ids: list[str]) -> dict[str, object]:
    with isolated_stack(initialize=True) as stack:
        admin = create_engine_from_settings(stack.fixture.settings("migrator"), purpose="maintenance")
        api_pools = create_business_pools(stack.fixture.settings("api"))
        try:
            _, owner_bearer = create_user_session(
                admin, stack.fixture.runtime_dir, user_id="sceni-owner", display_name="规模场景负责人",
            )
            _, member_bearer = create_user_session(
                admin, stack.fixture.runtime_dir, user_id="sceni-member", display_name="规模场景成员",
            )
            with UnitOfWork(api_pools.control) as uow:
                owner_actor = authenticate_current(uow, owner_bearer)
            api_proc = HubApiProcess(stack)
            HubWorkerProcess(stack, name="sceni-worker", wait_ready=True)
            project_id = "e2e-scale-live"
            with httpx.Client(base_url=api_proc.base_url, timeout=15.0, trust_env=False) as http:
                proj = http.post(
                    "/api/projects",
                    headers=auth_headers(owner_bearer, idempotency_key="sceni-create-proj"),
                    json=CreateProjectApiRequest(project_id=project_id, name="场景I实时同步").model_dump(mode="json"),
                )
                assert proj.status_code == 201, proj.text
                ov0 = http.get(f"/api/projects/{project_id}/overview", headers=auth_headers(owner_bearer)).json()
                grant = http.post(
                    f"/api/projects/{project_id}/role-bindings",
                    headers=auth_headers(owner_bearer, idempotency_key="sceni-grant-member"),
                    json=GrantProjectRoleRequest(
                        expected_project_revision=ov0["project"]["revision"],
                        expected_permission_revision=ov0["permission_revision"],
                        user_id="sceni-member", role="reviewer", actions=("resource.read",),
                    ).model_dump(mode="json"),
                )
                assert grant.status_code == 200, grant.text
                binding_id = grant.json()["role_binding"]["binding_id"]
                proj_rev = int(grant.json()["project"]["revision"])
                perm_rev = int(grant.json()["project"]["permission_revision"])
            source_ref = register_synthetic_source(api_pools.normal, owner_actor, project_id, repo_id="sceni-repo")
            catchup = _verify_disconnect_and_catchup(
                api_proc.base_url, owner_bearer, api_pools.normal, admin, owner_actor, project_id, proj_rev, source_ref, op_ids,
            )
            revoke = _verify_live_revoke_and_clear(
                api_proc.base_url, owner_bearer, member_bearer, project_id, binding_id, proj_rev, perm_rev,
            )
            return {"disconnect_catchup": catchup, "live_revoke": revoke}
        finally:
            api_pools.dispose()
            admin.dispose()


def run_scale_and_queries() -> dict[str, object]:
    """复用大规模分页与流式查询开销验证，并叠加独立 API+Worker 断线补读与撤权清范围验证。"""
    started_mono, started_at = time.monotonic(), utc_now_iso()
    op_ids: list[str] = []
    pagination_summary = _run_pagination_summary_isolated()
    stream_queries = _run_stream_queries_isolated()
    live_sync = _run_multiprocess_sync_part(op_ids)
    return make_result(
        group="scale_and_queries",
        title="大规模分页与查询开销、独立进程断线无人推进与撤权清空范围",
        started_monotonic=started_mono,
        started_at=started_at,
        operation_ids=op_ids,
        details={"pagination_summary": pagination_summary, "stream_queries": stream_queries, "multiprocess_sync": live_sync},
    )


if __name__ == "__main__":
    print(json.dumps(run_scale_and_queries(), ensure_ascii=False, indent=2))
