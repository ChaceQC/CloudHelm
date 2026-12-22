"""Structured auto-rework budgeting, merge withdrawal, target resolution, and developer wakeups."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from typing import Any

from sqlalchemy import func, select

from database.uow import UnitOfWork
from modules.agent_runtime.autopilot_handlers import (
    _STOP_PROPAGATION_CODES, _agent_starter, _has_active_handoff, _has_open_wait,
    _start_work_item_run, _task_is_current,
)
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_sessions
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks, work_items
from modules.integration.composition import latest_composition
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_records import read_entry
from modules.projects.tables import projects
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from packages.contracts.p2.composition import CompositionSource, CompositionView
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, IntegrationAttempt, MergeQueueEntry
from packages.contracts.p2.product_checks import ProductCheck
from packages.contracts.p2.verification import VerificationReport

AUTO_REWORK_QUEUED_CODE = "auto_rework_queued"
_BACKEND_HINTS = ("backend", "api", "http", "db", "migration", "orm", "notes_search_http", "reference_http")
_FRONTEND_HINTS = ("frontend", "page", "edge", "ui", "notes_search_edge", "notes_copy_edge")


def short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def merge_app(ctx: AutopilotContext) -> MergeQueueApplication:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    if runtime.engineering is not None and getattr(runtime.engineering, "merges", None) is not None:
        return runtime.engineering.merges
    return MergeQueueApplication(
        runtime.engine,
        runtime.control_engine,
        enqueue_operation=engineering_enqueuer(runtime.client, "integration"),
        client=runtime.client,
    )


def auto_rework_attempts_used(connection, task: Mapping[str, Any]) -> int:
    count = connection.scalar(select(func.count()).select_from(autopilot_jobs).where(
        autopilot_jobs.c.subject_kind == "task",
        autopilot_jobs.c.subject_id == task["task_id"],
        autopilot_jobs.c.expected_control_revision == task["control_revision"],
        autopilot_jobs.c.expected_input_validity_revision == task["input_validity_revision"],
        autopilot_jobs.c.state == "succeeded",
        autopilot_jobs.c.reason_code == AUTO_REWORK_QUEUED_CODE,
    ))
    return int(count or 0)


def project_rework_limit(connection, project_id: str) -> int:
    limit = connection.scalar(select(projects.c.max_auto_rework_attempts).where(
        projects.c.project_id == project_id,
    ))
    return int(limit) if limit is not None else 0


def _path_matches_writable(path: str, writable_paths: Sequence[str]) -> bool:
    normalized = path.lstrip("./")
    for pattern in writable_paths:
        target = pattern.lstrip("./").rstrip("/")
        if target in {"", "."} or normalized == target or normalized.startswith(target + "/"):
            return True
    return False


def composition_conflict_targets(composition: CompositionView) -> tuple[str, ...]:
    by_key = {src.key: src for src in composition.sources}
    owners = [by_key[key] for key in composition.conflict_owners if key in by_key]
    if not owners:
        owners = list(composition.sources)
    if composition.conflict_path:
        out_of_bounds = [
            src for src in owners
            if not _path_matches_writable(composition.conflict_path, src.writable_paths)
        ]
        if out_of_bounds:
            owners = out_of_bounds
    return tuple(dict.fromkeys(src.work_item_id for src in owners))


def merge_conflict_targets(
    connection, task: Mapping[str, Any], entry: MergeQueueEntry, attempt: IntegrationAttempt | None,
) -> tuple[str, ...]:
    composition = latest_composition(connection, task, candidate_id=entry.candidate.candidate_id)
    if composition is None:
        return (entry.candidate.binding.work_item_id,)
    conflict_paths = attempt.conflict_paths if attempt is not None else ()
    if conflict_paths:
        matched = [
            src.work_item_id for src in composition.sources
            if any(_path_matches_writable(path, src.writable_paths) for path in conflict_paths)
        ]
        if matched:
            return tuple(dict.fromkeys(matched))
    return tuple(dict.fromkeys(src.work_item_id for src in composition.sources))


def _owner_for_path(sources: Sequence[CompositionSource], path: str) -> tuple[str, ...]:
    owners = [src.work_item_id for src in sources if _path_matches_writable(path, src.writable_paths)]
    return tuple(owners) if len(owners) == 1 else ()


def _heuristic_targets_for_checks(
    sources: Sequence[CompositionSource], failed_ids: Sequence[str], passed_ids: Sequence[str],
) -> tuple[str, ...]:
    failed_set = set(failed_ids)
    if any(cid.startswith("P3-search.") for cid in failed_set):
        http_failed = any(cid.endswith("-http") or ".http" in cid or "api" in cid.lower() for cid in failed_set)
        if http_failed:
            exact = _owner_for_path(sources, "backend/app/routes.py")
            if exact:
                return exact
        elif any(cid.startswith("P3-search.") for cid in passed_ids):
            exact = _owner_for_path(sources, "frontend/src/App.tsx")
            if exact:
                return exact

    lowered = [cid.lower() for cid in failed_set]
    has_fe = any(any(hint in cid for hint in _FRONTEND_HINTS) for cid in lowered)
    has_be = any(any(hint in cid for hint in _BACKEND_HINTS) for cid in lowered)
    if has_fe and not has_be:
        fe_sources = [
            src.work_item_id for src in sources
            if any(p.startswith("frontend/") for p in src.writable_paths)
        ]
        if fe_sources:
            return tuple(dict.fromkeys(fe_sources))
    if has_be and not has_fe:
        be_sources = [
            src.work_item_id for src in sources
            if any(p.startswith("backend/") for p in src.writable_paths)
        ]
        if be_sources:
            return tuple(dict.fromkeys(be_sources))
    return ()


def final_check_failure_targets(
    connection,
    task: Mapping[str, Any],
    entry: MergeQueueEntry,
    report: VerificationReport | None,
    check: ProductCheck,
) -> tuple[str, ...]:
    _ = check
    composition = latest_composition(connection, task, candidate_id=entry.candidate.candidate_id)
    if composition is None:
        return (entry.candidate.binding.work_item_id,)
    if report is not None and report.failed_check_ids:
        matched = _heuristic_targets_for_checks(
            composition.sources, report.failed_check_ids, report.passed_check_ids,
        )
        if matched:
            return matched
    return tuple(dict.fromkeys(src.work_item_id for src in composition.sources))


def withdraw_merge_entry(ctx: AutopilotContext, entry: MergeQueueEntry, *, key_suffix: str) -> bool:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        current = read_entry(uow.connection, entry.entry_id)
        if current.state == "withdrawn":
            return True
        if current.state in {"merged", "applying"} or current.attempt_id != entry.attempt_id:
            return False
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if task is None or task["deleted_at"] is not None:
            return False
        request = AdvanceMergeRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            attempt_id=current.attempt_id,
            action="withdraw",
        )
    try:
        updated = merge_app(ctx).advance(
            ctx.actor, entry.entry_id, request,
            idempotency_key=f"auto-withdraw-{short_hash(key_suffix)}",
        )
    except TaskBoundaryError:
        return False
    return updated.state == "withdrawn"


def _resolvable_dev_targets(
    connection, task_id: str, work_item_ids: Sequence[str],
) -> list[tuple[str, str, int]]:
    targets: list[tuple[str, str, int]] = []
    for item_id in dict.fromkeys(work_item_ids):
        row = connection.execute(select(work_items).where(
            work_items.c.task_id == task_id,
            work_items.c.work_item_id == item_id,
        )).mappings().one_or_none()
        if row is None or row["state"] not in {"ready", "running", "submitted"}:
            continue
        session_id = row["owner_session_id"]
        if not session_id:
            continue
        if active_work_item_run(connection, task_id, item_id, session_id) is not None:
            continue
        if _has_open_wait(connection, task_id, item_id):
            continue
        session = connection.execute(select(
            agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at,
        ).where(agent_sessions.c.session_id == session_id)).mappings().one_or_none()
        if session is None or session["deleted_at"] is not None or session["state"] not in {"idle", "paused"}:
            continue
        targets.append((item_id, session_id, int(session["version"])))
    return targets


def _format_rework_message(
    reason_title: str, details: Sequence[str], *, attempt_no: int, max_attempts: int,
) -> str:
    lines = [f"【自动返工 第 {attempt_no}/{max_attempts} 次】{reason_title}"]
    lines.extend(line.strip() for line in details if line and line.strip())
    lines.append(
        "请根据上述具体问题修改代码，确保仅修改当前工作项允许的 writable_paths，"
        "完成必要自检后重新提交有效候选版本。"
    )
    message = "\n".join(lines).replace("\x00", "")
    return message if len(message) <= 3800 else message[:3799] + "…"


def trigger_auto_rework(
    ctx: AutopilotContext,
    *,
    trigger_id: str,
    reason_title: str,
    details: Sequence[str],
    target_work_item_ids: Sequence[str],
    merge_entry: MergeQueueEntry | None = None,
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_current")
        if _has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("skipped", "workspace_handoff_active")
        used = auto_rework_attempts_used(uow.connection, task)
        limit = project_rework_limit(uow.connection, task["project_id"])
        targets = _resolvable_dev_targets(uow.connection, ctx.subject_id, target_work_item_ids)

    if used >= limit:
        if merge_entry is not None:
            withdraw_merge_entry(ctx, merge_entry, key_suffix=f"limit:{trigger_id}")
        return AutopilotOutcome("skipped", "auto_rework_limit_reached")

    if not targets:
        if merge_entry is not None:
            withdraw_merge_entry(ctx, merge_entry, key_suffix=f"no-target:{trigger_id}")
        return AutopilotOutcome("skipped", "auto_rework_target_unavailable")

    if merge_entry is not None:
        if not withdraw_merge_entry(ctx, merge_entry, key_suffix=f"rework:{trigger_id}"):
            return AutopilotOutcome("skipped", "merge_withdraw_failed")

    message = _format_rework_message(
        reason_title, details, attempt_no=used + 1, max_attempts=limit,
    )
    starter = _agent_starter(ctx)
    queued = 0
    last_skip: str | None = None
    for item_id, session_id, session_version in targets:
        outcome, code = _start_work_item_run(
            ctx, starter, item_id, role="developer",
            session_id=session_id, expected_session_version=session_version,
            idempotency_key=f"auto-rework-{short_hash(trigger_id + ':' + item_id)}",
            human_message=message,
        )
        if outcome == "succeeded":
            queued += 1
        else:
            last_skip = code
            if code in _STOP_PROPAGATION_CODES:
                break
    if queued:
        return AutopilotOutcome("succeeded", AUTO_REWORK_QUEUED_CODE)
    return AutopilotOutcome("skipped", last_skip or "auto_rework_target_unavailable")
