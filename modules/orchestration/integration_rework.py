"""分析组合、合并和最终检查失败的原因，定位责任候选和证据。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
import yaml

from database.uow import UnitOfWork
from modules.agent_runtime.registration import active_work_item_run
from modules.common.text_safety import safe_context_text
from modules.agent_runtime.agent_waits import has_open_agent_wait
from modules.tasks.command_support import TaskCommandContext, command_result, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import MAX_REVISION, task_resource
from modules.tasks.tables import tasks, work_items
from modules.tasks.work_dependencies import assign_delivery_paths
from modules.tasks.writable_paths import (
    glob_covered_by,
    globs_overlap,
    is_glob_allowed,
    is_path_allowed,
    path_matches_any,
    read_writable_policy,
)
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import read_build_intent
from modules.identity.authorization import authorize_current
from modules.integration.candidates import candidate_reference
from modules.integration.composition import SCHEMA as COMPOSITION_SCHEMA, current_selection, latest_composition
from modules.integration.merge_queue import MergeQueueApplication, finish_entry, start_head
from modules.integration.merge_records import IN_PROGRESS, read_attempt, read_entry
from modules.integration.merge_validity import current_merge_candidates
from modules.integration.product_checks import SCHEMA as CHECK_SCHEMA, last_check
from modules.collaboration.rework_sources import (
    fingerprint_feedback as _fingerprint,
    truncate_reason as _truncate_reason,
    feedback_work_item,
)
from modules.integration.verification import report_evidence_ref
from modules.sync.events import append_event
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext
from modules.workflow.engineering_enqueuers import engineering_enqueuer
from modules.workspaces.tables import current_workspaces as workspaces, workspace_candidates
from packages.contracts.integration.composition import CompositionSource, CompositionView
from packages.contracts.integration.merge_queue import (
    AdvanceMergeRequest,
    IntegrationAttempt,
    MERGE_SCHEMA,
    MergeQueueEntry,
)
from packages.contracts.integration.product_checks import ProductCheck
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.tasks.requests import TASK_EVENT_SCHEMA
from packages.contracts.tasks.results import TaskChangedEvent
from packages.contracts.tasks.work_items import WorkItemRequirements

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


def current_workspace_candidate(connection, task_id: str, item_id: str) -> str | None:
    """迟到的结果也会归档。只选择已被工作项采纳且工作区未变的候选。"""
    candidate = workspace_candidates.c
    return connection.scalar(
        select(candidate.candidate_id)
        .join(workspaces, workspaces.c.workspace_id == candidate.workspace_id)
        .join(event_log, event_log.c.event_id == "workspace-receipt-" + candidate.created_by_command_id)
        .where(
            candidate.task_id == task_id, candidate.work_item_id == item_id,
            candidate.workspace_revision == workspaces.c.workspace_revision,
            candidate.write_generation == workspaces.c.write_generation,
            event_log.c.payload["applicable"].as_boolean().is_(True),
        )
        .order_by(candidate.created_at.desc(), candidate.candidate_id.desc())
        .limit(1)
    )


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

    # 归因不明确时交给原开发项。组合工作项没有可直接修改的开发目录。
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


def withdraw_merge_entry(ctx: AutopilotContext, entry: MergeQueueEntry, *, key_suffix: str) -> bool:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        current = read_entry(uow.connection, entry.entry_id)
        if current.state == "withdrawn":
            return True
        if current.state == "merged" or current.state in IN_PROGRESS or current.attempt_id != entry.attempt_id:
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
    updated = merge_app(ctx).advance(
        ctx.actor, entry.entry_id, request,
        idempotency_key=f"auto-withdraw-{short_hash(key_suffix)}",
    )
    return updated.state == "withdrawn"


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
            assignment = getattr(req, "assignment", None)
            if assignment and path_matches_any(target_file, assignment.writable_globs):
                return row, req
    for keyword in _DELIVERY_OWNER_KEYWORDS:
        for row, req in dev_items:
            assignment = getattr(req, "assignment", None)
            if assignment and keyword in assignment.key.casefold():
                return row, req
    by_id = {row["work_item_id"]: (row, req) for row, req in dev_items}
    for src in reversed(sources):
        if src.work_item_id in by_id:
            return by_id[src.work_item_id]
    return dev_items[-1]


def _delivery_config_target(
    context: TaskCommandContext, entry: MergeQueueEntry, reason_code: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """在返工事务里为构建配置选一个开发项，只增加允许且未分配的路径。"""
    task, uow = context.task, context.uow
    composition = latest_composition(uow.connection, task, candidate_id=entry.candidate.candidate_id)
    if composition is None:
        return (entry.candidate.binding.work_item_id,), ()

    rows = uow.connection.execute(select(work_items).where(
        work_items.c.task_id == task["task_id"],
        work_items.c.declaration_id == task["declaration_id"],
        work_items.c.required.is_(True),
        work_items.c.state != "cancelled",
    ).with_for_update()).mappings().all()
    dev_items: list[tuple[Mapping[str, Any], WorkItemRequirements]] = []
    for row in rows:
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        assignment = getattr(req, "assignment", None)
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
        or has_open_agent_wait(uow.connection, task["task_id"], target_id)
        or target_row["revision"] >= MAX_REVISION
    ):
        return (target_id,), ()

    declaration = read_declaration(uow.connection, task)
    project_globs, protected_globs = read_writable_policy(uow.connection, task["project_id"], declaration)
    other_globs = tuple(
        pattern
        for row, req in dev_items
        if row["work_item_id"] != target_id and getattr(req, "assignment", None) is not None
        for pattern in getattr(req, "assignment").writable_globs
    )
    target_assignment = getattr(target_req, "assignment", None)
    if target_assignment is None:
        return (target_id,), ()
    current_globs = target_assignment.writable_globs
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
        update_task(context)
        assign_delivery_paths(uow.connection, context.task, target_row, target_req, to_add)
        append_event(
            uow.connection,
            command_id=context.envelope.command_id,
            project_id=context.task["project_id"],
            aggregate_kind="task",
            aggregate_id=context.task["task_id"],
            aggregate_version=context.task["version"],
            event_id=f"auto-rework-globs-{short_hash(entry.attempt_id + ':' + target_id)}",
            event_type="task.work_plan_updated",
            schema_version=TASK_EVENT_SCHEMA,
            payload=TaskChangedEvent(
                result=command_result(context, "planned", "work_plan_delivery_paths_assigned"),
            ),
        )
    return (target_id,), tuple(to_add)


def integration_failure_sources(
    context: TaskCommandContext, failure: CompositionView | IntegrationAttempt | ProductCheck,
    entry: MergeQueueEntry | None, report: VerificationReport | None, targets: Sequence[str],
    title: str, details: list[str], *, delivery_config: bool,
) -> list[dict]:
    """先核对本轮候选并保存全部归属，再退回工作项，避免上游退回后找不到下游原候选。"""
    connection, task = context.uow.connection, context.task
    check_ids = ()
    if isinstance(failure, CompositionView):
        if (failure != latest_composition(connection, task)
                or failure.control_revision != task["control_revision"]
                or failure.input_validity_revision != task["input_validity_revision"]):
            return []
        selected = {src.key: src.candidate_id for src in failure.sources}
        _, _, sources, selections, _, inputs = current_selection(connection, task, selected)
        if sources != failure.sources or inputs != failure.input_set_ref:
            return []
        candidates = {snap.binding.work_item_id: snap for snap, _ in selections.values()}
        source_id = failure.operation_id
        result_event_id = connection.scalar(
            select(event_log.c.event_id)
            .where(
                event_log.c.project_id == task["project_id"],
                event_log.c.correlation_id == source_id,
                event_log.c.schema_version == COMPOSITION_SCHEMA,
                event_log.c.event_type == "task.composition_" + failure.state,
            )
            .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc())
            .limit(1)
        )
        if result_event_id is None:
            return []
        refs = [candidate_reference("evidence", result_event_id, COMPOSITION_SCHEMA, "integration", failure)]
    else:
        current = read_entry(connection, entry.entry_id, for_update=True)
        if (current != entry or entry.control_revision != task["control_revision"]
                or entry.input_validity_revision != task["input_validity_revision"]):
            return []
        authorize_current(context.uow, context.actor, task_resource(task), "candidate.submit")
        candidates = current_merge_candidates(connection, task, entry.candidate)
        if len(candidates) == 1 and current_workspace_candidate(
            connection, task["task_id"], entry.candidate.binding.work_item_id,
        ) != entry.candidate.candidate_id:
            return []
        inputs = entry.source_input_set_ref
        if isinstance(failure, IntegrationAttempt):
            source_id = failure.attempt_id
            refs = [candidate_reference("evidence", source_id, MERGE_SCHEMA, "integration", failure)]
        else:
            latest = last_check(connection, event_log.c.project_id == task["project_id"],
                event_log.c.payload["subject_id"].astext == entry.attempt_id)
            if failure != latest:
                return []
            source_id = failure.command_id
            event_id = f"check-{source_id}-{failure.sequence}"
            refs = [candidate_reference("evidence", event_id, CHECK_SCHEMA, "integration", failure)]
            if report:
                refs.append(report_evidence_ref(report))
                check_ids = tuple(dict.fromkeys((*report.failed_check_ids, *report.missing_check_ids)))
    if delivery_config:
        delivery_targets, paths = _delivery_config_target(context, entry, failure.reason_code)
        targets = delivery_targets or targets
        if paths:
            details.insert(1, f"已为当前工作项增加可写路径：{', '.join(paths)}。")

    issue = dict(title=title, reason=_truncate_reason("\n".join(details)), severity="blocking",
                 check_ids=check_ids, fingerprint=_fingerprint("integration", title, *sorted(check_ids)))
    result = []
    for item_id in targets:
        candidate = candidates[item_id]
        _, owner = feedback_work_item(connection, task, candidate, submitted=not delivery_config)
        result.append(dict(
            source_kind="integration", source_id=source_id, issues=[issue],
            candidate_id=candidate.candidate_id, candidate_commit=candidate.candidate_commit,
            source_input_set_ref=inputs, evidence_refs=refs, work_item_id=item_id, owner_session_id=owner,
            control_revision=task["control_revision"], input_validity_revision=task["input_validity_revision"],
        ))
    return result


def withdraw_failed_entry(context: TaskCommandContext, entry: MergeQueueEntry, client) -> None:
    """与返工登记同一事务撤回失败尝试，并启动这个分支的下一项。"""
    finish_entry(context.uow, entry, "withdrawn", context.envelope.command_id, context.task["version"])
    start_head(context.uow, engineering_enqueuer(client, "integration"), entry)
