"""源码交付推进、构建触发与发布请求准备。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
import hashlib
from typing import Any, Literal

from sqlalchemy import select

from database.json_access import json_text
from database.uow import UnitOfWork
from modules.builds import definition as build_definition
from modules.builds.commands import accept_build
from modules.builds.queries import build_view, find_reusable_build, read_build_intent
from modules.builds.tables import build_runs
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks
from modules.delivery.autopilot import enqueue_delivery_advance
from modules.common.outcomes import make_bounded_dedupe_key
from modules.delivery.deployment_tables import (
    delivery_targets as delivery_targets_table,
    environment_bindings,
)
from modules.execution import engineering_registry
from modules.orchestration.integration_handlers import resolve_project_actor_in_uow
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    latest_merged_build_entry,
    require_merged_build,
    require_merged_report,
    task_acceptance_mode,
)
from modules.integration.validity import require_verified_report, selected_verification
from modules.projects.deliveries import update_project_delivery_in_uow
from modules.projects.tables import project_deliveries, projects
from modules.releases.commands import create_release
from modules.releases.requests import enqueue_delivery_advance_in_uow, read_delivery_start_options
from modules.releases.source_verifications import (
    accept_source_verification,
    latest_source_verification_for_delivery,
)
from modules.releases.tables import releases, source_acceptances
from modules.releases.validation import accept_release_validation, latest_release_validation_for_build
from modules.releases.validity import check_release_validity
from modules.repositories.revisions import read_source_revision
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext
from modules.common.outcomes import AutopilotOutcome
from modules.workflow.engineering_enqueuers import (
    build_enqueuer,
    engineering_enqueuer,
    source_verification_enqueuer,
)
from modules.common.git_objects import GitObjectStore
from packages.contracts.deployments.records import EnvironmentBinding, TargetRegistration
from packages.contracts.deployments.requests import CreateReleaseRequest
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.releases.build_records import (
    BuildFixedInputs,
    BuildSourceSpec,
    build_digest,
    compute_variant_digest,
)
from packages.contracts.releases.build_requests import BuildPlatform, RequestBuildRequest
from packages.contracts.releases.source_verifications import StartSourceVerificationRequest
from packages.contracts.releases.validations import ReleaseValidationRecord, StartReleaseValidationRequest


@dataclass(frozen=True, slots=True)
class _SourceDeliveryInputs:
    resolved_source: Any
    platform: BuildPlatform
    build_args: dict[str, str]
    preferred_acceptance_id: str | None
    recorded_build_op: str | None
    project_rev: int
    stop_after: Literal["deploy", "release"] = "deploy"
    auto_run_acceptance: bool = True
    policy_acceptance: str = "project"


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _task_completed_and_current(task, ctx: AutopilotContext) -> bool:
    if task is None or task["deleted_at"] is not None:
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
        merge_queue.c.task_id == task["task_id"], merge_queue.c.state == "merged",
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


def _resolve_completed_release_subject(connection, task) -> tuple[str, str | None] | None:
    """返回 (build_operation_id, report_id)；无验收模式时 report_id 为 None。"""
    view = _resolve_completed_merged_report(connection, task)
    if view is not None:
        return view.report.build_operation_id, view.report.report_id
    if task_acceptance_mode(connection, task) != "none":
        return None
    entry = latest_merged_build_entry(connection, task["task_id"])
    if entry is None or entry.build_operation_id is None:
        return None
    try:
        require_merged_build(connection, task, entry.build_operation_id)
    except TaskBoundaryError:
        return None
    return entry.build_operation_id, None


def _invoke_accept_release_validation(
    runtime, actor, project_id: str, request: StartReleaseValidationRequest, *, idempotency_key: str,
):
    """按发布模块暴露的统一受理函数入队发布验证。"""
    enqueue = engineering_enqueuer(runtime.client, "release_check")
    with UnitOfWork(runtime.engine) as uow:
        return accept_release_validation(
            uow, actor, project_id, request, idempotency_key=idempotency_key, enqueue_operation=enqueue,
        )


def _invoke_create_release(
    runtime,
    actor,
    project_id: str,
    request: CreateReleaseRequest,
    *,
    idempotency_key: str,
    skip_prepare_deployments: bool = False,
) -> tuple[bool, str | None, str]:
    """调用发布模块统一的 create_release，并在同一事务中按需入队后续环境部署准备。"""
    def _enqueue_prepare(
        inner_uow, *, project_id: str, release_id: str, delivery_id: str | None,
        source_command_id: str, permission_revision: int,
    ):
        if runtime.client is None or skip_prepare_deployments:
            return None
        subject_kind = "delivery" if delivery_id is not None else "release"
        subject_id = delivery_id if delivery_id is not None else release_id
        dedupe_target = delivery_id or release_id
        return enqueue_delivery_advance_in_uow(
            inner_uow, runtime.client, project_id=project_id, delivery_id=dedupe_target,
            source_command_id=source_command_id, permission_revision=permission_revision,
            action="release.prepare_deployments",
            dedupe_key=make_bounded_dedupe_key("auto-prepare-deployments", dedupe_target),
            subject_kind=subject_kind, subject_id=subject_id, trigger_kind="release_created",
            related_object_kind="release", related_object_id=release_id,
        )

    with UnitOfWork(runtime.engine) as uow:
        res = create_release(
            uow, actor, project_id, request, idempotency_key=idempotency_key,
            enqueue_prepare=(
                _enqueue_prepare if runtime.client is not None and not skip_prepare_deployments else None
            ),
        )
        ok = res.body.outcome == "created" or res.status_code in (200, 201)
        return ok, res.body.object_id, res.body.code


def _find_valid_release_for_build(connection, project_id: str, build_operation_id: str) -> str | None:
    rows = connection.scalars(
        select(releases.c.release_id)
        .where(
            releases.c.project_id == project_id,
            releases.c.build_operation_id == build_operation_id,
            releases.c.revoked_at.is_(None),
        )
        .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
        .limit(8)
    ).all()
    for release_id in rows:
        if check_release_validity(connection, project_id, release_id).valid:
            return release_id
    return None


def _target_platform_for_bindings(connection, project_id: str, binding_ids: list[str]) -> BuildPlatform:
    if not binding_ids:
        return "linux/amd64"
    binding_json = connection.scalar(select(environment_bindings.c.value_json).where(
        environment_bindings.c.project_id == project_id, environment_bindings.c.binding_id == binding_ids[0],
    ))
    if binding_json is None:
        return "linux/amd64"
    binding = EnvironmentBinding.model_validate(binding_json)
    reg_json = connection.scalar(select(delivery_targets_table.c.registration_json).where(
        delivery_targets_table.c.project_id == project_id, delivery_targets_table.c.target_id == binding.target_id,
    ))
    return TargetRegistration.model_validate(reg_json).platform if reg_json is not None else "linux/amd64"


def _build_definition_for_source(registration, resolved_source, *, platform: BuildPlatform, build_args: dict[str, str]):
    rev = resolved_source.record
    with (
        engineering_registry.EngineeringRegistry(registration).admit(0) as storage,
        closing(GitObjectStore(storage.git_root)) as git,
    ):
        git.register_source(resolved_source.source)
        with git.open_revision(resolved_source.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
            files = {entry.path: read_file(entry) for entry in tree.files}
    return build_definition.definition_for_source_revision(files, platform=platform, build_args=build_args or None)


def handle_after_completed(ctx: AutopilotContext) -> AutopilotOutcome:
    """已合入开发任务进入 completed 后，复用已有构建或发起发布验证并推进 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(tasks.c.task_id == ctx.subject_id)).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_completed")
        delivery_row = uow.connection.execute(select(
            project_deliveries.c.delivery_id, project_deliveries.c.policy_json,
        ).where(project_deliveries.c.task_id == ctx.subject_id)).one_or_none()
        delivery_id = delivery_row.delivery_id if delivery_row is not None else None
        if delivery_row is not None and (delivery_row.policy_json or {}).get("release") == "manual":
            return AutopilotOutcome("completed", "development_only")
        resolved = _resolve_completed_release_subject(uow.connection, task)
        if resolved is None:
            return AutopilotOutcome("failed", "merged_verification_report_missing")
        build_operation_id, report_id = resolved
        if _find_valid_release_for_build(uow.connection, ctx.project_id, build_operation_id) is not None:
            return AutopilotOutcome("completed", "release_already_created")

        existing_val = latest_release_validation_for_build(uow.connection, ctx.project_id, build_operation_id)
        project_rev = uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == ctx.project_id))
        if project_rev is None:
            return AutopilotOutcome("failed", "project_not_found")
        project_actor = (
            ctx.actor if ctx.actor.source_scope.resource_kind == "project"
            else resolve_project_actor_in_uow(uow, task, ctx.actor)
        )
        if project_actor is None:
            return AutopilotOutcome("failed", "project_actor_unavailable")

    if existing_val is not None:
        if existing_val.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "release_validation_already_pending")
        if existing_val.state == "succeeded" and existing_val.revoked_at is None:
            ok, _, code = _invoke_create_release(
                runtime, project_actor, ctx.project_id,
                CreateReleaseRequest(validation_operation_id=existing_val.operation_id, delivery_id=delivery_id),
                idempotency_key=f"auto-release-{_short_hash(existing_val.operation_id)}",
            )
            return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)

    _invoke_accept_release_validation(
        runtime, project_actor, ctx.project_id,
        StartReleaseValidationRequest(
            build_operation_id=build_operation_id, source_kind="task_merge", report_id=report_id,
            expected_project_revision=project_rev, delivery_id=delivery_id,
        ),
        idempotency_key=f"auto-release-val-{_short_hash(f'{ctx.subject_id}:{build_operation_id}:{report_id or str()}')}",
    )
    return AutopilotOutcome("waiting_external", "release_validation_queued")


