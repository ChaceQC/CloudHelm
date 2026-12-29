"""用已提交的候选执行组合、合并和最终检查，将失败原因交给开发工作流。"""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from database.commands import commands
from database.connection import BusinessPools
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.registration import active_work_item_run
from modules.tasks.autopilot import admit_task, enqueue_autopilot, task_is_current
from modules.workspaces.handoff_gates import has_active_handoff
from modules.orchestration.task_app import task_app
from modules.orchestration.autopilot_completion import (
    handle_after_human_test,
    handle_after_merge_applied,
    trigger_auto_merge_after_final_check,
)
from modules.orchestration.development_rework import trigger_auto_rework
from modules.tasks.guards import read_declaration
from modules.tasks.records import contract_digest
from modules.tasks.tables import task_declarations, tasks, work_items
from modules.tasks.work_dependencies import current_submissions
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.orchestration.integration_rework import (
    composition_conflict_targets,
    current_workspace_candidate,
    final_check_failure_details,
    final_check_failure_targets,
    merge_app,
    merge_conflict_targets,
    short_hash,
)
from modules.integration.composition import latest_composition
from modules.integration.merge_records import entry_for_attempt, queue_head, read_attempt, read_entry
from modules.integration.merge_tables import merge_queue
from modules.integration.product_checks import last_check, record_code_merge_check_in_uow, start_check
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext, register_autopilot_handler
from modules.common.outcomes import AutopilotOutcome
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as dev_operations,
    workspace_development_environments as dev_environments,
)
from modules.workspaces.operations import pending_workspace_operations
from packages.contracts.integration.composition import ComposeCandidatesRequest
from packages.contracts.integration.merge_queue import EnqueueMergeRequest, MergeQueueEntry
from packages.contracts.integration.product_checks import FinalCheckRequest
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.sandboxes.development_requests import DisposeWorkspaceDevelopmentRequest
from packages.contracts.tasks.work_items import WorkItemRequirements

_UNKNOWN_SUFFIXES = ("_unknown", "_unconfirmed", "_reconciliation_required", "_requires_reconciliation")
REWORKABLE_COMPOSITION_CODES = frozenset({"candidate_file_conflict", "candidate_path_not_allowed"})
_REWORKABLE_PREBUILD_CODES = frozenset({
    "project_descriptor_required",
    "workspace_project_descriptor_invalid",
    "build_dockerfile_missing",
    "build_context_path_invalid",
    "build_dockerfile_path_invalid",
    "build_candidate_compose_missing",
    "build_candidate_compose_invalid",
    "build_candidate_compose_sensitive_value",
    "build_config_schema_missing",
    "build_migration_service_missing",
    "build_migration_database_service_missing",
    "build_backup_service_missing",
    "build_migration_chain_unsupported",
    "project_preview_service_missing",
    "image_source_missing",
    "service_count_out_of_bounds",
    "undeclared_controlled_variable",
})


def _is_reworkable_prebuild_failure(reason: str) -> bool:
    if not reason or reason.endswith(_UNKNOWN_SUFFIXES):
        return False
    return reason in _REWORKABLE_PREBUILD_CODES or reason.startswith("compose_")


def _prebuild_rework_details(reason: str, check) -> tuple[str, list[str]]:
    title_map = {
        "project_descriptor_required": "正式验收前缺少项目描述文件 cloudhelm.project.json",
        "workspace_project_descriptor_invalid": "项目描述文件 cloudhelm.project.json 校验未通过",
        "build_dockerfile_missing": "compose.yaml 声明的 Dockerfile 缺失",
        "build_candidate_compose_missing": "缺少 compose.yaml 编排文件",
        "build_candidate_compose_invalid": "compose.yaml 编排文件校验未通过",
    }
    title = title_map.get(reason, f"正式验收前构建配置校验未通过（{reason}）")
    details = [
        f"失败原因码：{reason}（合并尝试 {check.request.attempt_id}）",
    ]
    details.extend([
        "CloudHelm 合并前构建要求仓库根目录具备有效的 cloudhelm.project.json（schema_revision 为 project-descriptor-r2）、compose.yaml 和对应 Dockerfile。",
        "请先调用 compose.validate（allow_build=true）获取完整 schema_hint 并校验配置；如果是多 Agent 分工任务，可先用 peer.diff 查看其他工作项产出文件，确保 Dockerfile 在集成合并后的完整源码目录中能直接构建成功（纯静态前端可用 nginx 等轻量镜像托管），不要改动其他工作项拥有的文件。",
        "确认 compose.validate 返回 valid=true 后，重新冻结并提交候选版本。",
    ])
    return title, details


