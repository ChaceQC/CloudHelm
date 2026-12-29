"""任务 awaiting_reply 阶段判定单测及真实数据库单查/批查/收件箱一致性测试。"""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import hashlib
import importlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.project_inputs import create_bound_task, project_checks
from modules.delivery.deployment_application import DeliveryApplication
from modules.queries.task_progress_eval import TaskStageInputs, evaluate_task_progress
from modules.releases.commands import ReleaseApplication
from modules.tasks.guards import read_task
from modules.tasks.tables import work_items
from modules.workflow.tables import autopilot_jobs
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.tasks.results import TaskBlocker
from packages.contracts.workspaces.git import CandidateSnapshot, RegisteredGitSource, WorkspaceBinding
from tests.fixtures.hub import _save_seed_command, isolated_hub, services
from tests.integration.queries._support import (
    API_SCHEMA,
    build_queries_app,
    create_project,
    create_secret_key_file,
    register_synthetic_source,
)

AUTH_MOD = importlib.import_module("services.hub-api.auth")


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _active_task_mapping(task_id: str = "task-1") -> dict[str, object]:
    return {
        "task_id": task_id,
        "project_id": "proj-1",
        "state": "active",
        "version": 3,
        "control_revision": 1,
        "input_validity_revision": 1,
        "input_status": "valid",
        "cancel_requested_at": None,
        "ordinary_progress_closed": False,
    }


def _wi(work_item_id: str = "wi-1", state: str = "running", *, required: bool = True):
    return SimpleNamespace(
        work_item_id=work_item_id,
        state=state,
        required=required,
        blocked_reason=None,
    )


def _merged_entry_stub() -> MergeQueueEntry:
    now = datetime.now(UTC)
    commit = "a" * 40
    source = RegisteredGitSource(
        project_id="proj-1",
        source_id="repo-1",
        source_revision=1,
        kind="managed_bare",
        target_branch="refs/heads/main",
        source_prefix="",
        object_format="sha1",
        access_mode="read_write",
    )
    binding = WorkspaceBinding(
        workspace_id="ws-1",
        project_id="proj-1",
        task_id="task-1",
        work_item_id="wi-1",
        owner_user_id="user-1",
        source_id="repo-1",
        source_revision=1,
        source_revision_id="srev-1",
        base_commit=commit,
        workspace_revision=2,
        write_generation=2,
    )
    candidate = CandidateSnapshot(
        binding=binding,
        source_revision_id="srev-1",
        candidate_kind="workspace_candidate",
        candidate_id="cand-1",
        candidate_commit="b" * 40,
        parent_commit=commit,
        freeze_operation_id="freeze-1",
        storage_id="candidate-" + "0" * 64,
        manifest_digest=_sha256_text("mf-1"),
    )
    return MergeQueueEntry(
        entry_id="merge-1",
        command_id="cmd-1",
        project_id="proj-1",
        task_id="task-1",
        version=3,
        control_revision=1,
        input_validity_revision=1,
        source_input_set_ref={
            "kind": "input_set",
            "object_id": "input-1",
            "revision": "1",
            "authority": "tasks",
            "digest": _sha256_text("input-1"),
            "digest_algorithm": "sha256",
        },
        source=source,
        candidate=candidate,
        state="merged",
        attempt_id="attempt-1",
        acceptance_mode="none",
        created_at=now,
    )