def _recorded_build_operation_for_delivery(connection, ctx: AutopilotContext, delivery_id: str) -> str | None:
    """优先从作业记录的关联对象字段读取构建操作 ID，未携带时回查 delivery.started 事件。"""
    if ctx.related_object_kind == "build_operation" and ctx.related_object_id:
        return ctx.related_object_id
    return connection.scalar(
        select(json_text(event_log.c.payload, "build_operation_id"))
        .where(
            event_log.c.project_id == ctx.project_id,
            event_log.c.aggregate_kind == "delivery",
            event_log.c.aggregate_id == delivery_id,
            event_log.c.event_type == "delivery.started",
        )
        .order_by(event_log.c.created_at.desc())
        .limit(1)
    )


def _load_source_delivery_inputs(
    runtime, ctx: AutopilotContext, delivery_id: str,
) -> tuple[_SourceDeliveryInputs | None, tuple[str, str | None] | None, AutopilotOutcome | None]:
    """读取源码交付记录与关联构建线索；若已绑定 Release 则按 stop_after 决定结束或交回环境推进。"""
    with UnitOfWork(runtime.control_engine) as uow:
        row = uow.connection.execute(select(project_deliveries).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.delivery_id == delivery_id,
        )).mappings().one_or_none()
        if row is None:
            return None, None, AutopilotOutcome("failed", "delivery_not_found")
        stop_after, auto_run_acceptance = read_delivery_start_options(
            uow.connection, ctx.project_id, delivery_id,
        )
        if row["release_id"] is not None:
            if stop_after == "release":
                return None, None, AutopilotOutcome("completed", "release_already_created")
            return None, (row["release_id"], row["task_id"]), None
        if row["source_revision_id"] is None:
            return None, None, AutopilotOutcome("failed", "delivery_source_revision_missing")
        resolved_source = read_source_revision(uow.connection, ctx.project_id, row["source_revision_id"])
        platform = _target_platform_for_bindings(uow.connection, ctx.project_id, list(row["binding_ids"] or []))
        policy = row["policy_json"] or {}
        project_rev = uow.connection.scalar(select(projects.c.revision).where(projects.c.project_id == ctx.project_id))
        if project_rev is None:
            return None, None, AutopilotOutcome("failed", "project_not_found")
        return _SourceDeliveryInputs(
            resolved_source=resolved_source,
            platform=platform,
            build_args=dict(policy.get("build_args") or {}),
            preferred_acceptance_id=policy.get("source_acceptance_id"),
            recorded_build_op=_recorded_build_operation_for_delivery(uow.connection, ctx, delivery_id),
            project_rev=project_rev,
            stop_after=stop_after,
            auto_run_acceptance=auto_run_acceptance,
            policy_acceptance=str(policy.get("acceptance") or "project"),
        ), None, None


