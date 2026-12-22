"""Domain autopilot handlers for Stage 2: auto release check, auto Release creation, and auto deployment prep."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from sqlalchemy import select

from database.connection import BusinessPools
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.delivery.deployment_application import execute_delivery
from modules.delivery.deployment_prepare import prepare_deployment
from modules.delivery.deployment_tables import environment_bindings, releases
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.integration.autopilot_handlers import _resolve_project_actor_in_uow
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import require_merged_report
from modules.integration.product_checks import last_check, start_check
from modules.integration.validity import require_verified_report, selected_verification
from modules.operations.restart_tables import restart_unconfirmed
from modules.projects.tables import projects
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from packages.contracts.p1.delivery_records import EnvironmentBinding
from packages.contracts.p1.deployment_prepare import PrepareDeploymentRequest
from packages.contracts.p2.merge_queue import MergeQueueEntry
from packages.contracts.p2.product_checks import ReleaseCheckRequest


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _task_completed_and_current(task, ctx: AutopilotContext) -> bool:
    if task is None or task["deleted_at"] is not None or task["is_internal"]:
        return False
    if task["state"] != "completed" or task["cancel_requested_at"] is not None:
        return False
    if ctx.expected_control_revision is not None and task["control_revision"] != ctx.expected_control_revision:
        return False
    return True


def _resolve_completed_merged_report(connection, task):
    view = selected_verification(connection, task)
    if view is not None and view.usable:
        try:
            require_merged_report(connection, task, view)
            return view
        except TaskBoundaryError:
            pass
    raw = connection.scalar(select(merge_queue.c.record_json).where(
        merge_queue.c.task_id == task["task_id"],
        merge_queue.c.state == "merged",
    ).order_by(merge_queue.c.position.desc()).limit(1))
    if raw is None:
        return None
    entry = MergeQueueEntry.model_validate(raw)
    if not entry.verification_report_id:
        return None
    try:
        view = require_verified_report(connection, task, entry.verification_report_id)
        require_merged_report(connection, task, view)
        return view
    except TaskBoundaryError:
        return None


def handle_after_completed(ctx: AutopilotContext) -> AutopilotOutcome:
    """Start release_check automatically when a merged task enters completed."""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_completed")
        view = _resolve_completed_merged_report(uow.connection, task)
        if view is None:
            return AutopilotOutcome("skipped", "merged_verification_report_missing")
        existing_release = uow.connection.scalar(select(releases.c.release_id).where(
            releases.c.project_id == ctx.project_id,
            releases.c.value_json["build_operation_id"].astext == view.report.build_operation_id,
        ).limit(1))
        if existing_release is not None:
            return AutopilotOutcome("skipped", "release_already_created")
        existing_check = last_check(
            uow.connection,
            event_log.c.project_id == ctx.project_id,
            event_log.c.payload["task_id"].astext == ctx.subject_id,
            event_log.c.payload["subject_id"].astext == view.report.report_id,
        )
        if existing_check is not None:
            if existing_check.state in {"queued", "running", "unknown"}:
                return AutopilotOutcome("skipped", "release_check_already_pending")
            if existing_check.state == "succeeded":
                return AutopilotOutcome("skipped", "release_check_already_succeeded")
        project_rev = uow.connection.scalar(select(projects.c.revision).where(
            projects.c.project_id == ctx.project_id,
        ))
        if project_rev is None:
            return AutopilotOutcome("skipped", "project_not_found")
        if ctx.actor.source_scope.resource_kind == "project":
            project_actor = ctx.actor
        else:
            project_actor = _resolve_project_actor_in_uow(uow, task, ctx.actor)
        if project_actor is None:
            return AutopilotOutcome("skipped", "project_actor_unavailable")
        request = ReleaseCheckRequest(
            expected_version=task["version"],
            report_id=view.report.report_id,
            resource_task_id=None,
            expected_project_revision=project_rev,
        )

    check_runtime = SimpleNamespace(
        pools=BusinessPools(runtime.engine, runtime.control_engine),
        client=runtime.client,
    )
    start_check(
        check_runtime, ctx.actor, ctx.subject_id, request,
        key=f"auto-release-check-{_short_hash(ctx.subject_id + ':' + request.report_id)}",
        project_actor=project_actor,
    )
    return AutopilotOutcome("succeeded", "release_check_queued")


def handle_after_release_check(ctx: AutopilotContext) -> AutopilotOutcome:
    """Create the immutable Release automatically after release_check succeeds."""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    if not ctx.dedupe_key.startswith("auto-after-release-check-"):
        return AutopilotOutcome("skipped", "autopilot_release_check_key_unrecognized")
    check_command_id = ctx.dedupe_key.removeprefix("auto-after-release-check-")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("skipped", "task_not_completed")
        check = last_check(uow.connection, event_log.c.command_id == check_command_id)
        if (check is None or check.task_id != ctx.subject_id
                or not isinstance(check.request, ReleaseCheckRequest)):
            return AutopilotOutcome("skipped", "release_check_not_found")
        if check.state != "succeeded" or check.release_request is None:
            return AutopilotOutcome("skipped", check.reason_code or "release_check_not_succeeded")
        release_request = check.release_request

    with UnitOfWork(runtime.engine) as uow:
        res = execute_delivery(
            uow, ctx.actor, ctx.project_id, release_request,
            idempotency_key=f"auto-release-{_short_hash(check_command_id)}",
            autopilot_client=runtime.client,
        )
    if res.status_code == 201 and res.body.outcome == "created":
        return AutopilotOutcome("succeeded", "release_created")
    return AutopilotOutcome("skipped", res.body.code)


def handle_release_prepare_deployments(ctx: AutopilotContext) -> AutopilotOutcome:
    """Prepare pending deployment plans + L3 readiness for online default target environments."""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    release_id = ctx.subject_id

    eligible_bindings: list[str] = []
    with UnitOfWork(runtime.control_engine) as uow:
        default_ids = uow.connection.scalar(select(projects.c.default_deployment_binding_ids).where(
            projects.c.project_id == ctx.project_id,
        ))
        rows = uow.connection.execute(select(environment_bindings).where(
            environment_bindings.c.project_id == ctx.project_id,
        ).order_by(environment_bindings.c.environment_id.asc())).mappings().all()
        rows_by_id = {row["binding_id"]: row for row in rows}
        if default_ids:
            ordered_rows = [rows_by_id[bid] for bid in default_ids if bid in rows_by_id]
        else:
            ordered_rows = list(rows)
        for row in ordered_rows:
            if row["active_operation_id"] is not None or row["release_id"] == release_id:
                continue
            binding = EnvironmentBinding.model_validate(row["value_json"])
            if (restart_unconfirmed(uow.connection, binding.binding_id)
                    or target_reconciliation_pending(uow.connection, binding.installation_id)):
                continue
            try:
                fresh_target(uow.connection, binding)
            except TaskBoundaryError:
                continue
            eligible_bindings.append(binding.binding_id)

    if not eligible_bindings:
        return AutopilotOutcome("skipped", "no_online_target_environments")

    planned_count = 0
    config_needed_count = 0
    last_rejected_code: str | None = None
    for binding_id in eligible_bindings:
        res = prepare_deployment(
            runtime.engine, runtime.control_engine, ctx.actor, ctx.project_id, binding_id,
            PrepareDeploymentRequest(release_id=release_id),
            idempotency_key=f"auto-prepare-plan-{_short_hash(release_id + ':' + binding_id)}",
        )
        if res.body.outcome == "planned":
            planned_count += 1
        elif res.body.outcome == "config_needed":
            config_needed_count += 1
        else:
            last_rejected_code = res.body.code

    if planned_count > 0:
        return AutopilotOutcome("succeeded", "deployment_plans_prepared")
    if config_needed_count > 0:
        return AutopilotOutcome("skipped", "deployment_configuration_required")
    return AutopilotOutcome("skipped", last_rejected_code or "deployment_prepare_skipped")


def register_delivery_autopilot_handlers() -> None:
    register_autopilot_handler("task.after_completed", handle_after_completed)
    register_autopilot_handler("task.after_release_check", handle_after_release_check)
    register_autopilot_handler("release.prepare_deployments", handle_release_prepare_deployments)