def run_unit_checks() -> list[str]:
    """纯内存判定矩阵：覆盖 awaiting_reply、starting、developing、子 Agent 隔离与合入后分支。"""
    passed: list[str] = []
    task = _active_task_mapping()
    now = datetime.now(UTC)

    # 1. 全 pending 且未跑过主会话 -> starting
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "pending"),),
        has_waiting_input_main_session=False,
    ))
    assert (stage, att) == ("starting", None), (stage, att)
    passed.append("all_pending_without_main_session_is_starting")

    # 2. 主会话 waiting_input 且无活跃 Run / 无待跑作业 -> awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("awaiting_reply", None), (stage, att)
    passed.append("main_session_waiting_input_is_awaiting_reply")

    # 3. 仅由最新主 developer Run (succeeded + agent_waiting_input) 也能识别 awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_runs=({
            "run_id": "r-1",
            "session_id": "s-1",
            "state": "succeeded",
            "created_at": now,
            "role": "developer",
            "work_item_id": "wi-1",
            "result_json": {"turn": {"reason_code": "agent_waiting_input"}},
        },),
    ))
    assert (stage, att) == ("awaiting_reply", None), (stage, att)
    passed.append("latest_developer_run_waiting_input_is_awaiting_reply")

    # 4. 活跃 Run（主会话或子 Agent）存在时，立即为 developing
    for role in ("developer", "subagent_write", "subagent_readonly"):
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task,
            work_items=(_wi("wi-1", "running"),),
            active_roles=frozenset({role}),
            has_waiting_input_main_session=True,
        ))
        assert (stage, att) == ("developing", None), (role, stage, att)
    passed.append("active_roles_override_waiting_input_to_developing")

    # 5. 存在排队中的自动推进作业或人工测试返工作业时，保持 developing；仅残留已完成会话前的 task.start_initial 仍为 awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        pending_autopilot_actions=frozenset({"task.after_agent_run"}),
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        pending_autopilot_actions=frozenset({"task.start_initial"}),
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("awaiting_reply", None), (stage, att)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        has_human_test_rework_job=True,
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    passed.append("pending_autopilot_keeps_developing")

    # 6. 子 Agent 停在 agent_waiting_input 而主会话处于其他状态时，不误判 awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_runs=(
            {
                "run_id": "r-sub",
                "session_id": "s-sub",
                "state": "succeeded",
                "created_at": now,
                "role": "subagent_write",
                "work_item_id": "wi-sub",
                "result_json": {"turn": {"reason_code": "agent_waiting_input"}},
            },
            {
                "run_id": "r-main",
                "session_id": "s-main",
                "state": "succeeded",
                "created_at": now - timedelta(seconds=10),
                "role": "developer",
                "work_item_id": "wi-1",
                "result_json": {"turn": {"reason_code": "agent_operation_waiting"}},
            },
        ),
        has_waiting_input_main_session=False,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    passed.append("subagent_waiting_input_does_not_trigger_awaiting_reply")

    # 7. 同工作项有更新的主会话 run 为 agent_continue_required 时，不被旧主会话的 agent_waiting_input 误导
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_runs=(
            {
                "run_id": "r-new",
                "session_id": "s-new",
                "state": "succeeded",
                "created_at": now,
                "role": "developer",
                "work_item_id": "wi-1",
                "result_json": {"turn": {"reason_code": "agent_continue_required"}},
            },
            {
                "run_id": "r-old",
                "session_id": "s-old",
                "state": "succeeded",
                "created_at": now - timedelta(minutes=5),
                "role": "developer",
                "work_item_id": "wi-1",
                "result_json": {"turn": {"reason_code": "agent_waiting_input"}},
            },
        ),
        has_waiting_input_main_session=False,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    passed.append("newer_developer_session_shadows_older_waiting_input_run")

    # 8. 暂停后恢复产生的 waiting_user + agent_waiting_input 作业不误报 blocked 警报，返回 awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_finished_job={
            "state": "waiting_user",
            "reason_code": "agent_waiting_input",
            "finished_at": now + timedelta(seconds=10),
        },
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("awaiting_reply", None), (stage, att)
    passed.append("resume_job_agent_waiting_input_returns_awaiting_reply")

    # 9. 其他 waiting_user 作业（如 auto_continue_limit_reached）仍正常进入 needs_attention
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_finished_job={
            "state": "waiting_user",
            "reason_code": "auto_continue_limit_reached",
            "finished_at": now + timedelta(seconds=10),
        },
        has_waiting_input_main_session=True,
    ))
    assert stage == "needs_attention" and att is not None and att.code == "auto_continue_limit_reached", (stage, att)
    passed.append("other_waiting_user_job_keeps_needs_attention")

    # 10. 已合入且必需工作项全部提交时，合入后完成流程不受 awaiting_reply 破坏
    merged = _merged_entry_stub()
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"),),
        latest_merge_entry=merged,
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("completing", None), (stage, att)
    passed.append("merged_all_delivered_keeps_completing")

    # 11. 已合入但工作项回到 running 且有未解决返工阻塞时，仍优先报 rework_unresolved
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        blockers=(TaskBlocker(code="rework_unresolved"),),
        latest_merge_entry=merged,
        has_waiting_input_main_session=True,
    ))
    assert stage == "needs_attention" and att is not None and att.code == "rework_unresolved", (stage, att)
    passed.append("merged_rework_unresolved_keeps_needs_attention")

    # 12. 已合入且无阻塞返工但必需工作项重新开发中停在 waiting_input -> awaiting_reply
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "running"),),
        latest_merge_entry=merged,
        has_waiting_input_main_session=True,
    ))
    assert (stage, att) == ("awaiting_reply", None), (stage, att)
    passed.append("merged_redelivering_waiting_input_returns_awaiting_reply")

    return passed