def _check_recorded_source_build(
    runtime, ctx: AutopilotContext, source_revision_id: str, recorded_build_op: str | None,
) -> tuple[str | None, str | None, AutopilotOutcome | None]:
    if recorded_build_op is None:
        return None, None, None
    with UnitOfWork(runtime.control_engine) as uow:
        try:
            _, rec = read_build_intent(uow.connection, recorded_build_op)
            view = build_view(uow.connection, rec)
            if view.state in {"accepted", "running"}:
                return None, None, AutopilotOutcome("waiting_external", "build_already_pending")
            if view.state == "failed" and ctx.action == "delivery.after_build":
                return None, None, AutopilotOutcome("failed", "build_failed")
            if view.state == "succeeded" and rec.source_revision_id == source_revision_id:
                reusable = find_reusable_build(
                    uow.connection, ctx.project_id,
                    source_revision_id=source_revision_id, build_input_digest=rec.build_input_digest,
                )
                if reusable is not None:
                    return reusable.record.operation_id, rec.fixed_inputs.definition.acceptance.mode, None
        except TaskBoundaryError:
            pass
    return None, None, None


def _compute_source_build_inputs(
    runtime, inputs: _SourceDeliveryInputs,
) -> tuple[Any, str | None, str | None, AutopilotOutcome | None]:
    if runtime.engineering is None:
        return None, None, None, AutopilotOutcome("failed", "engineering_runtime_unavailable")
    rev = inputs.resolved_source.record
    definition = _build_definition_for_source(
        runtime.engineering.registry.registration, inputs.resolved_source,
        platform=inputs.platform, build_args=inputs.build_args,
    )
    effective_args = {**definition.build_args, **inputs.build_args}
    fixed_inputs = BuildFixedInputs(
        source_kind="source_revision",
        source=BuildSourceSpec(
            source_kind="source_revision", repository_id=rev.repository_id,
            source_revision_id=rev.source_revision_id, commit_sha=rev.commit_sha,
            subdirectory=rev.subdirectory, tree_id=rev.tree_id, file_manifest_digest=rev.file_manifest_digest,
        ),
        definition=definition,
        build_args=effective_args,
        variant_digest=compute_variant_digest(definition, effective_args),
        task_context=None,
    )
    return definition, build_digest(fixed_inputs), definition.acceptance.mode, None