def _has_active_merge_candidate(connection, task_id: str, candidate_id: str) -> bool:
    return connection.scalar(select(merge_queue.c.entry_id).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state != "withdrawn",
        merge_queue.c.record_json["candidate"]["candidate_id"].astext == candidate_id,
    ).limit(1)) is not None


def _task_guard(task: Mapping[str, Any]) -> dict[str, int]:
    return {
        "expected_version": task["version"],
        "expected_control_revision": task["control_revision"],
        "expected_input_validity_revision": task["input_validity_revision"],
    }


def _enqueue_candidate(ctx: AutopilotContext, candidate_id: str) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_user", "workspace_handoff_active")
        if _has_active_merge_candidate(uow.connection, ctx.subject_id, candidate_id):
            return AutopilotOutcome("waiting_external", "merge_candidate_already_enqueued")
        request = EnqueueMergeRequest(**_task_guard(task), candidate_id=candidate_id)
    merge_app(ctx).enqueue(
        ctx.actor, ctx.subject_id, request,
        idempotency_key="auto-enqueue-" + contract_digest(request)[7:],
    )
    return AutopilotOutcome("waiting_external", "merge_enqueued")


def _candidate_selection(connection, task, rows) -> tuple[str | None, dict[str, str]]:
    """只认当前工作区版本，组合候选还要与各开发项最新提交一致。"""
    if len(rows) == 1 and not rows[0]["run_requirements_json"].get("assignment"):
        if rows[0]["state"] not in {"submitted", "accepted"}:
            return None, {}
        return current_workspace_candidate(connection, task["task_id"], rows[0]["work_item_id"]), {}

    needed = ()
    items = []
    for row in rows:
        req = WorkItemRequirements.model_validate(row["run_requirements_json"])
        assignment = getattr(req, "assignment", None)
        if not assignment or assignment.transferred_to is not None:
            continue
        if assignment.key == "integration":
            needed = assignment.depends_on
        if row["state"] in {"submitted", "accepted"}:
            items.append(req)
    submitted = current_submissions(items)
    if not all(key in submitted for key in needed):
        return None, {}
    return submitted.get("integration"), {key: submitted[key] for key in needed}


def current_candidate_id(connection, task, rows) -> str | None:
    return _candidate_selection(connection, task, rows)[0]


