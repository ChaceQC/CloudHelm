"""大规模分页与概览开销验证：110 任务 + 110 部署计划分页、概览常数级开销、双版本配置待办与权限隔离。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.project_inputs import project_checks, register_project_inputs
from modules.tasks.tables import task_completion_reports, tasks
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.orchestration.delivery_handlers import register_delivery_autopilot_handlers
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import (
    delivery_config_todos,
    deployment_approvals,
    deployment_plans,
)
from modules.orchestration.remote_application import RemoteApplication
from modules.execution.operation_index import engineering_operations
from modules.identity.authentication import authenticate_current
from modules.identity.bootstrap import IdentityMaintenance
from modules.operations.incident_store import persist_incident
from modules.operations.tables import incidents
from modules.projects.commands import ProjectApplication
from modules.projects.tables import project_deliveries, projects
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import releases
from modules.workflow.autopilot import AutopilotRuntime, run_autopilot_job
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.identity.sessions import (
    CreateUserRequest,
    GrantProjectRoleRequest,
    IssueSessionRequest,
    RevokeProjectRoleRequest,
)
from packages.contracts.operations.incidents import Incident
from packages.contracts.projects.descriptor import parse_project_descriptor_bytes
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.releases.build_requests import BuildDefinition
from tests.e2e import universal_compose_release as compose_release
from tests.fixtures.hub import seed_release_in_uow
from tests.fixtures.workspace import engineering
from tests.integration.queries._support import (
    API_SCHEMA,
    DEFAULT_QUOTA,
    DualPoolAuditProbe,
    build_queries_app,
    create_draft_task,
    create_project,
    create_target_and_env,
    fake_inspect_delivery,
    insert_delivery_record,
    register_synthetic_source,
)

COMPOSE_SIMPLE = """\
name: pagination-site-app
services:
  site:
    build:
      context: ./site
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19401:8080"
    environment:
      LOG_LEVEL: "${LOG_LEVEL:-info}"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
"""

DESCRIPTOR_SIMPLE = {
    "schema_revision": "project-descriptor-r2",
    "compose_path": "compose.yaml",
    "entry_service": "site",
    "preview": {"mode": "none"},
    "acceptance": {"mode": "none"},
}

COMPOSE_NEED_CERT = """\
name: pagination-cert-app
services:
  site:
    build:
      context: ./site
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:19402:8080"
    user: "10001:10001"
x-cloudhelm:
  contract: cloudhelm.compose-r3
  secret_refs:
    client_cert:
      kind: file
      target: /run/secrets/client.p12
      services: [site]