def _resolve_or_enqueue_source_build_in_uow(
    uow, runtime, ctx: AutopilotContext, delivery_id: str,
    inputs: _SourceDeliveryInputs, definition, input_digest: str,
) -> tuple[str | None, AutopilotOutcome | None]:
    rev = inputs.resolved_source.record
    reusable = find_reusable_build(
        uow.connection, ctx.project_id, source_revision_id=rev.source_revision_id, build_input_digest=input_digest,
    )
    if reusable is not None:
        return reusable.record.operation_id, None
    pending_ops = uow.connection.scalars(select(build_runs.c.operation_id).where(
        build_runs.c.project_id == ctx.project_id,
        build_runs.c.source_revision_id == rev.source_revision_id,
        build_runs.c.build_input_digest == input_digest,
    ).order_by(build_runs.c.accepted_at.desc()).limit(8)).all()
    for op_id in pending_ops:
        _, rec = read_build_intent(uow.connection, op_id)
        if build_view(uow.connection, rec).state in {"accepted", "running"}:
            return None, AutopilotOutcome("waiting_external", "build_already_pending")
    build_res = accept_build(
        uow, ctx.actor, ctx.project_id,
        RequestBuildRequest(
            source_kind="source_revision", source_revision_id=rev.source_revision_id,
            definition=definition, build_args=inputs.build_args,
        ),
        idempotency_key=f"auto-delivery-build-{_short_hash(delivery_id + ':' + input_digest)}",
        enqueue_operation=build_enqueuer(runtime.client),
    )
    if build_res.body.outcome == "accepted":
        return None, AutopilotOutcome("waiting_external", "build_queued")
    return None, AutopilotOutcome("failed", build_res.body.code)