def _assert_views(api: TestClient, project_id: str, task_id: str, *, expected_stage: str, in_running_pipelines: bool):
    detail = api.get(f"/api/tasks/{task_id}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()

    listed_resp = api.get(f"/api/projects/{project_id}/tasks", params={"limit": 50})
    assert listed_resp.status_code == 200, listed_resp.text
    listed = next(item for item in listed_resp.json()["items"] if item["task_id"] == task_id)

    inbox_resp = api.get(f"/api/projects/{project_id}/inbox")
    assert inbox_resp.status_code == 200, inbox_resp.text
    inbox = inbox_resp.json()

    assert detail_body["stage"] == listed["stage"] == expected_stage, (
        task_id, detail_body["stage"], listed["stage"], expected_stage,
    )
    assert detail_body["attention"] is None and listed["attention"] is None, (
        task_id, detail_body["attention"], listed["attention"],
    )
    pipe_ids = {item["task_id"] for item in inbox["running_pipelines"]}
    att_ids = {item["task_id"] for item in inbox["task_attentions"]}
    ht_ids = {item["task_id"] for item in inbox["human_tests"]}
    assert (task_id in pipe_ids) is in_running_pipelines, (task_id, pipe_ids, expected_stage)
    assert task_id not in att_ids and task_id not in ht_ids, (task_id, att_ids, ht_ids)


def run_db_consistency_checks() -> list[str]:
    """在真实隔离 PostgreSQL 与 Hub API 上验证单查、批查和收件箱一致性。"""
    passed: list[str] = []
    with TemporaryDirectory(prefix="ch-awaiting-reply-") as root:
        root_path = Path(root)
        delivery_key = create_secret_key_file(root_path, "delivery-secret.key")
        with patch.dict(os.environ, {
            "CLOUDHELM_STATE_ROOT": root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
        }):
            with isolated_hub() as source, services(*source) as hub:
                delivery_app = DeliveryApplication(
                    hub.api.normal, hub.api.control,
                    enqueue_deployment=lambda *_a, **_k: None,
                    autopilot_client=hub.client,
                )
                releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
                project_id = "awaiting-reply-proj"
                proj = create_project(hub, project_id, "等待回复阶段一致性项目")
                proj_rev = proj.project.revision
                src_ref = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="repo-ar")

                with ExitStack() as stack:
                    app = build_queries_app(
                        hub,
                        delivery_app=delivery_app,
                        releases_app=releases_app,
                        sync_epoch="awaiting-reply-epoch",
                    )
                    app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
                    app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
                    api = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
                    stack.callback(api.close)

                    with UnitOfWork(hub.api.normal) as uow:
                        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)

                        # 任务 1：主开发会话处于 waiting_input，无活跃 Run 与 pending autopilot
                        t1 = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "ar-t1", src_ref, project_checks(None),
                            title="主会话等待回复任务", goal="测试 awaiting_reply 与重新启动 Run 恢复 developing",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        wi1 = uow.connection.scalar(select(work_items.c.work_item_id).where(work_items.c.task_id == t1))
                        uow.connection.execute(update(work_items).where(work_items.c.work_item_id == wi1).values(state="running"))
                        env1, _ = _save_seed_command(uow, hub.actor, project_id, "seed-ar-1", "t1")
                        sid1 = f"sess-ar-1-{uuid4().hex[:8]}"
                        rid1 = f"run-ar-1-{uuid4().hex[:8]}"
                        uow.connection.execute(insert(agent_sessions).values(
                            session_id=sid1, session_kind="primary", title="主开发会话",
                            task_id=t1, work_item_id=wi1, source_command_id=env1.command_id,
                            state="waiting_input", epoch_id="ep-1", last_activity_at=now,
                        ))
                        uow.connection.execute(insert(agent_runs).values(
                            run_id=rid1, session_id=sid1, source_command_id=env1.command_id,
                            workflow_id=f"wf-{rid1}", request_digest=_sha256_text(rid1),
                            start_json={"policy": {"role": "developer"}, "context": {"work_item_id": wi1}},
                            state="succeeded",
                            result_json={"turn": {"reason_code": "agent_waiting_input"}},
                            created_at=now,
                        ))

                        # 任务 2：主会话 idle（最新 Run 为 agent_continue_required），仅子 Agent 停在 waiting_input
                        t2 = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "ar-t2", src_ref, project_checks(None),
                            title="仅子代理等待输入任务", goal="验证子 Agent waiting_input 不会误触发 awaiting_reply",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        t2_row = read_task(uow.connection, t2)
                        wi2 = uow.connection.scalar(select(work_items.c.work_item_id).where(work_items.c.task_id == t2))
                        wi2_sub = f"wi-sub-{uuid4().hex[:8]}"
                        uow.connection.execute(update(work_items).where(work_items.c.work_item_id == wi2).values(state="running"))
                        uow.connection.execute(insert(work_items).values(
                            work_item_id=wi2_sub, task_id=t2, declaration_id=t2_row["declaration_id"],
                            revision=1, state="running", required=False, goal="子代理工作项",
                        ))
                        env2, _ = _save_seed_command(uow, hub.actor, project_id, "seed-ar-2", "t2")
                        sid2_main = f"sess-ar-2-main-{uuid4().hex[:8]}"
                        sid2_sub = f"sess-ar-2-sub-{uuid4().hex[:8]}"
                        uow.connection.execute(insert(agent_sessions).values([
                            {
                                "session_id": sid2_main, "parent_session_id": None, "session_kind": "primary",
                                "title": "主会话", "task_id": t2, "work_item_id": wi2,
                                "source_command_id": env2.command_id, "state": "idle",
                                "epoch_id": "ep-1", "last_activity_at": now,
                            },
                            {
                                "session_id": sid2_sub, "parent_session_id": sid2_main, "session_kind": "subagent_write",
                                "title": "写子代理", "task_id": t2, "work_item_id": wi2_sub,
                                "source_command_id": env2.command_id, "state": "waiting_input",
                                "epoch_id": "ep-1", "last_activity_at": now + timedelta(seconds=1),
                            },
                        ]))
                        uow.connection.execute(insert(agent_runs).values([
                            {
                                "run_id": f"run-ar-2-m-{uuid4().hex[:6]}", "session_id": sid2_main,
                                "source_command_id": env2.command_id, "workflow_id": f"wf-2m-{uuid4().hex[:6]}",
                                "request_digest": _sha256_text("2m"),
                                "start_json": {"policy": {"role": "developer"}, "context": {"work_item_id": wi2}},
                                "state": "succeeded",
                                "result_json": {"turn": {"reason_code": "agent_continue_required"}},
                                "created_at": now,
                            },
                            {
                                "run_id": f"run-ar-2-s-{uuid4().hex[:6]}", "session_id": sid2_sub,
                                "source_command_id": env2.command_id, "workflow_id": f"wf-2s-{uuid4().hex[:6]}",
                                "request_digest": _sha256_text("2s"),
                                "start_json": {"policy": {"role": "subagent_write"}, "context": {"work_item_id": wi2_sub}},
                                "state": "succeeded",
                                "result_json": {"turn": {"reason_code": "agent_waiting_input"}},
                                "created_at": now + timedelta(seconds=1),
                            },
                        ]))

                        # 任务 3：同工作项存在旧主会话 waiting_input 与较新主会话 idle -> 以最新主会话为准
                        t3 = create_bound_task(
                            uow, hub.actor, project_id, proj_rev, "ar-t3", src_ref, project_checks(None),
                            title="多主会话排序任务", goal="验证同工作项多个主会话时以最新主会话为准",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        wi3 = uow.connection.scalar(select(work_items.c.work_item_id).where(work_items.c.task_id == t3))
                        uow.connection.execute(update(work_items).where(work_items.c.work_item_id == wi3).values(state="running"))
                        env3, _ = _save_seed_command(uow, hub.actor, project_id, "seed-ar-3", "t3")
                        sid3_old = f"sess-ar-3-old-{uuid4().hex[:8]}"
                        sid3_new = f"sess-ar-3-new-{uuid4().hex[:8]}"
                        uow.connection.execute(insert(agent_sessions).values([
                            {
                                "session_id": sid3_old, "parent_session_id": None, "session_kind": "primary",
                                "title": "旧主会话", "task_id": t3, "work_item_id": wi3,
                                "source_command_id": env3.command_id, "state": "waiting_input",
                                "epoch_id": "ep-1", "last_activity_at": now - timedelta(minutes=10),
                                "created_at": now - timedelta(minutes=10),
                            },
                            {
                                "session_id": sid3_new, "parent_session_id": None, "session_kind": "primary",
                                "title": "新主会话", "task_id": t3, "work_item_id": wi3,
                                "source_command_id": env3.command_id, "state": "idle",
                                "epoch_id": "ep-2", "last_activity_at": now,
                                "created_at": now,
                            },
                        ]))
                        uow.connection.execute(insert(agent_runs).values([
                            {
                                "run_id": f"run-ar-3-old-{uuid4().hex[:6]}", "session_id": sid3_old,
                                "source_command_id": env3.command_id, "workflow_id": f"wf-3o-{uuid4().hex[:6]}",
                                "request_digest": _sha256_text("3o"),
                                "start_json": {"policy": {"role": "developer"}, "context": {"work_item_id": wi3}},
                                "state": "succeeded",
                                "result_json": {"turn": {"reason_code": "agent_waiting_input"}},
                                "created_at": now - timedelta(minutes=10),
                            },
                            {
                                "run_id": f"run-ar-3-new-{uuid4().hex[:6]}", "session_id": sid3_new,
                                "source_command_id": env3.command_id, "workflow_id": f"wf-3n-{uuid4().hex[:6]}",
                                "request_digest": _sha256_text("3n"),
                                "start_json": {"policy": {"role": "developer"}, "context": {"work_item_id": wi3}},
                                "state": "succeeded",
                                "result_json": {"turn": {"reason_code": "agent_continue_required"}},
                                "created_at": now,
                            },
                        ]))

                    # 核对三个任务的单查、批查和收件箱一致性
                    _assert_views(api, project_id, t1, expected_stage="awaiting_reply", in_running_pipelines=False)
                    passed.append("db_primary_waiting_input_consistent_and_excluded_from_inbox")

                    _assert_views(api, project_id, t2, expected_stage="developing", in_running_pipelines=True)
                    passed.append("db_subagent_waiting_input_stays_developing")

                    _assert_views(api, project_id, t3, expected_stage="developing", in_running_pipelines=True)
                    passed.append("db_newer_primary_session_wins_over_older_waiting_input")

                    # 模拟任务 1 经过暂停再恢复，autopilot_jobs 落库 waiting_user + agent_waiting_input
                    with UnitOfWork(hub.api.normal) as uow:
                        t1_row = read_task(uow.connection, t1)
                        wf_resume = f"wf-resume-ar-{uuid4().hex[:8]}"
                        uow.connection.execute(insert(autopilot_jobs).values(
                            workflow_id=wf_resume,
                            dedupe_key=f"dedupe-{wf_resume}",
                            action="task.resume_progress",
                            subject_kind="task",
                            subject_id=t1,
                            project_id=project_id,
                            source_command_id=env1.command_id,
                            expected_permission_revision=1,
                            expected_control_revision=int(t1_row["control_revision"]),
                            expected_input_validity_revision=int(t1_row["input_validity_revision"]),
                            request_digest=_sha256_text(wf_resume),
                            state="waiting_user",
                            reason_code="agent_waiting_input",
                            attempts=1,
                            created_at=now + timedelta(seconds=10),
                            finished_at=now + timedelta(seconds=11),
                        ))
                    _assert_views(api, project_id, t1, expected_stage="awaiting_reply", in_running_pipelines=False)
                    passed.append("db_resume_waiting_user_agent_waiting_input_stays_awaiting_reply")

                    # 重新启动任务 1 的主会话 Run -> 单查、批查和收件箱立即恢复 developing
                    with UnitOfWork(hub.api.normal) as uow:
                        rid2 = f"run-ar-1-next-{uuid4().hex[:8]}"
                        uow.connection.execute(
                            update(agent_sessions)
                            .where(agent_sessions.c.session_id == sid1)
                            .values(state="running", last_activity_at=now + timedelta(seconds=20))
                        )
                        uow.connection.execute(insert(agent_runs).values(
                            run_id=rid2, session_id=sid1, source_command_id=env1.command_id,
                            workflow_id=f"wf-{rid2}", request_digest=_sha256_text(rid2),
                            start_json={"policy": {"role": "developer"}, "context": {"work_item_id": wi1}},
                            state="running", result_json=None,
                            created_at=now + timedelta(seconds=20),
                        ))
                    _assert_views(api, project_id, t1, expected_stage="developing", in_running_pipelines=True)
                    passed.append("db_restarted_run_immediately_restores_developing")

    return passed


def main() -> int:
    unit_passed = run_unit_checks()
    db_passed = run_db_consistency_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": unit_passed,
        "db_consistency_checks": db_passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
