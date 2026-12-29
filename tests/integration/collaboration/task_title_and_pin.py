"""验证任务自动标题生成、标题修改、置顶优先排序、多页游标分页及并发/幂等边界。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
import time
from uuid import uuid4

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect as sa_inspect, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.delivery.deployment_application import DeliveryApplication
from modules.tasks.records import contract_digest
from modules.tasks.tables import task_completion_reports, task_declarations, tasks
from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, ResourceScope, request_digest
from packages.contracts.tasks.control import (
    TASK_CONTROL_SCHEMA,
    CompletionBasis,
    HumanTestCompletionFact,
    TaskCompletionReport,
    TaskControlCommand,
    TaskControlRequest,
)
from packages.contracts.tasks.requests import (
    ProjectDevelopment,
    TaskBudget,
    UpdateTaskMetadataRequest,
    derive_task_title_from_goal,
)
from tests.fixtures.hub import _save_seed_command, isolated_hub, services
from tests.fixtures.task_project import PROJECT as HANDBOOK_PROJECT, task_project
from tests.integration.queries._support import (
    API_SCHEMA,
    build_queries_app,
    create_draft_task,
    create_project,
    register_synthetic_source,
)

AUTH_MOD = importlib.import_module("services.hub-api.auth")
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "database" / "migrations"


def _check_derive_title_and_contracts() -> dict[str, object]:
    """校验自动标题生成规则与元数据更新请求契约。"""
    # 1. 清洗换行、围栏、Markdown 标题/引用/列表前缀与多余空白
    md_goal = "\n\n```python\n### > 1.   实现   任务标题自动生成  \n补充说明行\n```"
    assert derive_task_title_from_goal(md_goal) == "实现 任务标题自动生成"

    list_goal = "\r\n---\r\n- [ ]   修复 PostgreSQL 16.13 游标分页越界问题\r\n第二行"
    assert derive_task_title_from_goal(list_goal) == "修复 PostgreSQL 16.13 游标分页越界问题"

    # 2. 超过 40 字符：优先在 12~44 范围内按句末标点截断，不误切版本号中的小数点
    sentence_goal = (
        "升级 v4.14 后端接口以支持任务改名与置顶排序。后续还要补齐桌面端交互以及完整回归测试清单和说明文档。"
    )
    derived_sentence = derive_task_title_from_goal(sentence_goal)
    assert derived_sentence == "升级 v4.14 后端接口以支持任务改名与置顶排序", derived_sentence
    assert 1 <= len(derived_sentence) <= 160

    # 3. 超过 40 字符且无句末标点：在 12~44 范围内按分句标点自然截断
    clause_goal = (
        "在项目任务列表中增加自定义标题修改接口、支持置顶与取消置顶操作，并且使用置顶优先复合游标分页避免漏项重复"
    )
    derived_clause = derive_task_title_from_goal(clause_goal)
    assert derived_clause == "在项目任务列表中增加自定义标题修改接口、支持置顶与取消置顶操作", derived_clause
    assert 1 <= len(derived_clause) <= 160

    # 4. 超过 40 字符且无任何标点：截断前 40 字符加省略号
    long_plain = "甲" * 60
    derived_long = derive_task_title_from_goal(long_plain)
    assert derived_long == ("甲" * 40) + "…", derived_long
    assert len(derived_long) == 41

    # 5. ProjectDevelopment：省略/None/空串/纯空白 title 自动填充，显式 title 保持兼容
    common = dict(
        goal="# 优化任务列表排序，支持置顶优先显示\n详细描述略",
        budget=TaskBudget(amount="1", currency="USD"),
        resource_policy="project-development",
        human_test="disabled",
    )
    dev_omitted = ProjectDevelopment(**common)
    dev_none = ProjectDevelopment(title=None, **common)
    dev_empty = ProjectDevelopment(title="", **common)
    dev_spaces = ProjectDevelopment(title="   \t  ", **common)
    expected_auto = "优化任务列表排序，支持置顶优先显示"
    assert dev_omitted.title == expected_auto
    assert dev_none.title == expected_auto
    assert dev_empty.title == expected_auto
    assert dev_spaces.title == expected_auto

    dev_explicit = ProjectDevelopment(title="自定义开发标题", **common)
    assert dev_explicit.title == "自定义开发标题"

    # 6. UpdateTaskMetadataRequest 契约校验
    try:
        UpdateTaskMetadataRequest(expected_version=1)
    except ValidationError as exc:
        assert "task_metadata_update_empty" in str(exc), str(exc)
    else:
        raise AssertionError("空元数据更新请求应当被拒绝")

    try:
        UpdateTaskMetadataRequest(expected_version=1, title="   ")
    except ValidationError as exc:
        assert "task_title_required" in str(exc), str(exc)
    else:
        raise AssertionError("纯空白标题更新请求应当被拒绝")

    valid_req = UpdateTaskMetadataRequest(expected_version=1, title="  新标题  ", pinned=True)
    assert valid_req.title == "新标题" and valid_req.pinned is True

    return {
        "auto_title_markdown": "实现 任务标题自动生成",
        "auto_title_sentence": derived_sentence,
        "auto_title_clause": derived_clause,
        "auto_title_ellipsis_len": len(derived_long),
        "contract_guards": True,
    }


def _seed_completed_task(hub, admin, project_id: str, task_id: str) -> dict[str, object]:
    """为指定任务写入合法只读完成报告并将其置为 completed 状态。"""
    with UnitOfWork(hub.api.normal) as uow:
        row = uow.connection.execute(select(tasks).where(tasks.c.task_id == task_id)).mappings().one()
        decl_row = uow.connection.execute(
            select(task_declarations).where(task_declarations.c.declaration_id == row["declaration_id"])
        ).mappings().one()
        decl = decl_row["declaration_json"]
        env_seed, auth_seed = _save_seed_command(
            uow, hub.actor, project_id, "seed-complete-report-r1", f"complete-{task_id}",
        )
        complete_cmd_id = env_seed.command_id

    now = datetime.now(UTC)
    scope = ResourceScope(project_id=project_id, resource_kind="task", resource_id=task_id)
    ctrl_req = TaskControlRequest(
        action="complete_task",
        expected_control_revision=int(row["control_revision"]),
        expected_input_validity_revision=int(row["input_validity_revision"]),
    )
    intent = CommandIntent(
        request_schema_revision=TASK_CONTROL_SCHEMA,
        caller=hub.actor.principal,
        scope=scope,
        target=scope,
        action="task.command",
        expected_resource_revision=int(row["version"]),
    )
    envelope = CommandEnvelope(
        **intent.model_dump(),
        command_id=complete_cmd_id,
        idempotency_key=f"complete-idem-{task_id}",
        request_digest=request_digest(intent, ctrl_req),
    )
    digest = "sha256:" + "a" * 64
    source_commit = decl["source_ref"]["revision"]
    basis = CompletionBasis(
        requirement_ref=EngineeringRef.model_validate(decl["requirement_ref"]),
        acceptance_assets_ref=EngineeringRef.model_validate(decl["acceptance_assets_ref"]),
        final_candidate_ref=EngineeringRef(
            kind="candidate", object_id=f"cand-{task_id}", revision="1",
            authority="integration", digest=digest, digest_algorithm="sha256",
        ),
        integrated_source_ref=EngineeringRef(
            kind="source", object_id=decl["source_ref"]["object_id"], revision=source_commit,
            authority="projects", digest=digest, digest_algorithm="sha256",
        ),
        input_set_ref=EngineeringRef(
            kind="input_set", object_id=f"iset-{task_id}", revision="1",
            authority="collaboration", digest=digest, digest_algorithm="sha256",
        ),
        input_validity_revision=int(row["input_validity_revision"]),
        required_check_ids=("build_verified",),
        required_evidence_refs=(
            EngineeringRef(
                kind="evidence", object_id=f"ev-{task_id}", revision="1",
                authority="integration", digest=digest, digest_algorithm="sha256",
            ),
        ),
        human_test=HumanTestCompletionFact(
            policy_ref=EngineeringRef.model_validate(decl["human_test_policy_ref"]),
            is_completion_gate=False,
            policy_current=True,
        ),
    )
    report_id = f"report-{task_id}"
    report = TaskCompletionReport(
        report_id=report_id,
        task_id=task_id,
        completion_command=TaskControlCommand(envelope=envelope, request=ctrl_req),
        committed_version=int(row["version"]) + 1,
        committed_control_revision=int(row["control_revision"]) + 1,
        committed_at_utc=now,
        basis=basis,
    )
    with UnitOfWork(admin) as uow:
        uow.connection.execute(
            insert(task_completion_reports).values(
                report_id=report_id,
                task_id=task_id,
                command_id=complete_cmd_id,
                report_json=report.model_dump(mode="json"),
                report_digest=contract_digest(report),
            )
        )
        uow.connection.execute(
            update(tasks)
            .where(tasks.c.task_id == task_id)
            .values(
                state="completed",
                version=report.committed_version,
                control_revision=report.committed_control_revision,
                ordinary_progress_closed=True,
                completion_report_id=report_id,
            )
        )
    return {
        "task_id": task_id,
        "report_id": report_id,
        "version": report.committed_version,
        "control_revision": report.committed_control_revision,
        "input_validity_revision": int(row["input_validity_revision"]),
    }


def _paginate_tasks(client: TestClient, project_id: str, *, limit: int) -> tuple[list[dict], int, int]:
    items: list[dict] = []
    pages = 0
    cursor = None
    total_count = -1
    while True:
        params: dict[str, object] = {"limit": limit}
        if cursor is not None:
            params["after"] = cursor
        resp = client.get(f"/api/projects/{project_id}/tasks", params=params)
        assert resp.status_code == 200, (resp.status_code, resp.text)
        body = resp.json()
        if total_count < 0:
            total_count = int(body["total_count"])
        page_items = body["items"]
        assert len(page_items) <= limit
        items.extend(page_items)
        pages += 1
        cursor = body.get("next_cursor")
        if cursor is None:
            break
        assert pages <= 30, "分页超过预期页数"
    ids = [item["task_id"] for item in items]
    assert len(ids) == len(set(ids)), f"翻页存在重复任务：{ids}"
    return items, pages, total_count


def _build_client(hub) -> TestClient:
    delivery_app = DeliveryApplication(
        hub.api.normal, hub.api.control, enqueue_deployment=lambda *_a, **_k: None, autopilot_client=hub.client,
    )
    app = build_queries_app(hub, delivery_app=delivery_app, sync_epoch="task-title-pin-epoch")
    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
    return TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})


def _check_auto_title_via_http(hub) -> dict[str, object]:
    """通过真实 POST /api/projects/{project_id}/project-tasks 验证不传/传空 title 自动生成标题。"""
    client = _build_client(hub)
    try:
        with task_project(hub) as template:
            base_payload = template.model_dump(mode="json", exclude_unset=True)

            # 1. 不传 title 字段
            payload_omitted = dict(base_payload)
            payload_omitted.pop("title", None)
            payload_omitted["goal"] = "## 1. 自动生成首页观测指南标题。\n后续详细补充说明内容"
            r1 = client.post(
                f"/api/projects/{HANDBOOK_PROJECT}/project-tasks",
                headers={"Idempotency-Key": "auto-title-omitted"},
                json=payload_omitted,
            )
            assert r1.status_code == 201, (r1.status_code, r1.text)
            tid_omitted = r1.json()["task"]["task_id"]

            # 2. 传空字符串 title=""，超过 40 字符在分句标点处自然截断
            payload_empty = dict(base_payload)
            payload_empty["title"] = ""
            payload_empty["goal"] = (
                "> - 修复夜间模式对比度问题，同时保留高亮度配色选项，确保移动端和小屏设备在弱光环境下也清晰可读"
            )
            r2 = client.post(
                f"/api/projects/{HANDBOOK_PROJECT}/project-tasks",
                headers={"Idempotency-Key": "auto-title-empty"},
                json=payload_empty,
            )
            assert r2.status_code == 201, (r2.status_code, r2.text)
            tid_empty = r2.json()["task"]["task_id"]

            v1 = client.get(f"/api/tasks/{tid_omitted}").json()
            v2 = client.get(f"/api/tasks/{tid_empty}").json()
            assert v1["title"] == "自动生成首页观测指南标题。", v1
            assert v1["declaration"]["title"] == "自动生成首页观测指南标题。", v1
            assert v1["pinned"] is False and v1["pinned_at"] is None

            assert v2["title"] == "修复夜间模式对比度问题，同时保留高亮度配色选项", v2
            assert v2["declaration"]["title"] == "修复夜间模式对比度问题，同时保留高亮度配色选项", v2

            listed = client.get(f"/api/projects/{HANDBOOK_PROJECT}/tasks", params={"limit": 20}).json()["items"]
            by_id = {item["task_id"]: item for item in listed}
            assert by_id[tid_omitted]["title"] == v1["title"]
            assert by_id[tid_empty]["title"] == v2["title"]
            return {
                "omitted_title_task_id": tid_omitted,
                "omitted_generated_title": v1["title"],
                "empty_title_task_id": tid_empty,
                "empty_generated_title": v2["title"],
            }
    finally:
        client.close()


def _check_rename_pin_pagination_and_guards(fixture, hub) -> dict[str, object]:
    """验证改名（进行中与已完成）、置顶/取消置顶排序、游标分页、乐观锁、空更新与幂等重放。"""
    project_id = "task-title-pin"
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    client = _build_client(hub)
    try:
        proj = create_project(hub, project_id, "任务改名与置顶验证")
        proj_rev = proj.project.revision
        source_ref = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="pin-repo")

        # 创建 8 个任务并人为错开 created_at 确保确定性基准排序
        created_ids: list[str] = []
        base_ts = datetime.now(UTC) - timedelta(minutes=20)
        for idx in range(1, 9):
            res = create_draft_task(
                hub.api.normal,
                hub.tasks,
                hub.actor,
                project_id,
                proj_rev,
                source_ref,
                title=f"原始任务标题-{idx:02d}",
                key=f"pin-task-{idx:02d}",
            )
            created_ids.append(res.task_id)

        with UnitOfWork(admin) as uow:
            for idx, tid in enumerate(created_ids):
                uow.connection.execute(
                    update(tasks)
                    .where(tasks.c.task_id == tid)
                    .values(created_at=base_ts + timedelta(seconds=idx * 10))
                )
            # 将第 1 个任务设为 active（进行中）
            uow.connection.execute(
                update(tasks)
                .where(tasks.c.task_id == created_ids[0])
                .values(state="active", input_status="valid")
            )

        active_id = created_ids[0]
        completed_id = created_ids[1]
        completed_info = _seed_completed_task(hub, admin, project_id, completed_id)

        # ---- 1. 修改进行中任务标题 + 核对声明不可变、详情、列表、搜索、收件箱 ----
        with hub.api.control.connect() as conn:
            decl_before_active = conn.execute(
                select(task_declarations.c.declaration_json, task_declarations.c.declaration_digest)
                .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
                .where(tasks.c.task_id == active_id)
            ).mappings().one()

        active_before = client.get(f"/api/tasks/{active_id}").json()
        assert active_before["title"] == "原始任务标题-01"
        assert active_before["state"] == "active"

        r_rename_active = client.patch(
            f"/api/tasks/{active_id}",
            headers={"Idempotency-Key": "rename-active-1"},
            json={"expected_version": active_before["version"], "title": "  已改名活跃任务-Alpha  "},
        )
        assert r_rename_active.status_code == 200, (r_rename_active.status_code, r_rename_active.text)
        body_ra = r_rename_active.json()
        assert body_ra["outcome"] == "updated"
        assert body_ra["code"] == "task_updated"
        assert body_ra["state"] == "active"
        assert body_ra["version"] == active_before["version"] + 1
        assert body_ra["control_revision"] == active_before["control_revision"]
        assert body_ra["input_validity_revision"] == active_before["input_validity_revision"]

        active_after = client.get(f"/api/tasks/{active_id}").json()
        assert active_after["title"] == "已改名活跃任务-Alpha"
        assert active_after["declaration"]["title"] == "原始任务标题-01"
        assert active_after["ordinary_progress_closed"] == active_before["ordinary_progress_closed"]

        # 核对 task_declarations 物理记录不可变
        with hub.api.control.connect() as conn:
            decl_after_active = conn.execute(
                select(task_declarations.c.declaration_json, task_declarations.c.declaration_digest)
                .select_from(tasks.join(task_declarations, task_declarations.c.declaration_id == tasks.c.declaration_id))
                .where(tasks.c.task_id == active_id)
            ).mappings().one()
        assert decl_after_active["declaration_json"] == decl_before_active["declaration_json"]
        assert decl_after_active["declaration_digest"] == decl_before_active["declaration_digest"]

        # 列表与搜索（同时支持按新标题和旧声明标题检索）
        search_new = client.get(f"/api/projects/{project_id}/tasks", params={"search": "Alpha"}).json()
        assert [item["task_id"] for item in search_new["items"]] == [active_id]
        assert search_new["items"][0]["title"] == "已改名活跃任务-Alpha"

        search_old = client.get(f"/api/projects/{project_id}/tasks", params={"search": "原始任务标题-01"}).json()
        assert [item["task_id"] for item in search_old["items"]] == [active_id]
        assert search_old["items"][0]["title"] == "已改名活跃任务-Alpha"

        # 收件箱中活跃任务也同步显示新标题
        inbox_body = client.get(f"/api/projects/{project_id}/inbox").json()
        inbox_titles = {
            item["task_id"]: item["title"]
            for section in ("running_pipelines", "task_attentions", "human_tests")
            for item in inbox_body.get(section, ())
        }
        assert inbox_titles.get(active_id) == "已改名活跃任务-Alpha", inbox_titles

        # ---- 2. 修改已完成（completed）任务标题 ----
        comp_before = client.get(f"/api/tasks/{completed_id}").json()
        assert comp_before["state"] == "completed"
        assert comp_before["ordinary_progress_closed"] is True
        assert comp_before["completion_report_id"] == completed_info["report_id"]
        assert comp_before["title"] == "原始任务标题-02"

        r_rename_comp = client.patch(
            f"/api/tasks/{completed_id}",
            headers={"Idempotency-Key": "rename-completed-1"},
            json={"expected_version": comp_before["version"], "title": "已完成任务归档名-Beta"},
        )
        assert r_rename_comp.status_code == 200, (r_rename_comp.status_code, r_rename_comp.text)
        body_rc = r_rename_comp.json()
        assert body_rc["outcome"] == "updated"
        assert body_rc["state"] == "completed"
        assert body_rc["version"] == comp_before["version"] + 1
        assert body_rc["control_revision"] == comp_before["control_revision"]
        assert body_rc["input_validity_revision"] == comp_before["input_validity_revision"]
        assert body_rc["completion_report_id"] == completed_info["report_id"]

        comp_after = client.get(f"/api/tasks/{completed_id}").json()
        assert comp_after["title"] == "已完成任务归档名-Beta"
        assert comp_after["declaration"]["title"] == "原始任务标题-02"
        assert comp_after["ordinary_progress_closed"] is True

        search_comp = client.get(f"/api/projects/{project_id}/tasks", params={"search": "Beta"}).json()
        assert [item["task_id"] for item in search_comp["items"]] == [completed_id]
        assert search_comp["items"][0]["title"] == "已完成任务归档名-Beta"

        # ---- 3. 置顶与取消置顶排序 + 多页游标分页无漏项无重复 ----
        # 初始无置顶：按 created_at 降序 [T8, T7, T6, T5, T4, T3, T2, T1]
        t1, t2, t3, t4, t5, t6, t7, t8 = created_ids
        initial_all = client.get(f"/api/projects/{project_id}/tasks", params={"limit": 20}).json()["items"]
        assert [item["task_id"] for item in initial_all] == [t8, t7, t6, t5, t4, t3, t2, t1]
        assert all(item["pinned"] is False and item["pinned_at"] is None for item in initial_all)

        # 先置顶 T2（已完成任务），再置顶 T5（draft 任务），最后置顶 T1（活跃任务）
        def _patch(tid: str, payload: dict, idem: str):
            r = client.patch(f"/api/tasks/{tid}", headers={"Idempotency-Key": idem}, json=payload)
            assert r.status_code == 200, (tid, payload, r.status_code, r.text)
            return r.json()

        v_t2 = client.get(f"/api/tasks/{t2}").json()["version"]
        _patch(t2, {"expected_version": v_t2, "pinned": True}, "pin-t2-1")
        time.sleep(0.02)

        v_t5 = client.get(f"/api/tasks/{t5}").json()["version"]
        _patch(t5, {"expected_version": v_t5, "title": "置顶任务-05", "pinned": True}, "pin-t5-1")
        time.sleep(0.02)

        v_t1 = client.get(f"/api/tasks/{t1}").json()["version"]
        _patch(t1, {"expected_version": v_t1, "pinned": True}, "pin-t1-1")

        expected_pinned_order = [t1, t5, t2, t8, t7, t6, t4, t3]
        full_pinned = client.get(f"/api/projects/{project_id}/tasks", params={"limit": 20}).json()["items"]
        assert [item["task_id"] for item in full_pinned] == expected_pinned_order
        for idx, item in enumerate(full_pinned):
            if idx < 3:
                assert item["pinned"] is True and item["pinned_at"] is not None, item
            else:
                assert item["pinned"] is False and item["pinned_at"] is None, item
        assert full_pinned[1]["title"] == "置顶任务-05"

        t1_view = client.get(f"/api/tasks/{t1}").json()
        assert t1_view["pinned"] is True and t1_view["pinned_at"] is not None

        # limit=2 与 limit=3 多页游标翻页严格等价于完整顺序（跨置顶与未置顶分界）
        paged_2, pages_2, total_2 = _paginate_tasks(client, project_id, limit=2)
        assert [item["task_id"] for item in paged_2] == expected_pinned_order
        assert total_2 == 8 and pages_2 == 4

        paged_3, pages_3, total_3 = _paginate_tasks(client, project_id, limit=3)
        assert [item["task_id"] for item in paged_3] == expected_pinned_order
        assert total_3 == 8 and pages_3 == 3

        # 非法游标（含旧 2 元素格式与 pinned_flag=0 但 sort_ts != created_at）必须返回 400 invalid_cursor
        old_two_elem = base64.urlsafe_b64encode(
            json.dumps([datetime.now(UTC).isoformat(), t1], separators=(",", ":")).encode("utf-8")
        ).rstrip(b"=").decode("ascii")
        mismatch_unpinned = base64.urlsafe_b64encode(
            json.dumps([0, 1700000000000000, 1700000001000000, t1], separators=(",", ":")).encode("utf-8")
        ).rstrip(b"=").decode("ascii")
        for bad in ("YWJjZGVm", old_two_elem, mismatch_unpinned):
            r_bad = client.get(f"/api/projects/{project_id}/tasks", params={"limit": 2, "after": bad})
            assert r_bad.status_code == 400 and r_bad.json()["code"] == "invalid_cursor", (
                bad, r_bad.status_code, r_bad.text,
            )

        # 取消置顶 T5：T5 回到未置顶区间（按原创建时间排在 T6 与 T4 之间）
        v_t5_now = client.get(f"/api/tasks/{t5}").json()["version"]
        _patch(t5, {"expected_version": v_t5_now, "pinned": False}, "unpin-t5-1")
        t5_view = client.get(f"/api/tasks/{t5}").json()
        assert t5_view["pinned"] is False and t5_view["pinned_at"] is None

        expected_after_unpin = [t1, t2, t8, t7, t6, t5, t4, t3]
        paged_after_unpin, _, _ = _paginate_tasks(client, project_id, limit=3)
        assert [item["task_id"] for item in paged_after_unpin] == expected_after_unpin

        # ---- 4. 乐观锁冲突、空更新拒绝与同幂等键重放 ----
        cur_t3 = client.get(f"/api/tasks/{t3}").json()
        cur_v = cur_t3["version"]

        # 4a. 乐观锁冲突（传过期/错误 expected_version）
        r_conflict = client.patch(
            f"/api/tasks/{t3}",
            headers={"Idempotency-Key": f"conflict-{uuid4().hex[:8]}"},
            json={"expected_version": cur_v + 5, "title": "不应生效的标题"},
        )
        assert r_conflict.status_code == 409, (r_conflict.status_code, r_conflict.text)
        conflict_body = r_conflict.json()
        assert conflict_body["outcome"] == "rejected"
        assert conflict_body["code"] == "resource_revision_conflict"
        assert client.get(f"/api/tasks/{t3}").json()["title"] == "原始任务标题-03"

        # 4b. 空更新 / 空白标题 -> HTTP 422 拒绝
        for bad_payload in (
            {"expected_version": cur_v},
            {"expected_version": cur_v, "title": None, "pinned": None},
            {"expected_version": cur_v, "title": ""},
            {"expected_version": cur_v, "title": "   "},
        ):
            r_422 = client.patch(
                f"/api/tasks/{t3}",
                headers={"Idempotency-Key": f"invalid-{uuid4().hex[:8]}"},
                json=bad_payload,
            )
            assert r_422.status_code == 422, (bad_payload, r_422.status_code, r_422.text)

        # 4c. 同幂等键重放返回原结果，不重复递增 version；同键不同内容返回 409 idempotency_digest_conflict
        replay_key = f"replay-meta-{uuid4().hex[:8]}"
        first = client.patch(
            f"/api/tasks/{t3}",
            headers={"Idempotency-Key": replay_key},
            json={"expected_version": cur_v, "title": "幂等重放标题", "pinned": True},
        )
        assert first.status_code == 200, (first.status_code, first.text)
        second = client.patch(
            f"/api/tasks/{t3}",
            headers={"Idempotency-Key": replay_key},
            json={"expected_version": cur_v, "title": "幂等重放标题", "pinned": True},
        )
        assert second.status_code == 200, (second.status_code, second.text)
        assert second.json() == first.json()
        assert client.get(f"/api/tasks/{t3}").json()["version"] == cur_v + 1

        digest_conflict = client.patch(
            f"/api/tasks/{t3}",
            headers={"Idempotency-Key": replay_key},
            json={"expected_version": cur_v, "title": "不同内容", "pinned": True},
        )
        assert digest_conflict.status_code == 409, (digest_conflict.status_code, digest_conflict.text)
        assert digest_conflict.json()["code"] == "idempotency_digest_conflict"

        return {
            "active_renamed": active_after["title"],
            "completed_renamed": comp_after["title"],
            "declaration_immutable": True,
            "pinned_order_verified": True,
            "unpin_order_verified": True,
            "pagination_limit_2_pages": pages_2,
            "pagination_limit_3_pages": pages_3,
            "invalid_cursor_400": True,
            "optimistic_lock_409": True,
            "empty_update_422": True,
            "idempotent_replay_ok": True,
            "idempotency_digest_conflict_409": True,
        }
    finally:
        client.close()
        admin.dispose()


def _check_migration_0005_downgrade_roundtrip(fixture) -> dict[str, object]:
    """验证 0005_task_title_and_pin 在真实 PostgreSQL 上可执行 downgrade 再 upgrade 往返。"""
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    try:
        config = AlembicConfig()
        config.set_main_option("script_location", str(MIGRATIONS_DIR))
        with admin.connect() as conn:
            config.attributes["connection"] = conn
            alembic_command.downgrade(config, "0004_agent_harness_threads")
            conn.commit()
            cols_after_down = {c["name"] for c in sa_inspect(conn).get_columns("tasks", schema="cloudhelm")}
            idxs_after_down = {i["name"] for i in sa_inspect(conn).get_indexes("tasks", schema="cloudhelm")}
            assert "display_title" not in cols_after_down and "pinned_at" not in cols_after_down
            assert "ix_tasks_project_pinned_page" not in idxs_after_down

            alembic_command.upgrade(config, "0005_task_title_and_pin")
            conn.commit()
            cols_after_up = {c["name"] for c in sa_inspect(conn).get_columns("tasks", schema="cloudhelm")}
            idxs_after_up = {i["name"] for i in sa_inspect(conn).get_indexes("tasks", schema="cloudhelm")}
            assert {"display_title", "pinned_at"} <= cols_after_up
            assert "ix_tasks_project_pinned_page" in idxs_after_up
        return {"downgrade_to_0004": True, "reupgrade_to_0005": True}
    finally:
        admin.dispose()


def main() -> int:
    started_at = datetime.now(UTC).isoformat()
    unit_report = _check_derive_title_and_contracts()
    with isolated_hub() as source, services(*source) as hub:
        http_auto_report = _check_auto_title_via_http(hub)
    with isolated_hub() as source, services(*source) as hub:
        rename_pin_report = _check_rename_pin_pagination_and_guards(source[0], hub)
        downgrade_report = _check_migration_0005_downgrade_roundtrip(source[0])
    print(
        json.dumps(
            {
                "status": "passed",
                "method": "task-title-and-pin-r1",
                "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "auto_title_rules": unit_report,
                "auto_title_http": http_auto_report,
                "rename_pin_pagination": rename_pin_report,
                "migration_downgrade_roundtrip": downgrade_report,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