def _reuse_release_or_load_validation(
    runtime, ctx: AutopilotContext, delivery_id: str, inputs: _SourceDeliveryInputs,
    *, reusable_build_op: str | None, definition, input_digest: str | None, acceptance_mode: str | None,
) -> tuple[str | None, ReleaseValidationRecord | None, str | None, AutopilotOutcome | None]:
    """在主库事务内落实构建操作、复用有效 Release，或读取现有验证与验收记录。"""
    rev = inputs.resolved_source.record
    with UnitOfWork(runtime.engine) as uow:
        if reusable_build_op is None:
            assert definition is not None and input_digest is not None
            build_operation_id, build_outcome = _resolve_or_enqueue_source_build_in_uow(
                uow, runtime, ctx, delivery_id, inputs, definition, input_digest,
            )
            if build_outcome is not None or build_operation_id is None:
                return None, None, None, build_outcome
        else:
            build_operation_id = reusable_build_op

        existing_release = _find_valid_release_for_build(uow.connection, ctx.project_id, build_operation_id)
        if existing_release is not None:
            update_project_delivery_in_uow(
                uow.connection,
                delivery_id=delivery_id,
                project_id=ctx.project_id,
                only_when_release_unset=True,
                release_id=existing_release,
            )
            if inputs.stop_after == "release":
                return None, None, None, AutopilotOutcome("completed", "release_reused")
            if runtime.client is not None:
                dedupe_key = make_bounded_dedupe_key("auto-prepare-delivery", delivery_id, existing_release)
                enqueue_delivery_advance(
                    uow, runtime.client, action="release.prepare_deployments",
                    delivery_id=delivery_id, release_id=existing_release, project_id=ctx.project_id,
                    source_command_id=ctx.source_command_id, dedupe_key=dedupe_key,
                    trigger_kind="release_reused", related_object_kind="release", related_object_id=existing_release,
                )
            return None, None, None, AutopilotOutcome("ready", "release_reused")

        existing_val = latest_release_validation_for_build(uow.connection, ctx.project_id, build_operation_id)
        acceptance_needed = acceptance_mode != "none" or inputs.policy_acceptance == "required"
        acceptance_id = inputs.preferred_acceptance_id
        if acceptance_id is None and acceptance_needed:
            acceptance_id = uow.connection.scalar(
                select(source_acceptances.c.acceptance_id)
                .where(
                    source_acceptances.c.project_id == ctx.project_id,
                    source_acceptances.c.source_revision_id == rev.source_revision_id,
                    source_acceptances.c.build_operation_id == build_operation_id,
                    source_acceptances.c.status == "passed",
                    source_acceptances.c.revoked_at.is_(None),
                )
                .order_by(source_acceptances.c.created_at.desc())
                .limit(1)
            )
        return build_operation_id, existing_val, acceptance_id, None


def _ensure_auto_source_acceptance(
    runtime,
    ctx: AutopilotContext,
    delivery_id: str,
    inputs: _SourceDeliveryInputs,
    build_operation_id: str,
) -> tuple[str | None, AutopilotOutcome | None]:
    """当开启 auto_run_acceptance 时，自动发起或等待绑定当前交付的 acceptance 验证。"""
    rev = inputs.resolved_source.record
    with UnitOfWork(runtime.engine) as uow:
        latest = latest_source_verification_for_delivery(
            uow.connection,
            ctx.project_id,
            delivery_id,
            mode="acceptance",
            build_operation_id=build_operation_id,
        )
        if latest is not None:
            if latest.status in {"queued", "running"}:
                return None, AutopilotOutcome("waiting_external", "source_verification_already_pending")
            if latest.status == "failed":
                return None, AutopilotOutcome("failed", latest.error_code or "source_verification_failed")
            if latest.status == "succeeded" and latest.acceptance_id is not None:
                return latest.acceptance_id, None

        enqueue = source_verification_enqueuer(runtime.client) if runtime.client is not None else None
        accept_source_verification(
            uow,
            ctx.actor,
            ctx.project_id,
            StartSourceVerificationRequest(
                source_revision_id=rev.source_revision_id,
                mode="acceptance",
                build_args=inputs.build_args,
            ),
            idempotency_key=f"auto-delivery-srcver-{_short_hash(delivery_id + ':' + build_operation_id)}",
            enqueue_operation=enqueue,
            delivery_id=delivery_id,
            build_operation_id=build_operation_id,
        )
        return None, AutopilotOutcome("waiting_external", "source_verification_queued")


