"""结构化自动返工配额、合并撤回、通用失败归因与工作项唤醒。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import func, select, update
import yaml

from database.commands import get_by_id
from database.uow import UnitOfWork
from modules.agent_runtime.autopilot_handlers import (
    _STOP_PROPAGATION_CODES,
    _agent_starter,
    _has_active_handoff,
    _has_open_wait,
    _start_work_item_run,
    _task_is_current,
)
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.source_context import safe_context_text
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.collaboration.command_support import TaskCommandContext, command_result, lock_task_access, update_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.facts import read_declaration
from modules.collaboration.guards import MAX_REVISION
from modules.collaboration.tables import tasks, work_items
from modules.collaboration.work_dependencies import refresh_work_dependencies
from modules.collaboration.writable_paths import (
    glob_covered_by, globs_overlap, is_glob_allowed, is_path_allowed, path_matches_any, read_writable_policy,
)
from modules.delivery.errors import BuildBoundaryError
from modules.delivery.queries import read_build_intent
from modules.integration.composition import latest_composition
from modules.integration.merge_queue import MergeQueueApplication
from modules.integration.merge_records import read_attempt, read_entry
from modules.projects.tables import projects
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workflow.tables import autopilot_jobs
from packages.contracts.p1.task_internal import TaskChangedEvent
from packages.contracts.p2.composition import CompositionSource, CompositionView
from packages.contracts.p2.merge_queue import AdvanceMergeRequest, IntegrationAttempt, MergeQueueEntry
from packages.contracts.p2.product_checks import ProductCheck
from packages.contracts.p2.verification import VerificationReport
from packages.contracts.p2.work_item_run import WorkItemRequirements

AUTO_REWORK_QUEUED_CODE = "auto_rework_queued"
_MAX_DETAIL_LOG_CHARS = 800
_MAX_DETAIL_PATHS = 24
_DELIVERY_CONFIG_GLOBS = ("cloudhelm.project.json", "compose.yaml", "Dockerfile", ".dockerignore", "nginx.conf")
_DELIVERY_OWNER_KEYWORDS = ("build", "infra", "deploy", "ops", "docker", "devops", "config", "docs")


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


def composition_conflict_targets(composition: CompositionView) -> tuple[str, ...]:
    by_key = {src.key: src for src in composition.sources}
    owners = [by_key[key] for key in composition.conflict_owners if key in by_key]
    if not owners:
        owners = list(composition.sources)
    if composition.conflict_path:
        out_of_bounds = [
            src for src in owners
            if not is_path_allowed(composition.conflict_path, src.writable_globs)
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
            if any(path_matches_any(path, src.writable_globs) for path in conflict_paths)
        ]
        if matched:
            return tuple(dict.fromkeys(matched))
    return tuple(dict.fromkeys(src.work_item_id for src in composition.sources))


def _normalize_rel_path(raw: str, base: PurePosixPath = PurePosixPath(".")) -> str | None:
    if not isinstance(raw, str) or not raw or raw.startswith("/") or "\\" in raw:
        return None
    parts: list[str] = [] if str(base) == "." else list(base.parts)
    for part in PurePosixPath(raw).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts) if parts else "."


def _service_source_hints(compose_source: str, compose_path: str) -> dict[str, tuple[str, ...]]:
    """从 Compose 源码解析各服务的构建上下文目录或 Dockerfile 路径，用于通用归因。"""
    try:
        document = yaml.safe_load(compose_source)
    except (yaml.YAMLError, ValueError, RecursionError):
        return {}
    if not isinstance(document, dict) or not isinstance(document.get("services"), dict):
        return {}
    base = PurePosixPath(compose_path).parent
    hints: dict[str, tuple[str, ...]] = {}
    for name, spec in document["services"].items():
        if not isinstance(name, str) or not isinstance(spec, dict):
            continue
        build = spec.get("build")
        paths: list[str] = []
        if isinstance(build, str):
            ctx = _normalize_rel_path(build, base)
            if ctx and ctx != ".":
                paths.append(ctx)
        elif isinstance(build, dict):
            ctx = _normalize_rel_path(str(build.get("context", ".")), base)
            if ctx and ctx != ".":
                paths.append(ctx)
            df = build.get("dockerfile")
            if isinstance(df, str):
                df_path = _normalize_rel_path(df, PurePosixPath(ctx) if ctx else base)
                if df_path and df_path != ".":
                    paths.append(df_path)
        if paths:
            hints[name] = tuple(dict.fromkeys(paths))
    return hints


def _sources_matching_path(sources: Sequence[CompositionSource], path: str) -> list[str]:
    clean = path.strip("/")
    if not clean or clean == ".":
        return []
    matched = [
        src.work_item_id for src in sources
        if path_matches_any(clean, src.writable_globs)
        or any(globs_overlap(f"{clean}/**", pattern) for pattern in src.writable_globs)
    ]
    return list(dict.fromkeys(matched))


def _sources_for_directory(
    sources: Sequence[CompositionSource], directory: str, changed_paths: Sequence[str],
) -> list[str]:
    clean = directory.strip("/")
    if not clean or clean == ".":
        return []
    scoped_changed = [path for path in changed_paths if path == clean or path.startswith(clean + "/")]
    if scoped_changed:
        matched = [
            src.work_item_id for src in sources
            if any(path_matches_any(path, src.writable_globs) for path in scoped_changed)
        ]
        if matched:
            return list(dict.fromkeys(matched))
    return _sources_matching_path(sources, clean)


def _coordinator_work_item_id(connection, task: Mapping[str, Any]) -> str | None:
    row = connection.execute(select(work_items.c.work_item_id, work_items.c.owner_session_id).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.declaration_id == task["declaration_id"],
        work_items.c.state != "cancelled",
        work_items.c.run_requirements_json["assignment"]["key"].astext == "integration",
    ).limit(1)).mappings().one_or_none()
    if row is None or not row["owner_session_id"]:
        return None
    has_coord_run = connection.scalar(select(agent_runs.c.run_id).where(
        agent_runs.c.session_id == row["owner_session_id"],
        agent_runs.c.start_json["policy"]["role"].astext == "coordinator",
    ).limit(1))
    return row["work_item_id"] if has_coord_run is not None else None


def final_check_failure_targets(
    connection,
    task: Mapping[str, Any],
    entry: MergeQueueEntry,
    report: VerificationReport | None,
    check: ProductCheck,
) -> tuple[str, ...]:
    """按失败检查项的 service/working_dir/paths、候选变更文件列表和工作项 writable_globs 归因。"""
    composition = latest_composition(connection, task, candidate_id=entry.candidate.candidate_id)
    if composition is None:
        return (entry.candidate.binding.work_item_id,)

    attempt = read_attempt(connection, entry.attempt_id)
    changed_paths = attempt.changed_paths if attempt is not None else ()
    build_op_id = (report.build_operation_id if report is not None else None) or check.build_operation_id
    build = None
    if build_op_id:
        try:
            _, build = read_build_intent(connection, build_op_id)
        except (BuildBoundaryError, TaskBoundaryError):
            build = None

    attributed: list[str] = []
    if report is not None and build is not None:
        definition = build.fixed_inputs.definition
        service_hints = _service_source_hints(definition.compose_source, definition.compose.path)
        commands_by_id = {item.id: item for item in definition.acceptance.commands}
        http_by_id = {item.id: item for item in definition.acceptance.http_checks}
        failed_ids = tuple(dict.fromkeys((*report.failed_check_ids, *report.missing_check_ids)))
        for check_id in failed_ids:
            matched: list[str] = []
            if check_id in commands_by_id:
                cmd = commands_by_id[check_id]
                for path in cmd.paths:
                    matched.extend(_sources_for_directory(composition.sources, path, changed_paths))
                if not matched and cmd.working_dir and cmd.working_dir != ".":
                    matched.extend(_sources_for_directory(composition.sources, cmd.working_dir, changed_paths))
                if not matched and cmd.service:
                    for hint in service_hints.get(cmd.service, ()):
                        matched.extend(_sources_for_directory(composition.sources, hint, changed_paths))
            elif check_id in http_by_id:
                chk = http_by_id[check_id]
                if chk.service:
                    for hint in service_hints.get(chk.service, ()):
                        matched.extend(_sources_for_directory(composition.sources, hint, changed_paths))
            attributed.extend(matched)

    if attributed:
        return tuple(dict.fromkeys(attributed))

    if changed_paths:
        changed_owners = [
            src.work_item_id for src in composition.sources
            if any(path_matches_any(path, src.writable_globs) for path in changed_paths)
        ]
        if changed_owners:
            return tuple(dict.fromkeys(changed_owners))

    coord_id = _coordinator_work_item_id(connection, task)
    if coord_id is not None:
        return (coord_id,)
    return tuple(dict.fromkeys(src.work_item_id for src in composition.sources))


def _trim_snippet(text: str | None, *, limit: int = _MAX_DETAIL_LOG_CHARS) -> str | None:
    if not text:
        return None
    cleaned = safe_context_text(text).replace("\x00", "").strip()
    if not cleaned:
        return None
    return cleaned if len(cleaned) <= limit else "[...截断] " + cleaned[-(limit - 8):]


def final_check_failure_details(
    connection,
    entry: MergeQueueEntry,
    report: VerificationReport | None,
    check: ProductCheck | None = None,
) -> list[str]:
    """生成包含失败 check_id、失败摘要、日志片段和变更文件列表的返工详情。"""
    details: list[str] = []
    if report is not None:
        attempt_id = check.request.attempt_id if check is not None else entry.attempt_id
        details.append(f"验收报告：{report.report_id}（合并尝试 {attempt_id}）")
        if report.failed_check_ids:
            details.append(f"失败检查项：{', '.join(report.failed_check_ids)}")
        if report.missing_check_ids:
            details.append(f"缺失检查项：{', '.join(report.missing_check_ids)}")
        for phase in report.phases:
            for item in phase.checks:
                if item.status not in {"failed", "error"}:
                    continue
                code_info = (
                    f"HTTP {item.http_status}" if item.http_status is not None
                    else (f"退出码 {item.exit_code}" if item.exit_code is not None else "执行异常")
                )
                details.append(f"- [{item.check_id}]（{code_info}）{safe_context_text(item.summary)}")
                log_snippet = _trim_snippet(item.stderr_tail) or _trim_snippet(item.stdout_tail)
                if log_snippet:
                    details.append(f"  日志片段：{log_snippet}")
            if not phase.checks and phase.failure_detail:
                details.append(f"- 阶段 {phase.phase}：{safe_context_text(phase.failure_detail)}")
                log_snippet = _trim_snippet(phase.stderr_tail) or _trim_snippet(phase.stdout_tail)
                if log_snippet:
                    details.append(f"  日志片段：{log_snippet}")
        if report.integrity_errors:
            details.append(f"完整性异常：{', '.join(report.integrity_errors)}")

    attempt = read_attempt(connection, entry.attempt_id)
    changed_paths = attempt.changed_paths if attempt is not None else ()
    if changed_paths:
        shown = ", ".join(changed_paths[:_MAX_DETAIL_PATHS])
        suffix = f" 等共 {len(changed_paths)} 个文件" if len(changed_paths) > _MAX_DETAIL_PATHS else ""
        details.append(f"候选变更文件：{shown}{suffix}")
    return details


def _augment_rework_details(connection, entry: MergeQueueEntry, trigger_id: str, details: Sequence[str]) -> list[str]:
    merged = [line.strip() for line in details if line and line.strip()]
    joined = "\n".join(merged)
    if "日志片段：" not in joined:
        report_payload = connection.scalar(
            select(event_log.c.payload)
            .where(
                event_log.c.project_id == entry.project_id,
                event_log.c.event_type == "verification.reported",
                event_log.c.payload["task_id"].astext == entry.task_id,
                event_log.c.payload["round_id"].astext == trigger_id,
            )
            .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc())
            .limit(1)
        )
        if report_payload is not None:
            report = VerificationReport.model_validate(report_payload)
            for phase in report.phases:
                for item in phase.checks:
                    if item.status not in {"failed", "error"}:
                        continue
                    code_info = (
                        f"HTTP {item.http_status}" if item.http_status is not None
                        else (f"退出码 {item.exit_code}" if item.exit_code is not None else "执行异常")
                    )
                    line = f"- [{item.check_id}]（{code_info}）{safe_context_text(item.summary)}"
                    if line not in merged:
                        merged.append(line)
                    log_snippet = _trim_snippet(item.stderr_tail) or _trim_snippet(item.stdout_tail)
                    if log_snippet:
                        merged.append(f"  日志片段：{log_snippet}")
                if not phase.checks:
                    log_snippet = _trim_snippet(phase.stderr_tail) or _trim_snippet(phase.stdout_tail)
                    if log_snippet:
                        merged.append(f"  阶段 {phase.phase} 日志片段：{log_snippet}")
    if "候选变更文件：" not in joined:
        attempt = read_attempt(connection, entry.attempt_id)
        changed_paths = attempt.changed_paths if attempt is not None else ()
        if changed_paths:
            shown = ", ".join(changed_paths[:_MAX_DETAIL_PATHS])
            suffix = f" 等共 {len(changed_paths)} 个文件" if len(changed_paths) > _MAX_DETAIL_PATHS else ""
            merged.append(f"候选变更文件：{shown}{suffix}")
    return merged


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
) -> list[tuple[str, str, int, str]]:
    targets: list[tuple[str, str, int, str]] = []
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
        assignment = (row["run_requirements_json"] or {}).get("assignment") or {}
        role = "coordinator" if assignment.get("key") == "integration" else "developer"
        targets.append((item_id, session_id, int(session["version"]), role))
    return targets


def _pick_delivery_owner(
    dev_items: Sequence[tuple[Mapping[str, Any], WorkItemRequirements]],
    sources: Sequence[CompositionSource],
    *,
    reason_code: str,
) -> tuple[Mapping[str, Any], WorkItemRequirements] | None:
    if not dev_items:
        return None
    check_files = (
        ("Dockerfile", "compose.yaml", "cloudhelm.project.json")
        if reason_code.startswith("build_dockerfile") or reason_code.startswith("build_context")
        else ("cloudhelm.project.json", "compose.yaml", "Dockerfile")
    )
    for target_file in check_files:
        for row, req in dev_items:
            if req.assignment and path_matches_any(target_file, req.assignment.writable_globs):
                return row, req
    for keyword in _DELIVERY_OWNER_KEYWORDS:
        for row, req in dev_items:
            if req.assignment and keyword in req.assignment.key.casefold():
                return row, req
    by_id = {row["work_item_id"]: (row, req) for row, req in dev_items}
    for src in reversed(sources):
        if src.work_item_id in by_id:
            return by_id[src.work_item_id]
    return dev_items[-1]


def ensure_delivery_config_target(
    ctx: AutopilotContext,
    entry: MergeQueueEntry,
    *,
    reason_code: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """为缺少/异常的构建与项目描述配置自动选定唯一负责开发项，并补齐非重叠的可写路径。"""
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_is_current(task, ctx):
            return (), ()
        if auto_rework_attempts_used(uow.connection, task) >= project_rework_limit(uow.connection, task["project_id"]):
            return (), ()
        composition = latest_composition(uow.connection, task, candidate_id=entry.candidate.candidate_id)
    if composition is None:
        return (entry.candidate.binding.work_item_id,), ()

    with UnitOfWork(ctx.runtime.engine) as uow:
        task, auth = lock_task_access(uow, ctx.actor, ctx.subject_id, "task.command")
        if not _task_is_current(task, ctx):
            return (), ()
        if auto_rework_attempts_used(uow.connection, task) >= project_rework_limit(uow.connection, task["project_id"]):
            return (), ()
        rows = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == task["task_id"],
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.state != "cancelled",
        ).with_for_update()).mappings().all()
        dev_items: list[tuple[Mapping[str, Any], WorkItemRequirements]] = []
        for row in rows:
            req = WorkItemRequirements.model_validate(row["run_requirements_json"])
            assignment = req.assignment
            if (
                assignment is None
                or assignment.key == "integration"
                or assignment.transferred_to is not None
                or row["state"] not in {"ready", "running", "submitted"}
                or not row["owner_session_id"]
            ):
                continue
            dev_items.append((row, req))
        chosen = _pick_delivery_owner(dev_items, composition.sources, reason_code=reason_code)
        if chosen is None:
            return (), ()
        target_row, target_req = chosen
        target_id = target_row["work_item_id"]
        if (
            active_work_item_run(uow.connection, task["task_id"], target_id, target_row["owner_session_id"]) is not None
            or _has_open_wait(uow.connection, task["task_id"], target_id)
            or target_row["revision"] >= MAX_REVISION
        ):
            return (target_id,), ()

        declaration = read_declaration(uow.connection, task)
        project_globs, protected_globs = read_writable_policy(uow.connection, task["project_id"], declaration)
        other_globs = tuple(
            pattern
            for row, req in dev_items
            if row["work_item_id"] != target_id and req.assignment is not None
            for pattern in req.assignment.writable_globs
        )
        current_globs = target_req.assignment.writable_globs
        to_add: list[str] = []
        for pattern in _DELIVERY_CONFIG_GLOBS:
            if glob_covered_by(pattern, current_globs):
                continue
            if not is_glob_allowed(pattern, project_globs, protected_globs):
                continue
            if any(globs_overlap(pattern, other) for other in other_globs):
                continue
            if len(current_globs) + len(to_add) >= 128:
                break
            to_add.append(pattern)

        if to_add:
            envelope = get_by_id(uow.connection, ctx.source_command_id).envelope
            task_ctx = TaskCommandContext(uow, ctx.actor, task, auth, envelope)
            update_task(task_ctx)
            new_assignment = target_req.assignment.model_copy(update={
                "writable_globs": (*current_globs, *to_add),
                "plan_revision": task_ctx.task["version"],
            })
            updated_req = target_req.model_copy(update={
                "assignment": new_assignment,
                "submitted_candidate_id": None,
            })
            uow.connection.execute(update(work_items).where(
                work_items.c.work_item_id == target_id,
            ).values(
                revision=target_row["revision"] + 1,
                state="ready",
                blocked_reason=None,
                run_requirements_json=updated_req.model_dump(mode="json"),
            ))
            refresh_work_dependencies(uow.connection, task["task_id"])
            append_event(
                uow.connection,
                command_id=ctx.source_command_id,
                project_id=task_ctx.task["project_id"],
                aggregate_kind="task",
                aggregate_id=task_ctx.task["task_id"],
                aggregate_version=task_ctx.task["version"],
                event_id=f"auto-rework-globs-{short_hash(ctx.workflow_id + ':' + target_id)}",
                event_type="task.work_plan_updated",
                schema_version="p1-task-event-r1",
                payload=TaskChangedEvent(
                    result=command_result(task_ctx, "planned", "work_plan_delivery_paths_assigned"),
                ),
            )
        return (target_id,), tuple(to_add)


def _format_rework_message(
    reason_title: str, details: Sequence[str], *, attempt_no: int, max_attempts: int,
) -> str:
    lines = [f"【自动返工 第 {attempt_no}/{max_attempts} 次】{reason_title}"]
    lines.extend(safe_context_text(line.strip()) for line in details if line and line.strip())
    lines.append(
        "请根据上述失败检查项、日志片段和变更范围修改代码，仅修改当前工作项允许的 writable_globs，"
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
        enriched_details = (
            _augment_rework_details(uow.connection, merge_entry, trigger_id, details)
            if merge_entry is not None else list(details)
        )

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
        reason_title, enriched_details, attempt_no=used + 1, max_attempts=limit,
    )
    starter = _agent_starter(ctx)
    queued = 0
    last_skip: str | None = None
    for item_id, session_id, session_version, role in targets:
        outcome, code = _start_work_item_run(
            ctx, starter, item_id, role=role,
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
