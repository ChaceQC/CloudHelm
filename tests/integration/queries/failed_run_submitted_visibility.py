"""已提交工作项对应最新开发 Run 失败时任务进度可见性判定单测。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from types import SimpleNamespace
from typing import Any

from modules.queries.task_progress_eval import (
    TaskStageInputs,
    _attention_from_run,
    evaluate_task_progress,
)
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.tasks.results import TaskAttention
from packages.contracts.workspaces.git import CandidateSnapshot, RegisteredGitSource, WorkspaceBinding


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


def _wi(work_item_id: str = "wi-1", state: str = "submitted", *, required: bool = True):
    return SimpleNamespace(
        work_item_id=work_item_id,
        state=state,
        required=required,
        blocked_reason=None,
    )


def _run(
    run_id: str,
    *,
    session_id: str = "sess-1",
    work_item_id: str = "wi-1",
    role: str = "developer",
    state: str = "failed",
    reason_code: str | None = "agent_turn_failed",
    summary: str | None = None,
    next_action: str | None = None,
    created_at: datetime | None = None,
) -> dict[str, Any]:
    result_json: dict[str, Any] = {}
    if reason_code is not None:
        result_json["turn"] = {"reason_code": reason_code}
    handoff: dict[str, str] = {}
    if summary is not None:
        handoff["summary"] = summary
    if next_action is not None:
        handoff["next_action"] = next_action
    if handoff:
        result_json["handoff"] = handoff
    return {
        "run_id": run_id,
        "session_id": session_id,
        "state": state,
        "created_at": created_at or datetime.now(UTC),
        "role": role,
        "work_item_id": work_item_id,
        "result_json": result_json,
    }


def _merge_entry_stub(state: str = "awaiting_evidence") -> MergeQueueEntry:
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
        state=state,
        attempt_id="attempt-1",
        acceptance_mode="none",
        created_at=now,
    )


def run_unit_checks() -> list[str]:
    """覆盖已提交/已接受工作项在有无合并队列及不同开发 Run 结果下的纯内存判定。"""
    passed: list[str] = []
    task = _active_task_mapping()
    now = datetime.now(UTC)

    # a) work_item.state == "submitted" + latest_merge_entry is None + 最新 developer Run failed -> needs_attention
    failed_run = _run(
        "r-failed",
        state="failed",
        reason_code="agent_turn_failed",
        summary="提交候选后收尾失败",
        next_action="查看开发会话日志后重试",
        created_at=now,
    )
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"),),
        latest_runs=(failed_run,),
        latest_merge_entry=None,
    ))
    assert stage == "needs_attention", (stage, att)
    assert isinstance(att, TaskAttention), att
    assert att.kind == "blocked" and att.code == "agent_turn_failed", att
    assert att.summary == "提交候选后收尾失败" and att.next_action == "查看开发会话日志后重试", att
    assert (stage, att) != ("developing", None)
    passed.append("submitted_without_merge_failed_run_shows_needs_attention")

    # a2) 同场景下 budget_exhausted / operation_unknown / manual_attention 均如实返回 TaskAttention
    extra_cases = (
        ("failed", "agent_budget_exceeded", "budget_exhausted", "agent_budget_exceeded"),
        ("succeeded", "agent_budget_exceeded", "budget_exhausted", "agent_budget_exceeded"),
        ("failed", "workspace_freeze_unknown", "operation_unknown", "workspace_freeze_unknown"),
        ("succeeded", "agent_no_progress", "blocked", "agent_no_progress"),
        ("interrupted", "agent_result_requires_review", "blocked", "agent_result_requires_review"),
    )
    for run_state, reason_code, expected_kind, expected_code in extra_cases:
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task,
            work_items=(_wi("wi-1", "submitted"),),
            latest_runs=(_run("r-extra", state=run_state, reason_code=reason_code, created_at=now),),
            latest_merge_entry=None,
        ))
        assert stage == "needs_attention" and att is not None, (run_state, reason_code, stage, att)
        assert att.kind == expected_kind and att.code == expected_code, (run_state, reason_code, att)
    passed.append("submitted_without_merge_blocking_categories_visible")

    # b) 同场景但 latest_merge_entry is not None（已进入合并队列）-> 跳过旧失败 Run，按合并队列评估
    for merge_state, expected_stage in (
        ("awaiting_evidence", "verifying"),
        ("preparing", "merging"),
        ("applying", "merging"),
        ("merged", "completing"),
    ):
        stage, att = evaluate_task_progress(TaskStageInputs(
            task=task,
            work_items=(_wi("wi-1", "submitted"),),
            latest_runs=(failed_run,),
            latest_merge_entry=_merge_entry_stub(merge_state),
        ))
        assert (stage, att) == (expected_stage, None), (merge_state, stage, att)
    assert _attention_from_run((failed_run,), (_wi("wi-1", "submitted"),), has_merge_entry=False) is not None
    assert _attention_from_run((failed_run,), (_wi("wi-1", "submitted"),), has_merge_entry=True) is None
    passed.append("submitted_with_merge_entry_skips_failed_run")

    # c) work_item.state == "submitted" + latest_merge_entry is None + succeeded(agent_candidate_ready) -> 保持正常
    ready_run = _run("r-ready", state="succeeded", reason_code="agent_candidate_ready", created_at=now)
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"),),
        latest_runs=(ready_run,),
        latest_merge_entry=None,
    ))
    assert (stage, att) == ("developing", None), (stage, att)

    # c2) keep_candidate 模式：succeeded(agent_candidate_ready) + waiting_user(candidate_kept_for_review) 不被误报
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"),),
        latest_runs=(ready_run,),
        latest_finished_job={
            "state": "waiting_user",
            "reason_code": "candidate_kept_for_review",
            "finished_at": now + timedelta(seconds=1),
        },
        latest_merge_entry=None,
    ))
    assert stage == "needs_attention" and att is not None, (stage, att)
    assert att.kind == "human_decision" and att.code == "candidate_kept_for_review", att
    passed.append("submitted_succeeded_and_keep_candidate_not_misreported")

    # d) work_item.state == "accepted" -> 跳过历史失败 Run
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "accepted"),),
        latest_runs=(failed_run,),
        latest_merge_entry=None,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    assert _attention_from_run((failed_run,), (_wi("wi-1", "accepted"),), has_merge_entry=False) is None
    passed.append("accepted_work_item_skips_historical_failed_run")

    # e) 多工作项与新会话遮蔽历史失败：
    #    - 多工作项一个已提交成功、一个仍在推进 -> developing
    #    - 多工作项其中一个已提交但最新开发 Run 失败且未入合并队列 -> needs_attention
    #    - 同工作项新会话成功提交候选后，遮蔽旧会话的历史失败 Run
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"), _wi("wi-2", "running")),
        latest_runs=(
            _run("r-2", session_id="s-2", work_item_id="wi-2", state="succeeded", reason_code="agent_continue_required", created_at=now),
            _run("r-1", session_id="s-1", work_item_id="wi-1", state="succeeded", reason_code="agent_candidate_ready", created_at=now - timedelta(seconds=5)),
        ),
        latest_merge_entry=None,
    ))
    assert (stage, att) == ("developing", None), (stage, att)

    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"), _wi("wi-2", "submitted")),
        latest_runs=(
            _run("r-2", session_id="s-2", work_item_id="wi-2", state="succeeded", reason_code="agent_candidate_ready", created_at=now),
            _run("r-1", session_id="s-1", work_item_id="wi-1", state="failed", reason_code="agent_turn_failed", created_at=now - timedelta(seconds=5)),
        ),
        latest_merge_entry=None,
    ))
    assert stage == "needs_attention" and att is not None and att.code == "agent_turn_failed", (stage, att)

    stage, att = evaluate_task_progress(TaskStageInputs(
        task=task,
        work_items=(_wi("wi-1", "submitted"),),
        latest_runs=(
            _run("r-new", session_id="s-new", work_item_id="wi-1", state="succeeded", reason_code="agent_candidate_ready", created_at=now),
            _run("r-old", session_id="s-old", work_item_id="wi-1", state="failed", reason_code="agent_turn_failed", created_at=now - timedelta(minutes=5)),
        ),
        latest_merge_entry=None,
    ))
    assert (stage, att) == ("developing", None), (stage, att)
    passed.append("multi_work_item_and_newer_session_shadowing")

    return passed


def main() -> int:
    passed = run_unit_checks()
    print(json.dumps({
        "status": "passed",
        "unit_checks": passed,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