def advance_delivery_source(
    ctx: AutopilotContext, *, prepare_deployments: Callable[..., AutopilotOutcome],
) -> AutopilotOutcome:
    """直接源码提交交付推进：复用或发起构建 -> 自动验收 -> 发布验证 -> 创建 Release -> 按需部署。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    delivery_id = ctx.subject_id

    inputs, ready_release, early_outcome = _load_source_delivery_inputs(runtime, ctx, delivery_id)
    if early_outcome is not None:
        return early_outcome
    if ready_release is not None:
        return prepare_deployments(ctx, release_id=ready_release[0], delivery_id=delivery_id, task_id=ready_release[1])
    assert inputs is not None

    reusable_build_op, acceptance_mode, recorded_outcome = _check_recorded_source_build(
        runtime, ctx, inputs.resolved_source.record.source_revision_id, inputs.recorded_build_op,
    )
    if recorded_outcome is not None:
        return recorded_outcome

    definition = input_digest = None
    if reusable_build_op is None:
        definition, input_digest, acceptance_mode, def_outcome = _compute_source_build_inputs(runtime, inputs)
        if def_outcome is not None:
            return def_outcome

    build_operation_id, existing_val, acceptance_id, build_outcome = _reuse_release_or_load_validation(
        runtime, ctx, delivery_id, inputs,
        reusable_build_op=reusable_build_op, definition=definition,
        input_digest=input_digest, acceptance_mode=acceptance_mode,
    )
    if build_outcome is not None:
        return build_outcome
    assert build_operation_id is not None

    is_release_only = inputs.stop_after == "release"
    if existing_val is not None:
        if existing_val.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "release_validation_already_pending")
        if existing_val.state == "succeeded" and existing_val.revoked_at is None:
            ok, _, code = _invoke_create_release(
                runtime, ctx.actor, ctx.project_id,
                CreateReleaseRequest(validation_operation_id=existing_val.operation_id, delivery_id=delivery_id),
                idempotency_key=f"auto-release-{_short_hash(existing_val.operation_id)}",
                skip_prepare_deployments=is_release_only,
            )
            if not ok:
                return AutopilotOutcome("failed", code)
            return AutopilotOutcome("completed" if is_release_only else "ready", "release_created")

    acceptance_needed = acceptance_mode != "none" or inputs.policy_acceptance == "required"
    if acceptance_needed and acceptance_id is None:
        if inputs.auto_run_acceptance:
            resolved_acc_id, auto_outcome = _ensure_auto_source_acceptance(
                runtime, ctx, delivery_id, inputs, build_operation_id,
            )
            if auto_outcome is not None:
                return auto_outcome
            acceptance_id = resolved_acc_id
        else:
            return AutopilotOutcome("waiting_user", "source_acceptance_required")

    _invoke_accept_release_validation(
        runtime, ctx.actor, ctx.project_id,
        StartReleaseValidationRequest(
            build_operation_id=build_operation_id, source_kind="source_revision",
            source_acceptance_id=acceptance_id, expected_project_revision=inputs.project_rev,
            delivery_id=delivery_id,
        ),
        idempotency_key=f"auto-release-val-{_short_hash(delivery_id + ':' + build_operation_id)}",
    )
    return AutopilotOutcome("waiting_external", "release_validation_queued")