"""


def _make_definition(compose_text: str, descriptor_dict: dict, *, tag: str) -> BuildDefinition:
    import json

    definition_mod = importlib.import_module("modules.builds.definition")
    files = {
        "compose.yaml": compose_text.encode("utf-8"),
        "cloudhelm.project.json": json.dumps(descriptor_dict, ensure_ascii=False, indent=2).encode("utf-8"),
        "site/Dockerfile": f"FROM scratch\nCOPY index.html /index.html\n# {tag}\n".encode("utf-8"),
        "site/index.html": f"<h1>{tag}</h1>\n".encode("utf-8"),
    }
    return definition_mod.definition_for_source_revision(files, platform="linux/amd64")


def _seed_release(hub, project_id: str, defn: BuildDefinition, *, tag: str, delivery_id: str | None = None, repo_id: str | None = None):
    import hashlib

    h_arch = "sha256:" + hashlib.sha256(f"arch:{project_id}:{tag}".encode("utf-8")).hexdigest()
    h_man = "sha256:" + hashlib.sha256(f"man:{project_id}:{tag}".encode("utf-8")).hexdigest()
    h_cfg = "sha256:" + hashlib.sha256(f"cfg:{project_id}:{tag}".encode("utf-8")).hexdigest()
    commit = hashlib.sha1(f"commit:{project_id}:{tag}".encode("utf-8")).hexdigest()
    with UnitOfWork(hub.api.normal) as uow:
        return seed_release_in_uow(
            uow,
            project_id=project_id,
            actor=hub.actor,
            definition=defn,
            artifacts_spec=(("site", h_arch, h_man, h_cfg),),
            release_tag=tag,
            repository_id=repo_id,
            source_commit=commit,
            delivery_id=delivery_id,
        )


def _paginate_all(client: TestClient, path: str, *, limit: int, id_field: str, extra_params: dict | None = None) -> tuple[list[str], int, int]:
    """沿 next_cursor 将分页端点从首页翻到底部，返回 (全部 ID 列表, 总页数, 首屏 total_count)。"""
    all_ids: list[str] = []
    pages = 0
    cursor = None
    first_total = -1
    while True:
        params: dict[str, object] = {"limit": limit}
        if extra_params:
            params.update(extra_params)
        if cursor is not None:
            params["after"] = cursor
        resp = client.get(path, params=params)
        assert resp.status_code == 200, (path, params, resp.status_code, resp.text)
        body = resp.json()
        if first_total < 0:
            first_total = int(body.get("total_count", -1))
        items = body["items"]
        assert len(items) <= limit, (path, len(items), limit)
        all_ids.extend(item[id_field] for item in items)
        pages += 1
        cursor = body.get("next_cursor")
        if cursor is None:
            break
        assert pages <= 50, f"分页循环异常超过 50 页：{path}"
    assert len(all_ids) == len(set(all_ids)), f"{path} 翻页存在重复 ID"
    return all_ids, pages, first_total


def run_pagination_and_overview_summary(fixture, hub) -> dict[str, object]:
    register_delivery_autopilot_handlers()
    project_id = "pagination-scale"
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    maintenance = IdentityMaintenance(admin)
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    projects_app = ProjectApplication(hub.api.normal)

    try:
        # 准备项目成员用于权限隔离测试
        maintenance.create_user(CreateUserRequest(user_id="qry-member", display_name="只读成员"))
        member_cred = fixture.runtime_dir / "qry-member-session"
        maintenance.issue_session(IssueSessionRequest(user_id="qry-member", credential_file=str(member_cred)))
        member_bearer = SecretStr(Path(member_cred).read_text(encoding="utf-8").strip())
        with UnitOfWork(hub.api.control) as uow:
            member_actor = authenticate_current(uow, member_bearer)

        created_proj = create_project(hub, project_id, "大规模分页与概览验证")
        proj_rev = created_proj.project.revision
        env_staging, target_staging, token_staging = create_target_and_env(
            hub, delivery_app, remote, project_id, "staging",
        )
        env_prod, target_prod, token_prod = create_target_and_env(
            hub, delivery_app, remote, project_id, "production",
        )
        upd = projects_app.update_automation(
            hub.actor,
            project_id,
            UpdateProjectAutomationRequest(
                expected_project_revision=proj_rev,
                automation=ProjectAutomationSettings(
                    default_deployment_binding_ids=(env_staging,),
                    delivery_policy=DeliveryPolicy(
                        target_branch="main",
                        auto_deploy=True,
                        default_resources=DEFAULT_QUOTA,
                        monitoring="disabled",
                    ),
                ),
            ),
            idempotency_key="pagination-set-automation",
        )
        assert upd.status_code == 200, upd.body
        proj_rev = upd.body.project.revision

        source_ref = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="pagination-repo")
        with UnitOfWork(hub.api.normal) as uow:
            _, shared_refs = register_project_inputs(
                uow, hub.actor, project_id, "pagination-shared", source_ref,
                project_checks(None), "批量任务共享输入", (), "disabled",
            )

        app = build_queries_app(hub, delivery_app=delivery_app, releases_app=releases_app, sync_epoch="pagination-epoch")
        auth = importlib.import_module("services.hub-api.auth")
        actor_box = {"actor": hub.actor}
        app.dependency_overrides[auth.normal_actor] = lambda: actor_box["actor"]
        app.dependency_overrides[auth.control_actor] = lambda: actor_box["actor"]

        probe = DualPoolAuditProbe(hub.api.normal, hub.api.control, admin)
        overview_metrics: dict[str, dict[str, object]] = {}

        with ExitStack() as stack:
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            client = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
            stack.callback(client.close)

            # ---- 1.1 1 个任务规模下测量 /overview ----
            task_ids: list[str] = []
            task_cmd_ids: dict[str, str] = {}
            t0 = create_draft_task(
                hub.api.normal, hub.tasks, hub.actor, project_id, proj_rev, source_ref,
                title="规模任务-001", key="t-001", shared_refs=shared_refs,
            )
            task_ids.append(t0.task_id)
            task_cmd_ids[t0.task_id] = t0.command_id

            with probe.measure() as m1:
                r1 = client.get(f"/api/projects/{project_id}/overview")
            assert r1.status_code == 200, (r1.status_code, r1.text)
            assert r1.json()["counts"]["tasks_total"] == 1
            overview_metrics["tasks_1"] = dict(m1)

            # ---- 1.2 8 个任务规模下测量 /overview ----
            for idx in range(2, 9):
                t = create_draft_task(
                    hub.api.normal, hub.tasks, hub.actor, project_id, proj_rev, source_ref,
                    title=f"规模任务-{idx:03d}", key=f"t-{idx:03d}", shared_refs=shared_refs,
                )
                task_ids.append(t.task_id)
                task_cmd_ids[t.task_id] = t.command_id

            with probe.measure() as m8:
                r8 = client.get(f"/api/projects/{project_id}/overview")
            assert r8.status_code == 200, (r8.status_code, r8.text)
            assert r8.json()["counts"]["tasks_total"] == 8
            overview_metrics["tasks_8"] = dict(m8)

            # ---- 1.3 追加到 110 个任务（含 30 个已完成 + 80 个活跃）、多条 Release、110 个部署计划、多条事故与交付 ----
            for idx in range(9, 111):
                t = create_draft_task(
                    hub.api.normal, hub.tasks, hub.actor, project_id, proj_rev, source_ref,
                    title=f"规模任务-{idx:03d}", key=f"t-{idx:03d}", shared_refs=shared_refs,
                )
                task_ids.append(t.task_id)
                task_cmd_ids[t.task_id] = t.command_id

            # 将前 30 个任务置为 completed（配套合法 task_completion_reports），检验活跃与已完成混合统计
            completed_ids = task_ids[:30]
            with UnitOfWork(admin) as uow:
                for cid in completed_ids:
                    rep_id = f"report-{cid}"
                    uow.connection.execute(insert(task_completion_reports).values(
                        report_id=rep_id,
                        task_id=cid,
                        command_id=task_cmd_ids[cid],
                        report_json={"report_id": rep_id, "task_id": cid},
                        report_digest="sha256:" + "0" * 64,
                    ))
                    uow.connection.execute(
                        update(tasks)
                        .where(tasks.c.project_id == project_id, tasks.c.task_id == cid)
                        .values(state="completed", ordinary_progress_closed=True, completion_report_id=rep_id)
                    )

            # 写入 3 条以上 Release：V0（普通，用于 110 个部署计划）、V1 和 V2（缺 client_cert，用于双版本待办）
            defn_v0 = _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="v0")
            rel_v0 = _seed_release(hub, project_id, defn_v0, tag="v0")
            repo_id = rel_v0.repository_id

            defn_v1 = _make_definition(COMPOSE_NEED_CERT, DESCRIPTOR_SIMPLE, tag="v1")
            defn_v2 = _make_definition(COMPOSE_NEED_CERT, DESCRIPTOR_SIMPLE, tag="v2")
            dlv_v1 = "dlv-scale-v1-" + uuid4().hex[:8]
            dlv_v2 = "dlv-scale-v2-" + uuid4().hex[:8]

            # 先写入 project_deliveries（各自独立合法 command_id），再生成对应 V1/V2 Release
            delivery_ids: list[str] = [dlv_v1, dlv_v2]
            dlv_cmds: dict[str, str] = {}
            with UnitOfWork(hub.api.normal) as uow:
                for dlv_id in (dlv_v1, dlv_v2):
                    dlv_cmds[dlv_id] = insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=dlv_id,
                        project_id=project_id,
                        origin="release",
                        source_id=repo_id,
                        source_revision_id=rel_v0.source_revision_id,
                        source_commit=rel_v0.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=proj_rev,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=True, default_resources=DEFAULT_QUOTA, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_staging],
                        release_id=None,
                    )
                for idx in range(6):
                    did = f"dlv-scale-extra-{idx:02d}"
                    delivery_ids.append(did)
                    insert_delivery_record(
                        uow,
                        hub.actor,
                        delivery_id=did,
                        project_id=project_id,
                        origin="requirement",
                        task_id=task_ids[idx],
                        source_id=repo_id,
                        source_revision_id=rel_v0.source_revision_id,
                        source_commit=rel_v0.source_commit,
                        target_branch="refs/heads/main",
                        project_revision=proj_rev,
                        policy=DeliveryPolicy(
                            target_branch="main", auto_deploy=False, monitoring="disabled",
                        ).model_dump(mode="json"),
                        binding_ids=[env_prod],
                        release_id=rel_v0.release_id if idx < 3 else None,
                    )

            rel_v1 = _seed_release(hub, project_id, defn_v1, tag="v1", delivery_id=dlv_v1, repo_id=repo_id)
            rel_v2 = _seed_release(hub, project_id, defn_v2, tag="v2", delivery_id=dlv_v2, repo_id=repo_id)
            with UnitOfWork(admin) as uow:
                for dlv_id, rel in ((dlv_v1, rel_v1), (dlv_v2, rel_v2)):
                    uow.connection.execute(
                        update(project_deliveries)
                        .where(project_deliveries.c.delivery_id == dlv_id)
                        .values(
                            release_id=rel.release_id,
                            source_revision_id=rel.source_revision_id,
                            source_commit=rel.source_commit,
                        )
                    )

            # 触发 V1 与 V2 的 release.prepare_deployments，使两者同时停在缺配置待办
            with engineering(hub) as eng_worker:
                ap_runtime = AutopilotRuntime(
                    hub.worker.normal, hub.worker.control, hub.client,
                    tasks=hub.tasks, engineering=eng_worker, agent_runtime=hub.agents,
                )
                for dlv_id, rel in ((dlv_v1, rel_v1), (dlv_v2, rel_v2)):
                    with UnitOfWork(hub.api.normal) as uow:
                        wf = enqueue_delivery_advance(
                            uow,
                            hub.client,
                            action="release.prepare_deployments",
                            delivery_id=dlv_id,
                            release_id=rel.release_id,
                            project_id=project_id,
                            source_command_id=dlv_cmds[dlv_id],
                            dedupe_key=f"scale-prep-{dlv_id}",
                        )
                    out = run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf, runtime=ap_runtime)
                    assert (out["state"], out["reason_code"]) == ("waiting_user", "deployment_configuration_required"), out

            # 刷新 env_prod 观测并连续创建 110 个真实部署计划（突破旧 100 条硬限，每 8 次模拟节点心跳防观测超时）
            plan_ids: list[str] = []
            for idx in range(110):
                if idx % 8 == 0:
                    compose_release._observe_and_send(
                        remote, token_prod, target_prod, env_prod, EnvironmentState(environment_revision=0),
                    )
                prep = delivery_app.prepare_deployment(
                    hub.actor,
                    project_id,
                    env_prod,
                    PrepareDeploymentRequest(
                        release_id=rel_v0.release_id,
                        parameters={"LOG_LEVEL": f"level-{idx:03d}"},
                        resources=DEFAULT_QUOTA,
                    ),
                    idempotency_key=f"scale-plan-{idx:03d}",
                )
                assert prep.status_code == 201 and prep.body.outcome == "planned", (idx, prep.status_code, prep.body)
                plan_ids.append(prep.body.plan_id)

            # 创建 4 条事故（3 条 open + 1 条 resolved）
            incident_ids: list[str] = []
            now_utc = datetime.now(UTC)
            with UnitOfWork(hub.worker.normal) as uow:
                for idx in range(4):
                    iid = f"inc-scale-{idx:02d}"
                    incident_ids.append(iid)
                    st = "resolved" if idx == 3 else "investigating"
                    inc = Incident(
                        incident_id=iid,
                        project_id=project_id,
                        binding_id=env_prod,
                        environment_id="production",
                        group_key=f"svc-{idx}",
                        source="container",
                        reason="stopped",
                        severity="warning" if idx % 2 else "critical",
                        impact=f"测试故障-{idx}",
                        status="investigating",
                        opened_at=now_utc,
                        updated_at=now_utc,
                        first_failed_at=now_utc,
                        affected_services=("site",),
                        confirmed_release_id=rel_v0.release_id,
                    )
                    persist_incident(uow.connection, inc, "opened")
                    if st == "resolved":
                        persist_incident(
                            uow.connection,
                            inc.model_copy(update={"status": "resolved", "revision": 2, "resolved_at": now_utc}),
                            "resolved",
                        )

            # ---- 1.4 110 个任务 + 110 个部署计划规模下测量 /overview ----
            with probe.measure() as m110:
                r110 = client.get(f"/api/projects/{project_id}/overview")
            assert r110.status_code == 200, f"110 任务规模下 /overview 失败：{r110.status_code} {r110.text}"
            ov110 = r110.json()
            counts = ov110["counts"]
            assert counts["tasks_total"] == 110, counts
            assert counts["tasks_active"] == 80, counts
            assert counts["plans_total"] == 110, counts
            assert counts["releases_total"] >= 3, counts
            assert counts["incidents_open"] == 3, counts
            assert counts["config_todos_open"] == 2, counts
            overview_metrics["tasks_110"] = dict(m110)

            # 断言 SQL 与审计行数不随任务数线性增长，大幅低于 baseline.md（68 / 404 条）
            sql_diff = abs(int(m110["total_sql"]) - int(m1["total_sql"]))
            audit_diff = abs(int(m110["audit_rows_added"]) - int(m1["audit_rows_added"]))
            assert sql_diff <= 4, f"/overview SQL 随规模增长异常：1任务={m1['total_sql']}，110任务={m110['total_sql']}"
            assert int(m110["total_sql"]) < 40, f"/overview SQL 偏高：{m110['total_sql']}"
            assert audit_diff == 0, f"/overview 审计行数随规模变化：{m1['audit_rows_added']} vs {m110['audit_rows_added']}"

            # ---- 1.5 六大分页端点 limit=25 翻到底部 + 非法游标 400 + 按需详情 200 ----
            with hub.api.control.connect() as db:
                db_tasks = int(db.scalar(select(func.count()).select_from(tasks).where(tasks.c.project_id == project_id, tasks.c.deleted_at.is_(None))))
                db_plans = int(db.scalar(select(func.count()).select_from(deployment_plans).where(deployment_plans.c.project_id == project_id)))
                db_releases = int(db.scalar(select(func.count()).select_from(releases).where(releases.c.project_id == project_id)))
                db_incidents = int(db.scalar(select(func.count()).select_from(incidents).where(incidents.c.project_id == project_id)))
                db_deliveries = int(db.scalar(select(func.count()).select_from(project_deliveries).where(project_deliveries.c.project_id == project_id)))
                op = engineering_operations.c
                ap = deployment_approvals.c
                db_ops = int(db.scalar(
                    select(func.count()).select_from(engineering_operations).where(
                        op.project_id == project_id,
                        ~((op.kind == "deployment") & (op.operation_id == op.record_id)
                          & select(1).where(ap.project_id == project_id, ap.plan_id == op.record_id).exists()),
                    )
                ))

            pagination_results: dict[str, dict[str, object]] = {}
            endpoints = [
                ("tasks", f"/api/projects/{project_id}/tasks", "task_id", db_tasks, set(task_ids)),
                ("deployment_plans", f"/api/projects/{project_id}/deployment-plans", "plan_id", db_plans, set(plan_ids)),
                ("releases", f"/api/projects/{project_id}/releases", "release_id", db_releases, {rel_v0.release_id, rel_v1.release_id, rel_v2.release_id}),
                ("incidents", f"/api/projects/{project_id}/incidents", "incident_id", db_incidents, set(incident_ids)),
                ("operations", f"/api/projects/{project_id}/operations", "operation_id", db_ops, None),
                ("deliveries", f"/api/projects/{project_id}/deliveries", "delivery_id", db_deliveries, set(delivery_ids)),
            ]
            collected_ops: list[str] = []
            for label, path, id_field, expected_count, expected_ids in endpoints:
                got_ids, pages, total_count = _paginate_all(client, path, limit=25, id_field=id_field)
                assert len(got_ids) == expected_count, f"{label} 翻页总数不一致：{len(got_ids)} != {expected_count}"
                if total_count >= 0:
                    assert total_count == expected_count, f"{label} total_count 不一致：{total_count} != {expected_count}"
                if expected_ids is not None:
                    assert set(got_ids) == expected_ids, f"{label} 翻页集合存在漏项或多余项"
                if label == "operations":
                    collected_ops = got_ids

                # 非法游标必须返回 400 invalid_cursor
                bad_cursor = client.get(path, params={"limit": 25, "after": "YWJjZGVm"})
                assert bad_cursor.status_code == 400 and bad_cursor.json()["code"] == "invalid_cursor", (
                    f"{label} 非法游标预期 400 invalid_cursor，实际 {bad_cursor.status_code}: {bad_cursor.text}"
                )
                pagination_results[label] = {
                    "count": len(got_ids),
                    "pages": pages,
                    "invalid_cursor_400": True,
                }

            # 验证 4 个单条详情接口按需读取
            task_detail = client.get(f"/api/tasks/{task_ids[-1]}")
            assert task_detail.status_code == 200, (task_detail.status_code, task_detail.text)
            plan_detail = client.get(f"/api/projects/{project_id}/deployment-plans/{plan_ids[0]}")
            assert plan_detail.status_code == 200, (plan_detail.status_code, plan_detail.text)
            rel_detail = client.get(f"/api/projects/{project_id}/releases/{rel_v0.release_id}")
            assert rel_detail.status_code == 200, (rel_detail.status_code, rel_detail.text)
            assert collected_ops, "应至少存在操作记录"
            op_detail = client.get(f"/api/projects/{project_id}/operations/{collected_ops[0]}")
            assert op_detail.status_code == 200, (op_detail.status_code, op_detail.text)

            # ---- 1.6 双版本配置待办：V1 与 V2 同时出现在 /inbox.config_needed ----
            inbox_resp = client.get(f"/api/projects/{project_id}/inbox")
            assert inbox_resp.status_code == 200, inbox_resp.text
            cfg_todos = inbox_resp.json()["config_needed"]
            by_release = {item["release_id"]: item for item in cfg_todos}
            assert {rel_v1.release_id, rel_v2.release_id} <= set(by_release.keys()), cfg_todos
            v1_todo = by_release[rel_v1.release_id]
            v2_todo = by_release[rel_v2.release_id]
            assert v1_todo["delivery_id"] == dlv_v1 and v1_todo["binding_id"] == env_staging and v1_todo["todo_id"]
            assert v2_todo["delivery_id"] == dlv_v2 and v2_todo["binding_id"] == env_staging and v2_todo["todo_id"]
            assert v1_todo["todo_id"] != v2_todo["todo_id"]

            # ---- 1.7 权限隔离：先授权可访问，撤销后 /overview、/inbox、/tasks 立即返回 403 ----
            ov_now = client.get(f"/api/projects/{project_id}/overview").json()
            granted = projects_app.grant_role(
                hub.actor,
                project_id,
                GrantProjectRoleRequest(
                    expected_project_revision=ov_now["project"]["revision"],
                    expected_permission_revision=ov_now["permission_revision"],
                    user_id="qry-member",
                    role="reviewer",
                    actions=("resource.read",),
                ),
                idempotency_key="scale-grant-member",
            )
            assert granted.status_code == 200, granted.body
            member_binding_id = granted.body.role_binding.binding_id

            actor_box["actor"] = member_actor
            assert client.get(f"/api/projects/{project_id}/overview").status_code == 200
            assert client.get(f"/api/projects/{project_id}/inbox").status_code == 200
            assert client.get(f"/api/projects/{project_id}/tasks").status_code == 200

            revoked = projects_app.revoke_role(
                hub.actor,
                project_id,
                RevokeProjectRoleRequest(
                    expected_project_revision=granted.body.project.revision,
                    expected_permission_revision=granted.body.project.permission_revision,
                    binding_id=member_binding_id,
                ),
                idempotency_key="scale-revoke-member",
            )
            assert revoked.status_code == 200, revoked.body

            for guarded in (
                f"/api/projects/{project_id}/overview",
                f"/api/projects/{project_id}/inbox",
                f"/api/projects/{project_id}/tasks",
            ):
                denied = client.get(guarded)
                assert denied.status_code == 403, f"撤权后访问 {guarded} 预期 403，实际 {denied.status_code}: {denied.text}"

        return {
            "group": "pagination_summary",
            "ok": True,
            "overview_metrics": overview_metrics,
            "overview_sql_diff_1_vs_110": sql_diff,
            "pagination": pagination_results,
            "dual_version_config_todos": {
                "v1_todo_id": v1_todo["todo_id"],
                "v1_delivery_id": dlv_v1,
                "v1_release_id": rel_v1.release_id,
                "v2_todo_id": v2_todo["todo_id"],
                "v2_delivery_id": dlv_v2,
                "v2_release_id": rel_v2.release_id,
            },
            "permission_revocation_403": True,
        }
    finally:
        admin.dispose()