def advance_current_candidate(ctx: AutopilotContext) -> AutopilotOutcome:
    """人工和 Agent 提交后都按当前工作项选候选，避免拿历史 Run 的输出入队。"""
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        keep_candidate = read_declaration(uow.connection, task).workflow.keeps_candidate
        rows = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id, work_items.c.declaration_id == task["declaration_id"],
            work_items.c.required.is_(True),
            work_items.c.state != "cancelled",
        )).mappings().all()
        candidate_id, candidate_ids = _candidate_selection(uow.connection, task, rows)
        if not candidate_id and not candidate_ids:
            if len(rows) <= 1:
                return AutopilotOutcome("completed", "candidate_not_current")
            return AutopilotOutcome("waiting_external", "composition_sources_not_ready")
        for row in rows:
            if active_work_item_run(uow.connection, ctx.subject_id, row["work_item_id"], row["owner_session_id"]):
                return AutopilotOutcome("waiting_external", "waiting_other_work_items")
        if pending_workspace_operations(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_external", "workspace_operation_pending")
        latest = latest_composition(uow.connection, task) if not candidate_id else None

    if candidate_id:
        if keep_candidate:
            return AutopilotOutcome("waiting_user", "candidate_kept_for_review")
        return _enqueue_candidate(ctx, candidate_id)
    if latest and latest.state == "queued":
        return AutopilotOutcome("waiting_external", "composition_pending")
    if (latest and latest.state == "blocked" and latest.code in REWORKABLE_COMPOSITION_CODES
            and {src.key: src.candidate_id for src in latest.sources} == candidate_ids):
        return handle_composition_conflict(ctx, latest)

    request = ComposeCandidatesRequest(**_task_guard(task), candidate_ids=candidate_ids)
    composed = task_app(ctx).compose_candidates(
        ctx.actor, ctx.subject_id, request, idempotency_key="auto-compose-" + contract_digest(request)[7:],
    )
    if composed.status_code == 202:
        return AutopilotOutcome("waiting_external", "composition_queued")
    if composed.status_code == 200:
        with UnitOfWork(ctx.runtime.control_engine) as uow:
            latest = latest_composition(uow.connection, task)
        if latest and latest.state == "ready" and latest.candidate_id:
            if keep_candidate:
                return AutopilotOutcome("waiting_user", "candidate_kept_for_review")
            return _enqueue_candidate(ctx, latest.candidate_id)
    return AutopilotOutcome("failed", composed.body.code)


def handle_composition_conflict(ctx: AutopilotContext, latest) -> AutopilotOutcome:
    targets = composition_conflict_targets(latest)
    details = [
        f"组合操作：{latest.operation_id}，原因码：{latest.code}",
        f"冲突文件路径：{latest.conflict_path or '未指明'}",
        f"涉及开发分工：{', '.join(latest.conflict_owners) if latest.conflict_owners else '请核对分工边界'}",
    ]
    return trigger_auto_rework(
        ctx,
        trigger_id=latest.operation_id, failure=latest,
        reason_title="多工作项候选组合冲突",
        details=details,
        target_work_item_ids=targets,
    )


def handle_after_composition(ctx: AutopilotContext) -> AutopilotOutcome:
    if (
        ctx.trigger_kind != "composition_finished"
        or ctx.related_object_kind != "composition"
        or not ctx.related_object_id
    ):
        return AutopilotOutcome("failed", "autopilot_composition_key_unrecognized")
    operation_id = ctx.related_object_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        keep_candidate = read_declaration(uow.connection, task).workflow.keeps_candidate
        latest = latest_composition(uow.connection, task)
    if latest is None or latest.operation_id != operation_id:
        return AutopilotOutcome("completed", "composition_not_current")
    if latest.state == "ready" and latest.candidate_id:
        if keep_candidate:
            return AutopilotOutcome("waiting_user", "candidate_kept_for_review")
        return _enqueue_candidate(ctx, latest.candidate_id)
    if latest.state == "blocked" and latest.code in REWORKABLE_COMPOSITION_CODES:
        return handle_composition_conflict(ctx, latest)
    return AutopilotOutcome("failed", latest.code)


def resolve_project_actor_in_uow(uow: UnitOfWork, task: Mapping[str, Any], task_actor):
    decl_cmd_id = uow.connection.scalar(select(task_declarations.c.created_by_command_id).where(
        task_declarations.c.declaration_id == task["declaration_id"],
    ))
    candidates = [decl_cmd_id] if decl_cmd_id else []
    fallback_id = uow.connection.scalar(select(commands.c.command_id).where(
        commands.c.project_id == task["project_id"],
        commands.c.resource_kind == "project",
        commands.c.resource_id == task["project_id"],
        commands.c.caller_kind == task_actor.principal.kind,
        commands.c.subject_id == task_actor.principal.subject_id,
        commands.c.delegator_id == task_actor.principal.delegator_id,
        commands.c.status_code.between(200, 299),
    ).order_by(commands.c.created_at.desc()).limit(1))
    if fallback_id and fallback_id not in candidates:
        candidates.append(fallback_id)
    for cmd_id in candidates:
        try:
            proj_actor = actor_for_command(uow, cmd_id)
        except IdentityError:
            continue
        if (proj_actor.principal == task_actor.principal
                and proj_actor.source_scope.resource_kind == "project"
                and proj_actor.source_scope.project_id == task["project_id"]):
            return proj_actor
    return None


def dispose_or_start_final_check(ctx: AutopilotContext, entry: MergeQueueEntry) -> AutopilotOutcome:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    dispose_target: tuple[str, DisposeWorkspaceDevelopmentRequest, str] | None = None
    final_request: tuple[FinalCheckRequest, Any, str] | None = None
    skip_build_head: tuple[Mapping[str, Any], MergeQueueEntry] | None = None

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        if has_active_handoff(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_user", "workspace_handoff_active")
        head = queue_head(
            uow.connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
        )
        if (head is None or head.entry_id != entry.entry_id
                or head.attempt_id != entry.attempt_id or head.state != "awaiting_evidence"):
            return AutopilotOutcome("waiting_external", "merge_entry_not_head")

        open_envs = uow.connection.execute(select(dev_environments).where(
            dev_environments.c.task_id == ctx.subject_id,
            dev_environments.c.state != "disposed",
        ).order_by(dev_environments.c.environment_id)).mappings().all()

        if open_envs:
            has_unknown = uow.connection.scalar(select(dev_operations.c.operation_id).where(
                dev_operations.c.task_id == ctx.subject_id,
                dev_operations.c.operation_state == "unknown",
            ).limit(1)) is not None
            if has_unknown:
                return AutopilotOutcome("waiting_external", "workspace_development_operation_unknown")
            has_pending = uow.connection.scalar(select(dev_operations.c.operation_id).where(
                dev_operations.c.task_id == ctx.subject_id,
                dev_operations.c.operation_state == "pending",
            ).limit(1)) is not None
            if has_pending or pending_workspace_operations(uow.connection, ctx.subject_id):
                return AutopilotOutcome("waiting_external", "workspace_development_operation_pending")
            env = open_envs[0]
            dispose_req = DisposeWorkspaceDevelopmentRequest(
                expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_environment_revision=env["environment_revision"],
            )
            key = f"auto-dispose-{short_hash(env['environment_id'] + ':r' + str(env['environment_revision']))}"
            dispose_target = (env["environment_id"], dispose_req, key)
        elif read_declaration(uow.connection, task).workflow.skips_build:
            skip_build_head = (dict(task), head)
        else:
            existing = last_check(
                uow.connection,
                event_log.c.project_id == task["project_id"],
                event_log.c.payload["task_id"].astext == ctx.subject_id,
                event_log.c.payload["subject_id"].astext == head.attempt_id,
            )
            if existing is not None:
                return AutopilotOutcome("waiting_external", "final_check_already_started")
            project_actor = resolve_project_actor_in_uow(uow, task, ctx.actor)
            if project_actor is None:
                return AutopilotOutcome("waiting_user", "verification_product_source_required")
            final_request = (
                FinalCheckRequest(
                    expected_version=task["version"],
                    entry_id=head.entry_id,
                    attempt_id=head.attempt_id,
                ),
                project_actor,
                f"auto-final-check-{short_hash(head.attempt_id)}",
            )

    if dispose_target is not None:
        if runtime.engineering is None or getattr(runtime.engineering, "development", None) is None:
            return AutopilotOutcome("failed", "workspace_development_unavailable")
        env_id, dispose_req, key = dispose_target
        res = runtime.engineering.development.control(ctx.actor, env_id, dispose_req, key)
        if res.status_code == 202:
            return AutopilotOutcome("waiting_external", "dev_env_dispose_queued")
        return AutopilotOutcome("failed", res.body.code)

    if skip_build_head is not None:
        skip_task, head = skip_build_head
        with UnitOfWork(runtime.engine) as uow:
            record_code_merge_check_in_uow(uow, skip_task, head)
        return trigger_auto_merge_after_final_check(ctx, head, skip_build=True)

    assert final_request is not None
    req, project_actor, key = final_request
    check_runtime = SimpleNamespace(
        pools=BusinessPools(runtime.engine, runtime.control_engine),
        client=runtime.client,
    )
    start_check(check_runtime, ctx.actor, ctx.subject_id, req, key, project_actor=project_actor)
    return AutopilotOutcome("waiting_external", "final_check_queued")


def handle_merge_conflict_for_entry(ctx: AutopilotContext, entry: MergeQueueEntry) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        attempt = read_attempt(uow.connection, entry.attempt_id)
        targets = merge_conflict_targets(uow.connection, task, entry, attempt)
    if attempt is None:
        return AutopilotOutcome("failed", "integration_attempt_not_found")
    paths = attempt.conflict_paths
    truncated = "（已截断）" if attempt.conflict_paths_truncated else ""
    details = [
        f"合并尝试：{entry.attempt_id}，冲突原因：{attempt.reason_code or 'merge_conflict'}",
        f"冲突文件路径：{', '.join(paths) if paths else '未返回具体路径'}{truncated}",
    ]
    return trigger_auto_rework(
        ctx,
        trigger_id=entry.attempt_id, failure=attempt,
        reason_title="合并队列三方集成出现代码冲突",
        details=details,
        target_work_item_ids=targets,
        merge_entry=entry,
    )


def handle_after_merge_prepared(ctx: AutopilotContext) -> AutopilotOutcome:
    if (
        ctx.trigger_kind != "merge_prepared"
        or ctx.related_object_kind != "merge_attempt"
        or not ctx.related_object_id
    ):
        return AutopilotOutcome("failed", "autopilot_merge_key_unrecognized")
    attempt_id = ctx.related_object_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        entry = entry_for_attempt(uow.connection, attempt_id)
        if entry.task_id != ctx.subject_id or entry.attempt_id != attempt_id:
            return AutopilotOutcome("completed", "integration_attempt_not_current")

    if entry.state == "conflict":
        return handle_merge_conflict_for_entry(ctx, entry)
    if entry.state == "awaiting_evidence":
        return dispose_or_start_final_check(ctx, entry)
    return AutopilotOutcome("completed", "merge_entry_not_actionable")


def _task_head_awaiting_evidence(connection, task_id: str) -> MergeQueueEntry | None:
    rows = connection.scalars(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task_id,
        merge_queue.c.state == "awaiting_evidence",
    ).order_by(merge_queue.c.position.asc())).all()
    for raw in rows:
        entry = MergeQueueEntry.model_validate(raw)
        head = queue_head(
            connection, entry.project_id, entry.source.source_id, entry.source.target_branch,
        )
        if head is not None and head.entry_id == entry.entry_id:
            return entry
    return None


def handle_after_dev_env_disposed(ctx: AutopilotContext) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        head = _task_head_awaiting_evidence(uow.connection, ctx.subject_id)
    if head is None:
        return AutopilotOutcome("waiting_external", "merge_entry_not_head")
    return dispose_or_start_final_check(ctx, head)


def process_final_check_outcome(ctx: AutopilotContext, entry: MergeQueueEntry, check) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        skips_build = read_declaration(uow.connection, task).workflow.skips_build
        report: VerificationReport | None = None
        if check.report_id:
            payload = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.event_id == check.report_id,
                event_log.c.event_type == "verification.reported",
            ))
            if payload is not None:
                report = VerificationReport.model_validate(payload)
        if check.state == "failed":
            targets = final_check_failure_targets(uow.connection, task, entry, report, check)
            details = final_check_failure_details(uow.connection, entry, report, check)

    reason = check.reason_code or ""
    if check.state == "unknown" or reason.endswith(_UNKNOWN_SUFFIXES):
        return AutopilotOutcome("waiting_external", reason or "verification_result_unknown")
    if check.state == "succeeded":
        if check.report_id and report is not None:
            return trigger_auto_merge_after_final_check(ctx, entry, check.report_id)
        if entry.acceptance_mode == "none" and check.build_operation_id:
            return trigger_auto_merge_after_final_check(
                ctx, entry, None, build_operation_id=check.build_operation_id,
            )
        if entry.acceptance_mode == "none" and not check.build_operation_id and skips_build:
            return trigger_auto_merge_after_final_check(ctx, entry, skip_build=True)
        return AutopilotOutcome("failed", "verification_report_missing")
    if check.state != "failed":
        return AutopilotOutcome("waiting_external", "final_check_not_finished")

    if check.report_id is not None:
        if report is None or report.evidence.result in {"unknown", "not_run"}:
            return AutopilotOutcome("waiting_external", "verification_result_unknown")
        if report.evidence.result != "failed":
            return AutopilotOutcome("failed", reason or "verification_failed")
        title = "正式验收未通过"
    elif reason == "final_build_failed":
        title = "正式验收前镜像构建失败"
        details = [
            f"构建操作：{check.build_operation_id or check.command_id}（合并尝试 {check.request.attempt_id}）",
            "镜像构建失败，请检查代码语法、依赖和构建配置后修复并重新提交候选。",
            *details,
        ]
    elif _is_reworkable_prebuild_failure(reason):
        title, guidance = _prebuild_rework_details(reason, check)
        details = [*guidance, *details]
    else:
        return AutopilotOutcome("failed", reason or "verification_failed")
    return trigger_auto_rework(
        ctx, trigger_id=check.command_id, failure=check, report=report, merge_entry=entry,
        reason_title=title, details=details, target_work_item_ids=targets,
        delivery_config=not check.report_id and reason != "final_build_failed",
    )


