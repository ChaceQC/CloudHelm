"""Domain autopilot handlers for Stage 1.3: compose, dev-env dispose, enqueue, final check, and auto-rework."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update

from database.commands import commands
from database.connection import BusinessPools
from database.uow import UnitOfWork, require_transaction
from modules.agent_runtime.autopilot_handlers import (
    _agent_starter, _has_open_wait, _task_app, register_candidate_ready_hook,
)
from modules.agent_runtime.registration import active_work_item_run
from modules.agent_runtime.tables import agent_sessions
from modules.collaboration.agent_start import start_work_item_run
from modules.collaboration.autopilot import admit_task, enqueue_autopilot, has_active_handoff, task_is_current
from modules.collaboration.tables import task_declarations, tasks, work_items
from modules.collaboration.work_dependencies import current_submissions, waiting_for
from modules.identity.actors import actor_for_command
from modules.identity.errors import IdentityError
from modules.integration.autopilot_completion import (
    handle_after_human_test, handle_after_merge_applied, trigger_auto_merge_after_final_check,
)
from modules.integration.autopilot_rework import (
    composition_conflict_targets, ensure_delivery_config_target, final_check_failure_targets,
    merge_app, merge_conflict_targets, short_hash, trigger_auto_rework,
)
from modules.integration.composition import latest_composition
from modules.integration.merge_records import entry_for_attempt, queue_head, read_attempt, read_entry
from modules.integration.merge_tables import merge_queue
from modules.integration.product_checks import last_check, start_check
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from modules.workspaces.development_tables import (
    workspace_development_environment_operations as dev_operations,
    workspace_development_environments as dev_environments,
)
from modules.workspaces.operations import pending_workspace_operations, read_workspace_row
from modules.workspaces.tables import workspace_candidates, workspaces
from packages.contracts.p1.workspace_development_requests import DisposeWorkspaceDevelopmentRequest
from packages.contracts.p2.composition import ComposeCandidatesRequest
from packages.contracts.p2.merge_queue import EnqueueMergeRequest, MergeQueueEntry
from packages.contracts.p2.product_checks import FinalCheckRequest
from packages.contracts.p2.verification import VerificationReport
from packages.contracts.p2.work_item_run import WorkItemRequirements

_UNKNOWN_SUFFIXES = ("_unknown", "_unconfirmed", "_reconciliation_required", "_requires_reconciliation")
_REWORKABLE_COMPOSITION_CODES = frozenset({"candidate_file_conflict", "candidate_path_not_allowed"})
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


def _prebuild_rework_details(reason: str, check, added_globs: tuple[str, ...]) -> tuple[str, list[str]]:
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
    if added_globs:
        details.append(
            f"平台已自动为当前工作项追加以下可写文件路径：{', '.join(added_globs)}。"
        )
    details.extend([
        "CloudHelm 合并前构建要求仓库根目录具备有效的 cloudhelm.project.json（schema_revision 为 p2-project-descriptor-r2）、compose.yaml 和对应 Dockerfile。",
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


def _enqueue_candidate(ctx: AutopilotContext, candidate_id: str, *, key_source: str) -> AutopilotOutcome:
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
        request = EnqueueMergeRequest(
            expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            candidate_id=candidate_id,
        )
    merge_app(ctx).enqueue(
        ctx.actor, ctx.subject_id, request,
        idempotency_key=f"auto-enqueue-{short_hash(key_source)}",
    )
    return AutopilotOutcome("waiting_external", "merge_enqueued")


def _refresh_stale_submitted_dependents(
    ctx: AutopilotContext, run_id: str, items_by_key: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
    submitted: Mapping[str, str],
) -> AutopilotOutcome | None:
    stale: list[tuple[str, str, int, dict[str, str], WorkItemRequirements]] = []
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        for key, (row, req) in sorted(items_by_key.items()):
            assignment = req.assignment
            if key == "integration" or assignment is None or not assignment.depends_on:
                continue
            if row["state"] != "submitted" or not waiting_for(req, submitted):
                continue
            if not all(dep in submitted for dep in assignment.depends_on):
                continue
            session_id = row["owner_session_id"]
            if not session_id or active_work_item_run(uow.connection, ctx.subject_id, row["work_item_id"], session_id):
                continue
            if _has_open_wait(uow.connection, ctx.subject_id, row["work_item_id"]):
                continue
            session = uow.connection.execute(select(
                agent_sessions.c.state, agent_sessions.c.version, agent_sessions.c.deleted_at,
            ).where(agent_sessions.c.session_id == session_id)).mappings().one_or_none()
            if session is None or session["deleted_at"] is not None or session["state"] not in {"idle", "paused"}:
                continue
            refreshed = {dep: submitted[dep] for dep in assignment.depends_on}
            stale.append((row["work_item_id"], session_id, int(session["version"]), refreshed, req))
    if not stale:
        return None
    with UnitOfWork(ctx.runtime.engine) as uow:
        locked_task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        ).with_for_update()).mappings().one_or_none()
        if not task_is_current(locked_task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        for item_id, _, _, refreshed, req in stale:
            updated = req.model_copy(update={"dependency_candidates": refreshed})
            uow.connection.execute(update(work_items).where(
                work_items.c.work_item_id == item_id, work_items.c.state == "submitted",
            ).values(
                revision=work_items.c.revision + 1, state="ready", blocked_reason=None,
                run_requirements_json=updated.model_dump(mode="json"),
            ))
    starter = _agent_starter(ctx)
    queued = False
    for item_id, session_id, session_version, refreshed, _ in stale:
        deps_text = ", ".join(f"{k}={v}" for k, v in sorted(refreshed.items()))
        msg = (
            f"【上游候选已更新】依赖工作项已提交新候选（{deps_text}）。"
            "请查看最新上游差异，核对当前工作区是否需要同步适配并重新提交有效候选版本。"
        )
        outcome = start_work_item_run(
            ctx, starter, item_id, role="developer",
            session_id=session_id, expected_session_version=session_version,
            idempotency_key=f"auto-dep-refresh-{short_hash(run_id + ':' + item_id)}",
            human_message=msg, queued_code="dependent_rework_queued",
        )
        if outcome.state in {"waiting_user", "failed"}:
            return outcome
        queued |= outcome.reason_code == "dependent_rework_queued"
    return AutopilotOutcome("waiting_external", "dependent_rework_queued") if queued else outcome


def _handle_multi_candidate_ready(
    ctx: AutopilotContext, run_id: str, task: Mapping[str, Any],
    items_by_key: Mapping[str, tuple[Mapping[str, Any], WorkItemRequirements]],
) -> AutopilotOutcome:
    _, integration_req = items_by_key["integration"]
    submitted = current_submissions(req for _, req in items_by_key.values())
    refreshed = _refresh_stale_submitted_dependents(ctx, run_id, items_by_key, submitted)
    if refreshed is not None:
        return refreshed
    needed = integration_req.assignment.depends_on
    if not needed or not all(key in submitted for key in needed):
        return AutopilotOutcome("waiting_external", "composition_sources_not_ready")

    candidate_ids = {key: submitted[key] for key in needed}
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        fresh_task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(fresh_task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        for key in needed:
            row, _ = items_by_key[key]
            if row["state"] not in {"submitted", "accepted"}:
                return AutopilotOutcome("waiting_external", "composition_sources_not_ready")
            if active_work_item_run(uow.connection, ctx.subject_id, row["work_item_id"], row["owner_session_id"]):
                return AutopilotOutcome("waiting_external", "waiting_other_work_items")
        if pending_workspace_operations(uow.connection, ctx.subject_id):
            return AutopilotOutcome("waiting_external", "workspace_operation_pending")
        latest = latest_composition(uow.connection, fresh_task)
        if latest is not None and latest.state == "queued":
            return AutopilotOutcome("waiting_external", "composition_pending")
        if (latest is not None and latest.state == "ready" and latest.candidate_id
                and {src.key: src.candidate_id for src in latest.sources} == candidate_ids
                and integration_req.submitted_candidate_id == latest.candidate_id):
            ready_candidate = latest.candidate_id
            ready_op = latest.operation_id
        else:
            ready_candidate, ready_op = None, None
            request = ComposeCandidatesRequest(
                expected_version=fresh_task["version"],
                expected_control_revision=fresh_task["control_revision"],
                expected_input_validity_revision=fresh_task["input_validity_revision"],
                candidate_ids=candidate_ids,
            )

    if ready_candidate is not None:
        return _enqueue_candidate(ctx, ready_candidate, key_source=ready_op)

    compose_sig = "|".join([
        ctx.subject_id, str(task["control_revision"]), str(task["input_validity_revision"]),
        *(f"{k}:{candidate_ids[k]}" for k in sorted(candidate_ids)),
    ])
    composed = _task_app(ctx).compose_candidates(
        ctx.actor, ctx.subject_id, request,
        idempotency_key=f"auto-compose-{short_hash(compose_sig)}",
    )
    if composed.status_code == 202:
        return AutopilotOutcome("waiting_external", "composition_queued")
    if composed.status_code == 200:
        with UnitOfWork(ctx.runtime.control_engine) as uow:
            cur_task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one()
            latest = latest_composition(uow.connection, cur_task)
        if latest is not None and latest.state == "ready" and latest.candidate_id:
            return _enqueue_candidate(ctx, latest.candidate_id, key_source=latest.operation_id)
    return AutopilotOutcome("failed", composed.body.code)


def handle_candidate_ready(
    ctx: AutopilotContext, run_id: str, run_row: Mapping[str, Any],
) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        rows = uow.connection.execute(select(work_items).where(
            work_items.c.task_id == ctx.subject_id,
            work_items.c.declaration_id == task["declaration_id"],
            work_items.c.state != "cancelled",
        )).mappings().all()
        items_by_key: dict[str, tuple[Mapping[str, Any], WorkItemRequirements]] = {}
        for row in rows:
            req = WorkItemRequirements.model_validate(row["run_requirements_json"])
            if req.assignment and req.assignment.transferred_to is None:
                items_by_key[req.assignment.key] = (row, req)
        if "integration" in items_by_key:
            multi = True
            candidate_id = None
        else:
            multi = False
            result_json = run_row["result_json"] if isinstance(run_row["result_json"], dict) else {}
            handoff = result_json.get("handoff") if isinstance(result_json.get("handoff"), dict) else {}
            cand = handoff.get("candidate") if isinstance(handoff.get("candidate"), dict) else {}
            candidate_id = cand.get("candidate_id") if isinstance(cand.get("candidate_id"), str) else None
            if candidate_id is None:
                candidate_id = uow.connection.scalar(
                    select(workspace_candidates.c.candidate_id)
                    .join(workspaces, workspaces.c.workspace_id == workspace_candidates.c.workspace_id)
                    .where(
                        workspace_candidates.c.task_id == ctx.subject_id,
                        workspace_candidates.c.workspace_revision == workspaces.c.workspace_revision,
                        workspace_candidates.c.write_generation == workspaces.c.write_generation,
                    )
                    .order_by(workspace_candidates.c.created_at.desc(), workspace_candidates.c.candidate_id.desc())
                    .limit(1)
                )

    if multi:
        return _handle_multi_candidate_ready(ctx, run_id, task, items_by_key)
    if not candidate_id:
        return AutopilotOutcome("failed", "candidate_not_found")
    return _enqueue_candidate(ctx, candidate_id, key_source=candidate_id)


def handle_composition_conflict(ctx: AutopilotContext, latest) -> AutopilotOutcome:
    targets = composition_conflict_targets(latest)
    details = [
        f"组合操作：{latest.operation_id}，原因码：{latest.code}",
        f"冲突文件路径：{latest.conflict_path or '未指明'}",
        f"涉及开发分工：{', '.join(latest.conflict_owners) if latest.conflict_owners else '请核对分工边界'}",
    ]
    return trigger_auto_rework(
        ctx,
        trigger_id=latest.operation_id,
        reason_title="多工作项候选组合冲突",
        details=details,
        target_work_item_ids=targets,
    )


def handle_after_composition(ctx: AutopilotContext) -> AutopilotOutcome:
    if not ctx.dedupe_key.startswith("auto-after-compose-"):
        return AutopilotOutcome("failed", "autopilot_composition_key_unrecognized")
    operation_id = ctx.dedupe_key.removeprefix("auto-after-compose-")
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        latest = latest_composition(uow.connection, task)
    if latest is None or latest.operation_id != operation_id:
        return AutopilotOutcome("completed", "composition_not_current")
    if latest.state == "ready" and latest.candidate_id:
        return _enqueue_candidate(ctx, latest.candidate_id, key_source=latest.operation_id)
    if latest.state == "blocked" and latest.code in _REWORKABLE_COMPOSITION_CODES:
        return handle_composition_conflict(ctx, latest)
    return AutopilotOutcome("failed", latest.code)


def _resolve_project_actor_in_uow(uow: UnitOfWork, task: Mapping[str, Any], task_actor):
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


def _dispose_or_start_final_check(ctx: AutopilotContext, entry: MergeQueueEntry) -> AutopilotOutcome:
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    dispose_target: tuple[str, DisposeWorkspaceDevelopmentRequest, str] | None = None
    final_request: tuple[FinalCheckRequest, Any, str] | None = None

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
            ws = read_workspace_row(uow.connection, env["workspace_id"])
            dispose_req = DisposeWorkspaceDevelopmentRequest(
                expected_version=task["version"],
                expected_control_revision=task["control_revision"],
                expected_input_validity_revision=task["input_validity_revision"],
                input_set_ref=head.source_input_set_ref,
                expected_workspace_revision=ws["workspace_revision"],
                expected_write_generation=ws["write_generation"],
                expected_environment_revision=env["environment_revision"],
                expected_data_revision=env["data_revision"],
                expected_data_generation=env["data_generation"],
            )
            key = f"auto-dispose-{short_hash(env['environment_id'] + ':r' + str(env['environment_revision']))}"
            dispose_target = (env["environment_id"], dispose_req, key)
        else:
            existing = last_check(
                uow.connection,
                event_log.c.project_id == task["project_id"],
                event_log.c.payload["task_id"].astext == ctx.subject_id,
                event_log.c.payload["subject_id"].astext == head.attempt_id,
            )
            if existing is not None:
                return AutopilotOutcome("waiting_external", "final_check_already_started")
            project_actor = _resolve_project_actor_in_uow(uow, task, ctx.actor)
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
    paths = attempt.conflict_paths if attempt is not None else ()
    truncated = "（已截断）" if (attempt and attempt.conflict_paths_truncated) else ""
    details = [
        f"合并尝试：{entry.attempt_id}，冲突原因：{attempt.reason_code if attempt else 'merge_conflict'}",
        f"冲突文件路径：{', '.join(paths) if paths else '未返回具体路径'}{truncated}",
    ]
    return trigger_auto_rework(
        ctx,
        trigger_id=entry.attempt_id,
        reason_title="合并队列三方集成出现代码冲突",
        details=details,
        target_work_item_ids=targets,
        merge_entry=entry,
    )


def handle_after_merge_prepared(ctx: AutopilotContext) -> AutopilotOutcome:
    if not ctx.dedupe_key.startswith("auto-merge-prepared-"):
        return AutopilotOutcome("failed", "autopilot_merge_key_unrecognized")
    attempt_id = ctx.dedupe_key.removeprefix("auto-merge-prepared-")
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
        return _dispose_or_start_final_check(ctx, entry)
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
    return _dispose_or_start_final_check(ctx, head)


def process_final_check_outcome(ctx: AutopilotContext, entry: MergeQueueEntry, check) -> AutopilotOutcome:
    with UnitOfWork(ctx.runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not task_is_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_current")
        report: VerificationReport | None = None
        if check.report_id:
            payload = uow.connection.scalar(select(event_log.c.payload).where(
                event_log.c.event_id == check.report_id,
                event_log.c.event_type == "verification.reported",
            ))
            if payload is not None:
                report = VerificationReport.model_validate(payload)
        targets = final_check_failure_targets(uow.connection, task, entry, report, check)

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
        return AutopilotOutcome("failed", "verification_report_missing")
    if check.state != "failed":
        return AutopilotOutcome("waiting_external", "final_check_not_finished")

    if check.report_id is not None:
        if report is None or report.evidence.result in {"unknown", "not_run"}:
            return AutopilotOutcome("waiting_external", "verification_result_unknown")
        if report.evidence.result != "failed":
            return AutopilotOutcome("failed", reason or "verification_failed")
        details = [
            f"验收报告：{report.report_id}（合并尝试 {check.request.attempt_id}）",
            f"失败检查项：{', '.join(report.failed_check_ids) if report.failed_check_ids else '无'}",
        ]
        if report.missing_check_ids:
            details.append(f"缺失检查项：{', '.join(report.missing_check_ids)}")
        details.extend(phase.failure_detail for phase in report.phases if phase.failure_detail)
        if report.integrity_errors:
            details.append(f"完整性异常：{', '.join(report.integrity_errors)}")
        return trigger_auto_rework(
            ctx,
            trigger_id=check.command_id,
            reason_title="正式验收未通过",
            details=details,
            target_work_item_ids=targets,
            merge_entry=entry,
        )

    if reason == "final_build_failed":
        details = [
            f"构建操作：{check.build_operation_id or check.command_id}（合并尝试 {check.request.attempt_id}）",
            "镜像构建失败，请检查代码语法、依赖和构建配置后修复并重新提交候选。",
        ]
        return trigger_auto_rework(
            ctx,
            trigger_id=check.command_id,
            reason_title="正式验收前镜像构建失败",
            details=details,
            target_work_item_ids=targets,
            merge_entry=entry,
        )

    if _is_reworkable_prebuild_failure(reason):
        delivery_targets, added_globs = ensure_delivery_config_target(ctx, entry, reason_code=reason)
        title, details = _prebuild_rework_details(reason, check, added_globs)
        return trigger_auto_rework(
            ctx,
            trigger_id=check.command_id,
            reason_title=title,
            details=details,
            target_work_item_ids=delivery_targets or targets,
            merge_entry=entry,
        )
    return AutopilotOutcome("failed", reason or "verification_failed")


def handle_after_final_check(ctx: AutopilotContext) -> AutopilotOutcome:
    if not ctx.dedupe_key.startswith("auto-after-final-check-"):
        return AutopilotOutcome("failed", "autopilot_check_key_unrecognized")
    check_command_id = ctx.dedupe_key.removeprefix("auto-after-final-check-")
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
    if (task is None or task["is_internal"] or task["state"] != "active"
            or task["ordinary_progress_closed"] or task["cancel_requested_at"] is not None
            or task["input_status"] != "valid"):
        return None
    head = _task_head_awaiting_evidence(uow.connection, task["task_id"])
    if head is None:
        return None
    return enqueue_autopilot(
        uow, client, "task.after_dev_env_disposed",
        task["task_id"], row["command_id"], f"auto-dev-disposed-{operation_id}",
    )


def register_integration_autopilot_handlers() -> None:
    register_candidate_ready_hook(handle_candidate_ready)
    register_autopilot_handler("task.after_composition", handle_after_composition, admit_task)
    register_autopilot_handler("task.after_merge_prepared", handle_after_merge_prepared, admit_task)
    register_autopilot_handler("task.after_dev_env_disposed", handle_after_dev_env_disposed, admit_task)
    register_autopilot_handler("task.after_final_check", handle_after_final_check, admit_task)
    register_autopilot_handler("task.after_merge_applied", handle_after_merge_applied, admit_task)
    register_autopilot_handler("task.after_human_test", handle_after_human_test, admit_task)
