"""验证任务流程裁剪：code_only 跳过构建合入、keep_candidate 仅保留候选、单任务覆写交付终点与查询投影。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select, update

from database.uow import UnitOfWork
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.agent_runtime.registration import read_agent_workspace
from modules.bootstrap_hooks import register_all_hooks
from modules.collaboration.application import TaskApplication
from modules.common.errors import TaskBoundaryError
from modules.execution import engineering_registry as registry
from modules.integration import check_execution
from modules.integration.merge_records import read_entry
from modules.integration.merge_tables import merge_queue
from modules.integration.product_checks import last_check
from modules.orchestration.deployment_adoption import create_project_task
from modules.orchestration.development_workflow import register_development_autopilot_handlers
from modules.orchestration.integration_handlers import register_integration_autopilot_handlers
from modules.projects.deliveries import record_delivery
from modules.projects.queries import get_project
from modules.projects.tables import project_deliveries, projects
from modules.queries.deliveries import list_deliveries
from modules.queries.delivery_progress import delivery_progress_in_uow
from modules.queries.inbox import build_project_inbox
from modules.queries.task_progress_eval import TaskStageInputs, evaluate_task_progress
from modules.queries.tasks import list_tasks
from modules.sync.tables import event_log
from modules.tasks.guards import read_declaration
from modules.tasks.records import read_registered_reference
from modules.workflow.autopilot import run_autopilot_job
from modules.workflow.tables import autopilot_jobs
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.agent.sessions import CancelAgentRunRequest, StartTaskAgentRequest
from packages.contracts.integration.merge_queue import AdvanceMergeRequest, EnqueueMergeRequest
from packages.contracts.integration.product_checks import FinalCheckRequest, ProductCheck
from packages.contracts.projects.settings import DeliveryPolicy
from packages.contracts.tasks.facts import CANDIDATE_FROZEN_CHECK_ID, CODE_MERGED_CHECK_ID
from packages.contracts.tasks.requests import (
    AcceptWorkItemResultRequest,
    CompleteTaskRequest,
    CreateProjectTask,
    TaskWorkflowPolicy,
    resolve_workflow_stages,
)
from packages.contracts.workspaces.requests import MaterializeWorkspaceRequest, SubmitWorkspaceCandidateRequest
from tests.fixtures.hub import _save_seed_command, guard, isolated_hub, services
from tests.fixtures.merge_queue import queue_for
from tests.fixtures.samples.__main__ import git, start
from tests.fixtures.workspace import edit, engineering, execute, status, workspace_guard
from tests.integration.delivery.deployment_requirements import _import

register_all_hooks()
register_development_autopilot_handlers()
register_integration_autopilot_handlers()

PROJECT = "handbook"


def run_unit_checks() -> list[str]:
    """纯内存测试：契约校验、阶段列表推导与进度评估。"""
    passed: list[str] = []

    # 1. TaskWorkflowPolicy 默认与规范化
    full_wf = TaskWorkflowPolicy()
    assert full_wf.model_dump(mode="json") == {
        "mode": "full",
        "after_code": "merge",
        "run_build": True,
        "run_acceptance": True,
        "release_mode": "inherit",
        "deployment_binding_ids": None,
    }
    code_merge = TaskWorkflowPolicy(mode="code_only")
    assert code_merge.after_code == "merge"
    assert code_merge.run_build is False
    assert code_merge.run_acceptance is False
    assert code_merge.release_mode == "manual"
    assert code_merge.skips_build is True
    assert code_merge.keeps_candidate is False

    code_build = TaskWorkflowPolicy(mode="code_only", run_build=True)
    assert code_build.run_build is True and code_build.run_acceptance is False and code_build.release_mode == "manual"
    assert code_build.skips_build is False

    code_acc = TaskWorkflowPolicy(mode="code_only", run_acceptance=True)
    assert code_acc.run_build is True and code_acc.run_acceptance is True and code_acc.release_mode == "manual"

    keep_cand = TaskWorkflowPolicy(mode="code_only", after_code="keep_candidate")
    assert keep_cand.keeps_candidate is True and keep_cand.skips_build is True and keep_cand.release_mode == "manual"

    skip_build_full = TaskWorkflowPolicy(mode="full", run_build=False)
    assert skip_build_full.run_build is False and skip_build_full.run_acceptance is False
    assert skip_build_full.release_mode == "manual" and skip_build_full.skips_build is True

    pack_only = TaskWorkflowPolicy(mode="full", release_mode="pack_only")
    deploy_override = TaskWorkflowPolicy(mode="full", release_mode="deploy", deployment_binding_ids=("env-a", "env-b"))
    assert deploy_override.deployment_binding_ids == ("env-a", "env-b")
    passed.append("workflow_policy_normalization")

    # 2. 阶段列表推导
    assert resolve_workflow_stages(full_wf, policy_release="after_acceptance", include_deploy=False) == (
        "start", "develop", "verify", "merge", "release",
    )
    assert resolve_workflow_stages(
        full_wf, policy_release="after_acceptance", include_deploy=True, has_deploy_targets=True,
    ) == ("start", "develop", "verify", "merge", "release", "deploy")
    assert resolve_workflow_stages(
        pack_only, policy_release="after_acceptance", include_deploy=True, has_deploy_targets=True,
    ) == ("start", "develop", "verify", "merge", "release")
    assert resolve_workflow_stages(
        TaskWorkflowPolicy(release_mode="manual"), policy_release="manual", include_deploy=True, has_deploy_targets=True,
    ) == ("start", "develop", "verify", "merge")
    assert resolve_workflow_stages(code_merge, policy_release="manual", include_deploy=True, has_deploy_targets=True) == (
        "start", "develop", "merge",
    )
    assert resolve_workflow_stages(keep_cand, policy_release="manual", include_deploy=True, has_deploy_targets=True) == (
        "start", "develop",
    )
    passed.append("workflow_stages_resolution")

    # 3. 进度评估对 candidate_kept_for_review 与跳过构建检查的支持
    now = datetime.now(UTC)
    active_task = {
        "task_id": "t-keep", "project_id": PROJECT, "state": "active",
        "version": 3, "control_revision": 0, "input_validity_revision": 1,
        "input_status": "valid", "cancel_requested_at": None, "ordinary_progress_closed": False,
    }
    wi = SimpleNamespace(work_item_id="wi-1", state="submitted", required=True, blocked_reason=None)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=active_task,
        work_items=(wi,),
        latest_finished_job={
            "state": "waiting_user",
            "reason_code": "candidate_kept_for_review",
            "finished_at": now + timedelta(seconds=1),
        },
    ))
    assert stage == "needs_attention" and att is not None and att.kind == "human_decision"
    assert att.code == "candidate_kept_for_review"

    skip_check = ProductCheck(
        command_id="cmd-1", operation_id="code-merge-check-att-1", project_id=PROJECT,
        task_id="t-keep", subject_id="att-1",
        request=FinalCheckRequest(expected_version=3, entry_id="entry-1", attempt_id="att-1"),
        state="succeeded", stage="code_merge_check", reason_code="code_only_build_skipped",
        passed_count=1, failed_count=0,
    )
    fake_entry = SimpleNamespace(state="awaiting_evidence", attempt_id="att-1")
    stage_merge, att_merge = evaluate_task_progress(TaskStageInputs(
        task=active_task,
        work_items=(wi,),
        latest_merge_entry=fake_entry,
        latest_final_check=skip_check,
    ))
    assert stage_merge == "merging" and att_merge is None
    passed.append("progress_eval_code_only_states")

    return passed


def _setup_pure_code_repo(hub):
    """创建不含 cloudhelm.project.json / compose.yaml / Dockerfile 的纯代码 Git 仓库并导入。"""
    repo = hub.directory / "pure-code-repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Pure Code Repo\n", encoding="utf-8")
    (repo / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    start(repo)
    git(repo, "branch", "dev", "main")
    source = _import(hub, repo)
    assert source.source_ref.revision == git(repo, "rev-parse", "main")
    config = UpsertModelConfigRequest(
        config_id="offline-check", display_name="离线模型", auth_mode="none",
        base_url="https://offline.invalid/v1", default_model_name="offline", set_as_default=True,
        models=({"model_id": "offline", "pricing": {"basis": "free"}},),
    )
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor, config, project_id=PROJECT, idempotency_key="model-cfg",
    )
    assert code == 201, saved.code
    return repo, source


def _make_code_change_and_freeze(hub, worker, created, content: bytes, tag: str):
    """初始化任务工作区、写入新代码并冻结候选提交工作项。"""
    actor = hub.actor
    tasks_worker = TaskApplication(hub.worker.normal, hub.worker.control, hub.client)
    assert tasks_worker.run_initial(created.task.command_id).outcome == "ready"
    task_id, inputs = created.task.task_id, created.input_set_ref
    task = hub.tasks.query(actor, task_id)
    (item,) = task.work_items
    code, run = hub.agents.start(
        actor, task_id, StartTaskAgentRequest(**guard(task), work_item_id=item.work_item_id),
        idempotency_key=f"start-{tag}",
    )
    assert code == 202, run.code
    code, stopped = hub.agents.cancel_run(
        actor, task_id, run.run_id,
        CancelAgentRunRequest(**guard(hub.tasks.query(actor, task_id)), reason="本地测试修改"),
        idempotency_key=f"stop-{tag}",
    )
    assert code == 200, stopped.code
    with hub.api.normal.connect() as db:
        binding = read_agent_workspace(db, task_id, item.work_item_id)
    workspace = binding.workspace_id
    execute(
        hub, worker,
        hub.spaces.materialize(
            actor, workspace, MaterializeWorkspaceRequest(**workspace_guard(hub, binding, inputs)),
            idempotency_key=f"mat-{tag}",
        ),
    )
    edit(hub, worker, workspace, inputs, "app.py", content)
    current = status(hub, workspace)
    saved = execute(
        hub, worker,
        hub.spaces.submit_candidate(
            actor, workspace,
            SubmitWorkspaceCandidateRequest(
                **workspace_guard(hub, current.binding, inputs),
                expected_manifest_digest=current.current_manifest_digest,
            ),
            idempotency_key=f"freeze-{tag}",
        ),
    )
    return task_id, item.work_item_id, inputs, saved.snapshot


def _run_autopilot_by_dedupe(hub, dedupe_key: str) -> dict:
    with hub.api.control.connect() as db:
        wf_id = db.scalars(select(autopilot_jobs.c.workflow_id).where(
            autopilot_jobs.c.dedupe_key == dedupe_key,
        )).one()
    return run_autopilot_job(hub.worker.normal, hub.worker.control, hub.client, wf_id)


def run_db_workflow_checks() -> list[str]:
    """真实隔离 PostgreSQL 与纯代码裸仓端到端验证。"""
    passed: list[str] = []
    with isolated_hub() as source_db, services(*source_db) as hub:
        _, source = _setup_pure_code_repo(hub)
        with (
            engineering(hub) as worker,
            patch.object(registry, "EngineeringRegistry", return_value=worker.registry),
        ):
            worker.registry.storage.observe = lambda: None
            actor = hub.actor

            # 把项目默认策略设置为强约束：acceptance=required、default_human_test=required、release=after_acceptance、默认双环境
            with UnitOfWork(hub.api.normal) as uow:
                uow.connection.execute(
                    update(projects).where(projects.c.project_id == PROJECT).values(
                        delivery_policy=DeliveryPolicy(
                            target_branch="main",
                            acceptance="required",
                            release="after_acceptance",
                            auto_deploy=True,
                            monitoring="disabled",
                        ).model_dump(mode="json"),
                        default_deployment_binding_ids=["bind-a", "bind-b"],
                        default_human_test="required",
                        default_human_test_skip_allowed=False,
                    )
                )
                project_rev = int(uow.connection.scalar(select(projects.c.revision).where(
                    projects.c.project_id == PROJECT,
                )))

            # 1. 默认 full 模式在无验收配置且 human_test=disabled 时仍被 422 严格拦截
            full_req_bad = CreateProjectTask(
                title="默认完整任务被拦截",
                goal="验证 full 模式依然受项目验收与人测策略约束",
                budget={"amount": "1", "currency": "USD"},
                expected_project_revision=project_rev,
                source_ref=source.source_ref,
                resource_policy="project-development",
                human_test="disabled",
            )
            try:
                create_project_task(hub.agents, actor, PROJECT, full_req_bad, "full-blocked")
            except TaskBoundaryError as err:
                assert err.status_code == 422 and err.code == "project_acceptance_required", err.code
            else:
                raise AssertionError("full 模式应被 project_acceptance_required 422 拦截")
            passed.append("full_mode_preserves_project_gates")

            # 2. 单任务覆写交付终点（record_delivery 覆盖规则）
            with UnitOfWork(hub.api.normal) as uow:
                def _fake_check_bindings(_conn, pid, bids):
                    return pid == PROJECT and set(bids) <= {"bind-a", "bind-b"}

                def _seed_cmd(tag: str) -> str:
                    return _save_seed_command(uow, actor, PROJECT, f"seed-del-{tag}", tag)[0].command_id

                with patch("modules.projects.deliveries.require_hook", return_value=_fake_check_bindings):
                    d_code_only = record_delivery(
                        uow.connection, PROJECT, _seed_cmd("code-only"), None, "requirement",
                        source.source_ref, "refs/heads/main",
                        workflow=TaskWorkflowPolicy(mode="code_only"),
                    )
                    d_manual = record_delivery(
                        uow.connection, PROJECT, _seed_cmd("manual"), None, "requirement",
                        source.source_ref, "refs/heads/main",
                        workflow=TaskWorkflowPolicy(mode="full", release_mode="manual"),
                    )
                    d_pack = record_delivery(
                        uow.connection, PROJECT, _seed_cmd("pack"), None, "requirement",
                        source.source_ref, "refs/heads/main",
                        workflow=TaskWorkflowPolicy(mode="full", release_mode="pack_only"),
                    )
                    d_deploy = record_delivery(
                        uow.connection, PROJECT, _seed_cmd("deploy"), None, "requirement",
                        source.source_ref, "refs/heads/main",
                        workflow=TaskWorkflowPolicy(
                            mode="full", release_mode="deploy", deployment_binding_ids=("bind-b",),
                        ),
                    )
                    rows_by_id = {
                        r["delivery_id"]: r
                        for r in uow.connection.execute(
                            select(project_deliveries).where(
                                project_deliveries.c.delivery_id.in_((d_code_only, d_manual, d_pack, d_deploy)),
                            )
                        ).mappings()
                    }
                    assert rows_by_id[d_code_only]["policy_json"]["release"] == "manual"
                    assert rows_by_id[d_code_only]["binding_ids"] == []
                    assert rows_by_id[d_manual]["policy_json"]["release"] == "manual"
                    assert rows_by_id[d_manual]["binding_ids"] == []
                    assert rows_by_id[d_pack]["policy_json"]["release"] == "after_acceptance"
                    assert rows_by_id[d_pack]["binding_ids"] == []
                    assert rows_by_id[d_deploy]["policy_json"]["release"] == "after_acceptance"
                    assert rows_by_id[d_deploy]["binding_ids"] == ["bind-b"]

                    try:
                        record_delivery(
                            uow.connection, PROJECT, _seed_cmd("bad-bind"), None, "requirement",
                            source.source_ref, "refs/heads/main",
                            workflow=TaskWorkflowPolicy(
                                mode="full", release_mode="deploy", deployment_binding_ids=("bind-missing",),
                            ),
                        )
                    except TaskBoundaryError as err:
                        assert err.status_code == 404 and err.code == "environment_binding_not_found", err.code
                    else:
                        raise AssertionError("不存在的 deployment_binding_ids 应抛出 404")
            passed.append("record_delivery_single_task_overrides")

            # 3. 场景 A：code_only + merge（纯代码仓，跳过构建直接合入并自动结单）
            code_merge_req = CreateProjectTask(
                title="只改代码并跳过构建直接合入",
                goal="修改 app.py 问候语并直接合入 main",
                budget={"amount": "1", "currency": "USD"},
                expected_project_revision=project_rev,
                source_ref=source.source_ref,
                resource_policy="project-development",
                human_test="disabled",
                target_branch="main",
                workflow=TaskWorkflowPolicy(mode="code_only", after_code="merge"),
            )
            created_merge = create_project_task(hub.agents, actor, PROJECT, code_merge_req, "create-code-merge")
            with UnitOfWork(hub.api.control) as uow:
                task_view_merge = hub.tasks.query(actor, created_merge.task.task_id)
                assert task_view_merge.declaration.workflow.mode == "code_only"
                assert task_view_merge.declaration.workflow.skips_build is True
                assets_merge = read_registered_reference(
                    uow.connection, PROJECT, task_view_merge.declaration.acceptance_assets_ref,
                )
                assert assets_merge.metadata.required_check_ids == (CODE_MERGED_CHECK_ID,)
                assert assets_merge.metadata.acceptance_mode == "none"

            t_merge_id, _, _, snap_merge = _make_code_change_and_freeze(
                hub, worker, created_merge, b"def greet():\n    return 'hello code_only merge'\n", "merge",
            )
            # 冻结候选后，自动推进把候选加入合并队列
            cand_job = _run_autopilot_by_dedupe(hub, f"auto-after-candidate-{snap_merge.candidate_id}")
            assert cand_job["reason_code"] == "merge_enqueued", cand_job
            with UnitOfWork(hub.api.control) as uow:
                entry_id = uow.connection.scalar(
                    select(merge_queue.c.entry_id).where(merge_queue.c.task_id == t_merge_id)
                )
                entry_merge = read_entry(uow.connection, entry_id)

            # 合并准备
            prep = worker.merge_operation("merge-prepare-" + entry_merge.attempt_id)
            assert prep["state"] == "awaiting_evidence", prep

            # 验证查询投影在合并进行中（尚未合入）返回 3 步流程且非硬编码 5 步
            with UnitOfWork(hub.api.control) as uow:
                page = list_tasks(uow, actor, PROJECT, limit=20)
                item_summary = next(item for item in page.items if item.task_id == t_merge_id)
                assert item_summary.workflow.mode == "code_only"
                assert item_summary.workflow_stages == ("start", "develop", "merge")
                inbox = build_project_inbox(uow, actor, get_project(uow, actor, PROJECT))
                pipe_item = next(p for p in inbox.running_pipelines if p.task_id == t_merge_id)
                assert pipe_item.workflow.mode == "code_only"
                assert pipe_item.workflow_stages == ("start", "develop", "merge")
                assert pipe_item.step_total == 3
                dp = delivery_progress_in_uow(uow, actor, PROJECT, created_merge.delivery_id)
                assert dp.workflow is not None and dp.workflow.mode == "code_only"
                assert dp.workflow_stages == ("start", "develop", "merge")

            # 触发 merge_prepared 回调：严禁调用 _submit_build，直接记录轻量检查并放行合入！
            with patch.object(check_execution, "_submit_build", side_effect=AssertionError("禁止调用镜像构建")):
                after_prep = _run_autopilot_by_dedupe(hub, f"auto-merge-prepared-{entry_merge.attempt_id}")
                assert after_prep["reason_code"] == "merge_apply_queued", after_prep

            with UnitOfWork(hub.api.control) as uow:
                code_check = last_check(uow.connection, event_log.c.payload["subject_id"].astext == entry_merge.attempt_id)
                assert code_check is not None
                assert code_check.state == "succeeded"
                assert code_check.reason_code == "code_only_build_skipped"
                assert code_check.build_operation_id is None
                applying_entry = read_entry(uow.connection, entry_merge.entry_id)
                assert applying_entry.state == "applying"
                assert applying_entry.build_operation_id is None and applying_entry.verification_report_id is None

            # 执行实际 Git 合入
            applied = worker.merge_operation("merge-apply-" + entry_merge.attempt_id)
            assert applied["state"] == "merged", applied

            # 合入后自动接受工作项并结单
            after_apply = _run_autopilot_by_dedupe(hub, f"auto-after-merge-{entry_merge.attempt_id}")
            assert after_apply["state"] == "completed" and after_apply["reason_code"] == "task_completed", after_apply

            completed_merge_view = hub.tasks.query(actor, t_merge_id)
            assert completed_merge_view.state == "completed"
            merge_report = hub.tasks.report(actor, t_merge_id)
            assert merge_report.basis.workflow_mode == "code_only"
            assert merge_report.basis.completion_stage == "merged_code_only"
            assert merge_report.basis.required_check_ids == (CODE_MERGED_CHECK_ID,)
            assert len(merge_report.basis.integrated_source_ref.revision) == 40
            # 验证没有入队自动发布作业
            with UnitOfWork(hub.api.control) as uow:
                rel_jobs = uow.connection.scalars(select(autopilot_jobs.c.action).where(
                    autopilot_jobs.c.subject_id == t_merge_id,
                    autopilot_jobs.c.action == "task.after_completed",
                )).all()
                assert rel_jobs == [], rel_jobs
            passed.append("code_only_merge_skips_build_and_completes")

            # 4. 场景 B1：code_only + keep_candidate（不自动入合并队列，直接以冻结候选结单）
            keep_req = CreateProjectTask(
                title="仅保留候选不合入",
                goal="修改 app.py 仅冻结候选等待评审",
                budget={"amount": "1", "currency": "USD"},
                expected_project_revision=project_rev,
                source_ref=source.source_ref,
                resource_policy="project-development",
                human_test="disabled",
                target_branch="main",
                workflow=TaskWorkflowPolicy(mode="code_only", after_code="keep_candidate"),
            )
            created_keep = create_project_task(hub.agents, actor, PROJECT, keep_req, "create-keep-cand")
            keep_view0 = hub.tasks.query(actor, created_keep.task.task_id)
            assert keep_view0.declaration.workflow.keeps_candidate is True
            with UnitOfWork(hub.api.control) as uow:
                assets_keep = read_registered_reference(
                    uow.connection, PROJECT, keep_view0.declaration.acceptance_assets_ref,
                )
                assert assets_keep.metadata.required_check_ids == (CANDIDATE_FROZEN_CHECK_ID,)

            t_keep_id, wi_keep_id, keep_inputs, snap_keep = _make_code_change_and_freeze(
                hub, worker, created_keep, b"def greet():\n    return 'hello keep_candidate'\n", "keep",
            )
            # 冻结候选触发 autopilot：必须停在 candidate_kept_for_review，绝不加入合并队列！
            keep_job = _run_autopilot_by_dedupe(hub, f"auto-after-candidate-{snap_keep.candidate_id}")
            assert keep_job["state"] == "waiting_user" and keep_job["reason_code"] == "candidate_kept_for_review", keep_job
            with UnitOfWork(hub.api.control) as uow:
                queued_count = uow.connection.scalars(
                    select(merge_queue.c.entry_id).where(merge_queue.c.task_id == t_keep_id)
                ).all()
                assert queued_count == [], queued_count
                # 查询投影应暴露 2 步流程 ("start", "develop")
                del_page = list_deliveries(uow, actor, PROJECT, task_id=t_keep_id)
                assert len(del_page.items) == 1
                assert del_page.items[0].workflow is not None
                assert del_page.items[0].workflow.after_code == "keep_candidate"
                assert del_page.items[0].workflow_stages == ("start", "develop")

            # 用户直接接受工作项（candidate_only=True）并完成任务
            keep_view1 = hub.tasks.query(actor, t_keep_id)
            (wi_keep_view,) = keep_view1.work_items
            acc_res = hub.tasks.accept_work_item(
                actor, t_keep_id,
                AcceptWorkItemResultRequest(
                    **guard(keep_view1),
                    work_item_id=wi_keep_id,
                    expected_work_item_revision=wi_keep_view.revision,
                    expected_candidate_id=snap_keep.candidate_id,
                    candidate_only=True,
                    input_set_ref=keep_inputs,
                ),
                idempotency_key="accept-keep-cand",
            )
            assert acc_res.status_code == 200 and acc_res.body.outcome == "work_item_accepted", acc_res.body
            keep_view2 = hub.tasks.query(actor, t_keep_id)
            comp_res = hub.tasks.complete(
                actor, t_keep_id, CompleteTaskRequest(**guard(keep_view2)), idempotency_key="complete-keep-cand",
            )
            assert comp_res.status_code == 200 and comp_res.body.outcome == "completed", comp_res.body
            keep_report = hub.tasks.report(actor, t_keep_id)
            assert keep_report.basis.workflow_mode == "code_only"
            assert keep_report.basis.completion_stage == "candidate_only"
            assert keep_report.basis.required_check_ids == (CANDIDATE_FROZEN_CHECK_ID,)
            assert keep_report.basis.integrated_source_ref.revision == snap_keep.candidate_commit
            passed.append("code_only_keep_candidate_completes_without_merge")

            # 5. 场景 B2：keep_candidate 任务用户临时手动加入合并队列并合入结单
            created_manual_merge = create_project_task(
                hub.agents, actor, PROJECT,
                keep_req.model_copy(update={"title": "保留候选后手动入队", "follow_latest": True}),
                "create-keep-manual-merge",
            )
            t_mm_id, _, _, snap_mm = _make_code_change_and_freeze(
                hub, worker, created_manual_merge, b"def greet():\n    return 'manual merge from keep'\n", "keep-mm",
            )
            mm_job = _run_autopilot_by_dedupe(hub, f"auto-after-candidate-{snap_mm.candidate_id}")
            assert mm_job["reason_code"] == "candidate_kept_for_review", mm_job
            # 手动入合并队列
            mm_entry = queue_for(hub).enqueue(
                actor, t_mm_id,
                EnqueueMergeRequest(**guard(hub.tasks.query(actor, t_mm_id)), candidate_id=snap_mm.candidate_id),
                idempotency_key="manual-enqueue-keep",
            )
            assert worker.merge_operation("merge-prepare-" + mm_entry.attempt_id)["state"] == "awaiting_evidence"
            with patch.object(check_execution, "_submit_build", side_effect=AssertionError("禁止调用镜像构建")):
                assert _run_autopilot_by_dedupe(hub, f"auto-merge-prepared-{mm_entry.attempt_id}")["reason_code"] == "merge_apply_queued"
            assert worker.merge_operation("merge-apply-" + mm_entry.attempt_id)["state"] == "merged"
            mm_done = _run_autopilot_by_dedupe(hub, f"auto-after-merge-{mm_entry.attempt_id}")
            assert mm_done["state"] == "completed" and mm_done["reason_code"] == "task_completed", mm_done
            mm_report = hub.tasks.report(actor, t_mm_id)
            assert mm_report.basis.completion_stage == "merged_code_only"
            passed.append("keep_candidate_manual_enqueue_and_merge")

            # 6. 场景 C：严格守住 full 模式边界（禁止绕过构建直接合入或 candidate_only 结单）
            with UnitOfWork(hub.api.normal) as uow:
                uow.connection.execute(
                    update(projects).where(projects.c.project_id == PROJECT).values(
                        delivery_policy=DeliveryPolicy(
                            target_branch="main",
                            acceptance="project",
                            release="after_acceptance",
                            auto_deploy=False,
                            monitoring="disabled",
                        ).model_dump(mode="json"),
                        default_human_test="disabled",
                    )
                )
            full_req = CreateProjectTask(
                title="完整流程守卫测试",
                goal="验证 full 模式禁止跳过构建直接合入或 candidate_only 结单",
                budget={"amount": "1", "currency": "USD"},
                expected_project_revision=project_rev,
                source_ref=source.source_ref,
                follow_latest=True,
                resource_policy="project-development",
                human_test="disabled",
                target_branch="main",
            )
            created_full = create_project_task(hub.agents, actor, PROJECT, full_req, "create-full-guard")
            t_full_id, wi_full_id, full_inputs, snap_full = _make_code_change_and_freeze(
                hub, worker, created_full, b"def greet():\n    return 'full guard'\n", "full-guard",
            )
            full_view = hub.tasks.query(actor, t_full_id)
            (wi_full_view,) = full_view.work_items
            # full 模式尝试 candidate_only 接受工作项 -> 必须被拒绝！
            bad_accept = hub.tasks.accept_work_item(
                actor, t_full_id,
                AcceptWorkItemResultRequest(
                    **guard(full_view),
                    work_item_id=wi_full_id,
                    expected_work_item_revision=wi_full_view.revision,
                    expected_candidate_id=snap_full.candidate_id,
                    candidate_only=True,
                    input_set_ref=full_inputs,
                ),
                idempotency_key="full-bad-cand-accept",
            )
            assert bad_accept.status_code == 409 and bad_accept.body.code == "work_item_acceptance_report_not_selected", bad_accept.body

            # full 模式入队 prepare 后，尝试不带构建/报告直接 advance(merge) -> 必须拒绝！
            full_entry = queue_for(hub).enqueue(
                actor, t_full_id,
                EnqueueMergeRequest(**guard(hub.tasks.query(actor, t_full_id)), candidate_id=snap_full.candidate_id),
                idempotency_key="full-enqueue",
            )
            assert worker.merge_operation("merge-prepare-" + full_entry.attempt_id)["state"] == "awaiting_evidence"
            try:
                queue_for(hub).advance(
                    actor, full_entry.entry_id,
                    AdvanceMergeRequest(
                        **guard(hub.tasks.query(actor, t_full_id)),
                        attempt_id=full_entry.attempt_id,
                        action="merge",
                    ),
                    idempotency_key="full-bypass-merge",
                )
            except TaskBoundaryError as err:
                assert err.code == "integration_final_evidence_required", err.code
            else:
                raise AssertionError("full 模式绝不允许无构建/验收证据直接合入")
            passed.append("full_mode_forbids_bypass_merge_and_candidate_only")

    return passed


def main() -> int:
    unit_passed = run_unit_checks()
    db_passed = run_db_workflow_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": unit_passed,
        "db_workflow_checks": db_passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