def handle_after_final_check(ctx: AutopilotContext) -> AutopilotOutcome:
    if (
        ctx.trigger_kind != "final_check_finished"
        or ctx.related_object_kind != "product_check"
        or not ctx.related_object_id
    ):
        return AutopilotOutcome("failed", "autopilot_check_key_unrecognized")
    check_command_id = ctx.related_object_id
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        check = last_check(uow.connection, event_log.c.command_id == check_command_id)
        if check is None or check.task_id != ctx.subject_id or not isinstance(check.request, FinalCheckRequest):
            return AutopilotOutcome("failed", "final_check_not_found")
        entry = read_entry(uow.connection, check.request.entry_id)
        if entry.attempt_id != check.request.attempt_id or entry.state != "awaiting_evidence":
            return AutopilotOutcome("completed", "integration_attempt_not_current")
    return process_final_check_outcome(ctx, entry, check)


def enqueue_after_dev_env_disposed_in_uow(uow: UnitOfWork, client, operation_id: str, observation) -> str | None:
    """When a workspace dev env is confirmed disposed and the task is merge head, enqueue autopilot."""
    require_transaction(uow.connection)
    if client is None or getattr(observation, "state", None) != "disposed":
        return None
    row = uow.connection.execute(select(
        dev_operations.c.action, dev_operations.c.task_id, dev_operations.c.project_id,
        dev_operations.c.command_id,
    ).where(dev_operations.c.operation_id == operation_id)).mappings().one_or_none()
    if row is None or row["action"] != "dispose":
        return None
    task = uow.connection.execute(select(tasks).where(
        tasks.c.task_id == row["task_id"], tasks.c.deleted_at.is_(None),
    )).mappings().one_or_none()
    if (task is None or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None
            or task["input_status"] != "valid"):
        return None
    head = _task_head_awaiting_evidence(uow.connection, task["task_id"])
    if head is None:
        return None
    return enqueue_autopilot(
        uow,
        client,
        "task.after_dev_env_disposed",
        task["task_id"],
        row["command_id"],
        f"auto-dev-disposed-{operation_id}",
        trigger_kind="dev_env_disposed",
        related_object_kind="dev_environment_operation",
        related_object_id=operation_id,
    )


def register_integration_autopilot_handlers() -> None:
    register_autopilot_handler("task.after_composition", handle_after_composition, admit_task)
    register_autopilot_handler("task.after_merge_prepared", handle_after_merge_prepared, admit_task)
    register_autopilot_handler("task.after_dev_env_disposed", handle_after_dev_env_disposed, admit_task)
    register_autopilot_handler("task.after_final_check", handle_after_final_check, admit_task)
    register_autopilot_handler("task.after_merge_applied", handle_after_merge_applied, admit_task)
    register_autopilot_handler("task.after_human_test", handle_after_human_test, admit_task)
