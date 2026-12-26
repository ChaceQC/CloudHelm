"""自动发布、独立源码交付推进、严格顺序逐环境部署准备与失败三路分流处理器。"""

from __future__ import annotations

from contextlib import closing
import hashlib
from importlib import import_module
from types import SimpleNamespace

from sqlalchemy import func, select, update

from database.uow import UnitOfWork
from modules.builds.commands import accept_build
from modules.builds.queries import build_view, find_reusable_build, read_build_intent
from modules.builds.tables import build_runs
from modules.collaboration.autopilot import admit_task
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.tables import tasks
from modules.delivery.autopilot import (
    admit_delivery,
    admit_release,
    enqueue_delivery_advance,
    make_bounded_dedupe_key,
)
from modules.delivery.cancel_application import cancellation_status
from modules.delivery.closeout_application import operation_closed
from modules.delivery.deployment_application import approve_prepared_plan
from modules.delivery.deployment_prepare import prepare_deployment
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import (
    delivery_targets as delivery_targets_table,
    deployment_approvals,
    deployment_plans,
    environment_bindings,
    environment_revisions,
)
from modules.delivery.remote_store import step_results
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.integration.autopilot_handlers import _resolve_project_actor_in_uow
from modules.integration.merge_tables import merge_queue
from modules.integration.merge_validity import (
    latest_merged_build_entry,
    require_merged_build,
    require_merged_report,
    task_acceptance_mode,
)
from modules.integration.validity import require_verified_report, selected_verification
from modules.maintenance.conflicts import environment_operation_conflict, maintenance_unconfirmed
from modules.operations.monitoring_activation import (
    latest_monitoring_observation,
    resolve_monitoring_policy,
)
from modules.projects.deliveries import delivery_targets
from modules.projects.tables import project_deliveries, projects
from modules.releases.commands import create_release
from modules.releases.requests import enqueue_delivery_advance_in_uow
from modules.releases.tables import release_validations, releases, source_acceptances
from modules.releases.validation import (
    accept_release_validation,
    latest_release_validation_for_build,
    latest_release_validation_for_delivery,
    read_release_validation,
)
from modules.releases.validity import check_release_validity
from modules.repositories.revisions import read_source_revision
from modules.sync.tables import event_log
from modules.workflow.autopilot import AutopilotContext, AutopilotOutcome, register_autopilot_handler
from modules.workflow.engineering_enqueuers import build_enqueuer, engineering_enqueuer
from modules.workspaces.git_objects import GitObjectStore
from packages.contracts.deployments.prepare import PrepareDeploymentRequest
from packages.contracts.deployments.records import EnvironmentBinding, TargetRegistration
from packages.contracts.deployments.requests import CreateDeploymentReworkRequest, CreateReleaseRequest
from packages.contracts.integration.merge_queue import MergeQueueEntry
from packages.contracts.releases.build_records import (
    BuildFixedInputs,
    BuildSourceSpec,
    build_digest,
    compute_variant_digest,
)
from packages.contracts.releases.build_requests import BuildPlatform, RequestBuildRequest
from packages.contracts.releases.validations import ReleaseValidationRecord, StartReleaseValidationRequest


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
            uow,
            actor,
            project_id,
            request,
            idempotency_key=idempotency_key,
            enqueue_operation=enqueue,
        )


def _invoke_create_release(
    runtime,
    actor,
    project_id: str,
    request: CreateReleaseRequest,
    *,
    idempotency_key: str,
) -> tuple[bool, str | None, str]:
    """调用发布模块统一的 create_release，并在同一事务中入队后续环境部署准备。"""
    def _enqueue_prepare(
        inner_uow,
        *,
        project_id: str,
        release_id: str,
        delivery_id: str | None,
        source_command_id: str,
        permission_revision: int,
    ):
        if runtime.client is None:
            return None
        subject_kind = "delivery" if delivery_id is not None else "release"
        subject_id = delivery_id if delivery_id is not None else release_id
        dedupe_target = delivery_id or release_id
        return enqueue_delivery_advance_in_uow(
            inner_uow,
            runtime.client,
            project_id=project_id,
            delivery_id=dedupe_target,
            source_command_id=source_command_id,
            permission_revision=permission_revision,
            action="release.prepare_deployments",
            dedupe_key=make_bounded_dedupe_key("auto-prepare-deployments", dedupe_target),
            subject_kind=subject_kind,
            subject_id=subject_id,
        )

    with UnitOfWork(runtime.engine) as uow:
        res = create_release(
            uow,
            actor,
            project_id,
            request,
            idempotency_key=idempotency_key,
            enqueue_prepare=_enqueue_prepare if runtime.client is not None else None,
        )
        ok = res.body.outcome == "created" or res.status_code in (200, 201)
        return ok, res.body.object_id, res.body.code


def _validation_row_to_record(row) -> ReleaseValidationRecord:
    data = dict(row["value_json"])
    data.update({
        "state": row["state"],
        "stage": row["stage"],
        "revoked_at": row["revoked_at"],
        "revoked_reason": row["revoked_reason"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
    })
    return ReleaseValidationRecord.model_validate(data)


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
        environment_bindings.c.project_id == project_id,
        environment_bindings.c.binding_id == binding_ids[0],
    ))
    if binding_json is None:
        return "linux/amd64"
    binding = EnvironmentBinding.model_validate(binding_json)
    reg_json = connection.scalar(select(delivery_targets_table.c.registration_json).where(
        delivery_targets_table.c.project_id == project_id,
        delivery_targets_table.c.target_id == binding.target_id,
    ))
    if reg_json is None:
        return "linux/amd64"
    return TargetRegistration.model_validate(reg_json).platform


def _build_definition_for_source(registration, resolved_source, *, platform: BuildPlatform, build_args: dict[str, str]):
    registry = import_module("services.dev-runner.engineering_registry")
    definition_mod = import_module("services.dev-runner.engineering_definition")
    rev = resolved_source.record
    with (
        registry.EngineeringRegistry(registration).admit(0) as storage,
        closing(GitObjectStore(storage.git_root)) as git,
    ):
        git.register_source(resolved_source.source)
        with git.open_revision(resolved_source.source, rev.source_revision_id, rev.commit_sha) as (tree, read_file):
            files = {entry.path: read_file(entry) for entry in tree.files}
    return definition_mod.definition_for_source_revision(
        files, platform=platform, build_args=build_args or None,
    )


def handle_after_completed(ctx: AutopilotContext) -> AutopilotOutcome:
    """已合入开发任务进入 completed 后，复用已有构建或发起发布验证并推进 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_completed")
        delivery_row = uow.connection.execute(select(
            project_deliveries.c.delivery_id,
            project_deliveries.c.policy_json,
        ).where(project_deliveries.c.task_id == ctx.subject_id)).one_or_none()
        delivery_id = delivery_row.delivery_id if delivery_row is not None else None
        release_policy = (delivery_row.policy_json or {}).get("release") if delivery_row is not None else None
        if release_policy == "manual":
            return AutopilotOutcome("completed", "development_only")
        resolved = _resolve_completed_release_subject(uow.connection, task)
        if resolved is None:
            return AutopilotOutcome("failed", "merged_verification_report_missing")
        build_operation_id, report_id = resolved
        existing_release = _find_valid_release_for_build(uow.connection, ctx.project_id, build_operation_id)
        if existing_release is not None:
            return AutopilotOutcome("completed", "release_already_created")

        existing_val = latest_release_validation_for_build(uow.connection, ctx.project_id, build_operation_id)
        project_rev = uow.connection.scalar(select(projects.c.revision).where(
            projects.c.project_id == ctx.project_id,
        ))
        if project_rev is None:
            return AutopilotOutcome("failed", "project_not_found")
        if ctx.actor.source_scope.resource_kind == "project":
            project_actor = ctx.actor
        else:
            project_actor = _resolve_project_actor_in_uow(uow, task, ctx.actor)
        if project_actor is None:
            return AutopilotOutcome("failed", "project_actor_unavailable")

    if existing_val is not None:
        if existing_val.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "release_validation_already_pending")
        if existing_val.state == "succeeded" and existing_val.revoked_at is None:
            ok, _, code = _invoke_create_release(
                runtime,
                project_actor,
                ctx.project_id,
                CreateReleaseRequest(validation_operation_id=existing_val.operation_id, delivery_id=delivery_id),
                idempotency_key=f"auto-release-{_short_hash(existing_val.operation_id)}",
            )
            return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)

    request = StartReleaseValidationRequest(
        build_operation_id=build_operation_id,
        source_kind="task_merge",
        report_id=report_id,
        expected_project_revision=project_rev,
        delivery_id=delivery_id,
    )
    _invoke_accept_release_validation(
        runtime,
        project_actor,
        ctx.project_id,
        request,
        idempotency_key=f"auto-release-val-{_short_hash(f'{ctx.subject_id}:{build_operation_id}:{report_id or str()}')}",
    )
    return AutopilotOutcome("waiting_external", "release_validation_queued")


def _recorded_build_operation_for_delivery(connection, ctx: AutopilotContext, delivery_id: str) -> str | None:
    """从 delivery.after_build 去重键或 delivery.started 事件还原本次交付关联的构建操作 ID。"""
    prefix = f"auto-after-build-{delivery_id}-"
    if ctx.dedupe_key.startswith(prefix):
        candidate = ctx.dedupe_key.removeprefix(prefix)
        if candidate:
            return candidate
    return connection.scalar(
        select(event_log.c.payload["build_operation_id"].astext)
        .where(
            event_log.c.project_id == ctx.project_id,
            event_log.c.aggregate_kind == "delivery",
            event_log.c.aggregate_id == delivery_id,
            event_log.c.event_type == "delivery.started",
        )
        .order_by(event_log.c.created_at.desc())
        .limit(1)
    )


def handle_delivery_advance_source(ctx: AutopilotContext) -> AutopilotOutcome:
    """直接源码提交（或已有 Release / 构建完成后唤醒）交付推进：复用或发起构建 -> 发布验证 -> 创建 Release -> 顺序部署。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    delivery_id = ctx.subject_id

    with UnitOfWork(runtime.control_engine) as uow:
        row = uow.connection.execute(select(project_deliveries).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.delivery_id == delivery_id,
        )).mappings().one_or_none()
        if row is None:
            return AutopilotOutcome("failed", "delivery_not_found")
        if row["release_id"] is not None:
            return _prepare_deployments_in_order(
                ctx, release_id=row["release_id"], delivery_id=delivery_id, task_id=row["task_id"],
            )
        if row["source_revision_id"] is None:
            return AutopilotOutcome("failed", "delivery_source_revision_missing")
        resolved_source = read_source_revision(uow.connection, ctx.project_id, row["source_revision_id"])
        binding_ids = list(row["binding_ids"] or [])
        platform = _target_platform_for_bindings(uow.connection, ctx.project_id, binding_ids)
        policy = row["policy_json"] or {}
        build_args = dict(policy.get("build_args") or {})
        preferred_acceptance_id = policy.get("source_acceptance_id")
        recorded_build_op = _recorded_build_operation_for_delivery(uow.connection, ctx, delivery_id)
        project_rev = uow.connection.scalar(select(projects.c.revision).where(
            projects.c.project_id == ctx.project_id,
        ))
        if project_rev is None:
            return AutopilotOutcome("failed", "project_not_found")

    rev = resolved_source.record
    reusable_build_op: str | None = None
    acceptance_mode: str | None = None

    if recorded_build_op is not None:
        with UnitOfWork(runtime.control_engine) as uow:
            try:
                _, rec = read_build_intent(uow.connection, recorded_build_op)
                view = build_view(uow.connection, rec)
                if view.state in {"accepted", "running"}:
                    return AutopilotOutcome("waiting_external", "build_already_pending")
                if view.state == "failed" and ctx.action == "delivery.after_build":
                    return AutopilotOutcome("failed", "build_failed")
                if view.state == "succeeded" and rec.source_revision_id == rev.source_revision_id:
                    reusable = find_reusable_build(
                        uow.connection,
                        ctx.project_id,
                        source_revision_id=rev.source_revision_id,
                        build_input_digest=rec.build_input_digest,
                    )
                    if reusable is not None:
                        reusable_build_op = reusable.record.operation_id
                        acceptance_mode = rec.fixed_inputs.definition.acceptance.mode
            except TaskBoundaryError:
                pass

    definition = None
    input_digest = None
    if reusable_build_op is None:
        if runtime.engineering is None:
            return AutopilotOutcome("failed", "engineering_runtime_unavailable")
        definition = _build_definition_for_source(
            runtime.engineering.registry.registration,
            resolved_source,
            platform=platform,
            build_args=build_args,
        )
        acceptance_mode = definition.acceptance.mode
        effective_args = {**definition.build_args, **build_args}
        fixed_inputs = BuildFixedInputs(
            source_kind="source_revision",
            source=BuildSourceSpec(
                source_kind="source_revision",
                repository_id=rev.repository_id,
                source_revision_id=rev.source_revision_id,
                commit_sha=rev.commit_sha,
                subdirectory=rev.subdirectory,
                tree_id=rev.tree_id,
                file_manifest_digest=rev.file_manifest_digest,
            ),
            definition=definition,
            build_args=effective_args,
            variant_digest=compute_variant_digest(definition, effective_args),
            task_context=None,
        )
        input_digest = build_digest(fixed_inputs)

    with UnitOfWork(runtime.engine) as uow:
        if reusable_build_op is None:
            assert definition is not None and input_digest is not None
            reusable = find_reusable_build(
                uow.connection,
                ctx.project_id,
                source_revision_id=rev.source_revision_id,
                build_input_digest=input_digest,
            )
            if reusable is None:
                # 检查是否已有同输入进行中的构建，避免重复提交。
                pending_ops = uow.connection.scalars(select(build_runs.c.operation_id).where(
                    build_runs.c.project_id == ctx.project_id,
                    build_runs.c.source_revision_id == rev.source_revision_id,
                    build_runs.c.build_input_digest == input_digest,
                ).order_by(build_runs.c.accepted_at.desc()).limit(8)).all()
                for op_id in pending_ops:
                    _, rec = read_build_intent(uow.connection, op_id)
                    if build_view(uow.connection, rec).state in {"accepted", "running"}:
                        return AutopilotOutcome("waiting_external", "build_already_pending")
                build_res = accept_build(
                    uow,
                    ctx.actor,
                    ctx.project_id,
                    RequestBuildRequest(
                        source_kind="source_revision",
                        source_revision_id=rev.source_revision_id,
                        definition=definition,
                        build_args=build_args,
                    ),
                    idempotency_key=f"auto-delivery-build-{_short_hash(delivery_id + ':' + input_digest)}",
                    enqueue_operation=build_enqueuer(runtime.client),
                )
                if build_res.body.outcome == "accepted":
                    return AutopilotOutcome("waiting_external", "build_queued")
                return AutopilotOutcome("failed", build_res.body.code)
            build_operation_id = reusable.record.operation_id
        else:
            build_operation_id = reusable_build_op

        existing_release = _find_valid_release_for_build(uow.connection, ctx.project_id, build_operation_id)
        if existing_release is not None:
            uow.connection.execute(
                update(project_deliveries)
                .where(
                    project_deliveries.c.project_id == ctx.project_id,
                    project_deliveries.c.delivery_id == delivery_id,
                    project_deliveries.c.release_id.is_(None),
                )
                .values(release_id=existing_release)
            )
            if runtime.client is not None:
                dedupe_key = make_bounded_dedupe_key("auto-prepare-delivery", delivery_id, existing_release)
                enqueue_delivery_advance(
                    uow,
                    runtime.client,
                    action="release.prepare_deployments",
                    delivery_id=delivery_id,
                    release_id=existing_release,
                    project_id=ctx.project_id,
                    source_command_id=ctx.source_command_id,
                    dedupe_key=dedupe_key,
                )
            return AutopilotOutcome("ready", "release_reused")

        existing_val = latest_release_validation_for_build(uow.connection, ctx.project_id, build_operation_id)
        acceptance_id = preferred_acceptance_id
        if acceptance_id is None and acceptance_mode != "none":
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

    if existing_val is not None:
        if existing_val.state in {"queued", "running"}:
            return AutopilotOutcome("waiting_external", "release_validation_already_pending")
        if existing_val.state == "succeeded" and existing_val.revoked_at is None:
            ok, _, code = _invoke_create_release(
                runtime,
                ctx.actor,
                ctx.project_id,
                CreateReleaseRequest(validation_operation_id=existing_val.operation_id, delivery_id=delivery_id),
                idempotency_key=f"auto-release-{_short_hash(existing_val.operation_id)}",
            )
            return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)

    if acceptance_mode != "none" and acceptance_id is None:
        return AutopilotOutcome("waiting_user", "source_acceptance_required")

    _invoke_accept_release_validation(
        runtime,
        ctx.actor,
        ctx.project_id,
        StartReleaseValidationRequest(
            build_operation_id=build_operation_id,
            source_kind="source_revision",
            source_acceptance_id=acceptance_id,
            expected_project_revision=project_rev,
            delivery_id=delivery_id,
        ),
        idempotency_key=f"auto-release-val-{_short_hash(delivery_id + ':' + build_operation_id)}",
    )
    return AutopilotOutcome("waiting_external", "release_validation_queued")


def _lookup_validation_for_after_check(connection, project_id: str, ctx: AutopilotContext, *, delivery_id: str | None, task_id: str | None) -> ReleaseValidationRecord | None:
    suffix = None
    for prefix in ("auto-after-release-validation-", "auto-after-release-check-"):
        if ctx.dedupe_key.startswith(prefix):
            suffix = ctx.dedupe_key.removeprefix(prefix)
            break
    if suffix:
        found = read_release_validation(connection, project_id, suffix)
        if found is not None:
            return found
        row = connection.execute(select(release_validations).where(
            release_validations.c.project_id == project_id,
            release_validations.c.command_id == suffix,
        )).mappings().one_or_none()
        if row is not None:
            return _validation_row_to_record(row)
    if delivery_id is not None:
        found = latest_release_validation_for_delivery(connection, project_id, delivery_id)
        if found is not None:
            return found
    if task_id is not None:
        row = connection.execute(
            select(release_validations)
            .where(
                release_validations.c.project_id == project_id,
                release_validations.c.task_id == task_id,
            )
            .order_by(release_validations.c.created_at.desc(), release_validations.c.operation_id.desc())
            .limit(1)
        ).mappings().one_or_none()
        if row is not None:
            return _validation_row_to_record(row)
    return None


def handle_after_release_check(ctx: AutopilotContext) -> AutopilotOutcome:
    """任务合入路径发布验证通过后，统一调用 releases.commands.create_release 生成 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")

    with UnitOfWork(runtime.control_engine) as uow:
        task = uow.connection.execute(select(tasks).where(
            tasks.c.task_id == ctx.subject_id,
        )).mappings().one_or_none()
        if not _task_completed_and_current(task, ctx):
            return AutopilotOutcome("completed", "task_not_completed")
        delivery_id = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.task_id == ctx.subject_id,
        ))
        validation = _lookup_validation_for_after_check(
            uow.connection, ctx.project_id, ctx, delivery_id=delivery_id, task_id=ctx.subject_id,
        )
        if validation is None:
            return AutopilotOutcome("failed", "release_validation_not_found")
        if validation.state != "succeeded" or validation.revoked_at is not None:
            return AutopilotOutcome("failed", validation.revoked_reason or validation.reason_code or "release_validation_not_succeeded")
        actor = (
            ctx.actor
            if ctx.actor.source_scope.resource_kind == "project"
            else _resolve_project_actor_in_uow(uow, task, ctx.actor)
        )
        if actor is None:
            return AutopilotOutcome("failed", "project_actor_unavailable")

    ok, _, code = _invoke_create_release(
        runtime,
        actor,
        ctx.project_id,
        CreateReleaseRequest(
            validation_operation_id=validation.operation_id,
            delivery_id=validation.delivery_id or delivery_id,
        ),
        idempotency_key=f"auto-release-{_short_hash(validation.operation_id)}",
    )
    return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)


def handle_after_release_validation(ctx: AutopilotContext) -> AutopilotOutcome:
    """项目交付路径发布验证通过后，统一调用 releases.commands.create_release 生成 Release。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    delivery_id = ctx.subject_id

    with UnitOfWork(runtime.control_engine) as uow:
        row = uow.connection.execute(select(
            project_deliveries.c.delivery_id,
            project_deliveries.c.task_id,
        ).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.delivery_id == delivery_id,
        )).one_or_none()
        if row is None:
            return AutopilotOutcome("failed", "delivery_not_found")
        validation = _lookup_validation_for_after_check(
            uow.connection, ctx.project_id, ctx, delivery_id=delivery_id, task_id=row.task_id,
        )
        if validation is None:
            return AutopilotOutcome("failed", "release_validation_not_found")
        if validation.state != "succeeded" or validation.revoked_at is not None:
            return AutopilotOutcome("failed", validation.revoked_reason or validation.reason_code or "release_validation_not_succeeded")

    ok, _, code = _invoke_create_release(
        runtime,
        ctx.actor,
        ctx.project_id,
        CreateReleaseRequest(validation_operation_id=validation.operation_id, delivery_id=delivery_id),
        idempotency_key=f"auto-release-{_short_hash(validation.operation_id)}",
    )
    return AutopilotOutcome("ready", "release_created") if ok else AutopilotOutcome("failed", code)


def _environment_release_gate(
    connection,
    project_id: str,
    binding_row,
    release_id: str,
    *,
    monitoring_policy: str,
) -> tuple[bool, AutopilotOutcome | None]:
    """核对目标环境是否已确认生效该 Release，并在策略要求时确认部署后监测已通过首轮样本。"""
    if binding_row["confirmed_release_id"] != release_id:
        return False, None
    if binding_row["active_operation_id"] is not None:
        return False, None
    binding_id = binding_row["binding_id"]
    if maintenance_unconfirmed(connection, binding_id):
        return False, None
    confirmed_op = binding_row["confirmed_operation_id"]
    confirmed_plan_id = binding_row["confirmed_plan_id"]
    if not confirmed_op or not confirmed_plan_id:
        return False, None
    if operation_closed(connection, confirmed_op) or cancellation_status(connection, confirmed_op):
        return False, None
    plan = read_object(connection, project_id, "plan", confirmed_plan_id).value
    if plan.release_id != release_id:
        return False, None
    results = step_results(connection, confirmed_op)
    if any(res.status in {"failed_known", "unknown"} for res in results.values()):
        return False, None
    if not all(step.step_id in results and results[step.step_id].status == "succeeded" for step in plan.steps):
        return False, None
    health = results.get("health_verify")
    if health is None or health.status != "succeeded" or health.state.release_id != release_id:
        return False, None

    if monitoring_policy != "environment":
        return True, None
    obs = latest_monitoring_observation(connection, binding_id, operation_id=confirmed_op)
    if obs is None or obs.status == "pending_first_sample":
        return False, AutopilotOutcome("waiting_external", "monitoring_observation_pending")
    if obs.status in {"gap", "failed"}:
        return False, AutopilotOutcome("waiting_user", obs.reason_code or f"monitoring_{obs.status}")
    return obs.status == "passed", None


def _environment_passed_release(
    connection,
    project_id: str,
    binding_row,
    release_id: str,
    *,
    monitoring_policy: str = "environment",
) -> bool:
    passed, _ = _environment_release_gate(
        connection,
        project_id,
        binding_row,
        release_id,
        monitoring_policy=monitoring_policy,
    )
    return passed


def _has_approved_unstarted_plan(connection, project_id: str, binding_row, release_id: str, now) -> bool:
    plans, approvals = deployment_plans.c, deployment_approvals.c
    rows = connection.execute(
        select(plans.plan_id, approvals.value_json["operation_id"].astext.label("operation_id"))
        .select_from(deployment_plans.join(
            deployment_approvals,
            (approvals.plan_id == plans.plan_id) & (approvals.project_id == plans.project_id),
        ))
        .where(
            plans.project_id == project_id,
            plans.value_json["binding"]["binding_id"].astext == binding_row["binding_id"],
            plans.value_json["release_id"].astext == release_id,
        )
        .order_by(approvals.created_at.desc())
        .limit(4)
    ).mappings().all()
    for row in rows:
        op_id = row["operation_id"]
        if operation_closed(connection, op_id) or cancellation_status(connection, op_id):
            continue
        plan = read_object(connection, project_id, "plan", row["plan_id"]).value
        approval = read_object(connection, project_id, "approval", row["plan_id"]).value
        if (
            plan.expected_state.environment_revision == binding_row["environment_revision"]
            and plan.start_before > now
            and approval.expires_at > now
        ):
            return True
    return False


def _resolve_prepare_subject(connection, ctx: AutopilotContext) -> tuple[str | None, str | None, str | None]:
    """解析本次部署推进对应的 (release_id, delivery_id, task_id)。"""
    if ctx.subject_kind == "delivery":
        d_row = connection.execute(select(
            project_deliveries.c.delivery_id,
            project_deliveries.c.release_id,
            project_deliveries.c.task_id,
            project_deliveries.c.source_revision_id,
        ).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.delivery_id == ctx.subject_id,
        )).one_or_none()
        if d_row is None:
            return None, ctx.subject_id, None
        release_id = d_row.release_id
        if release_id is None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(
                    releases.c.project_id == ctx.project_id,
                    releases.c.delivery_id == d_row.delivery_id,
                )
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
                .limit(1)
            )
        if release_id is None and d_row.task_id is not None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(
                    releases.c.project_id == ctx.project_id,
                    releases.c.task_id == d_row.task_id,
                    releases.c.revoked_at.is_(None),
                )
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
                .limit(1)
            )
        if release_id is None and d_row.source_revision_id is not None:
            release_id = connection.scalar(
                select(releases.c.release_id)
                .where(
                    releases.c.project_id == ctx.project_id,
                    releases.c.source_revision_id == d_row.source_revision_id,
                    releases.c.revoked_at.is_(None),
                )
                .order_by(releases.c.created_at.desc(), releases.c.release_id.desc())
                .limit(1)
            )
        return release_id, d_row.delivery_id, d_row.task_id

    release_id = ctx.subject_id
    rel_row = connection.execute(select(
        releases.c.delivery_id, releases.c.task_id,
    ).where(
        releases.c.project_id == ctx.project_id,
        releases.c.release_id == release_id,
    )).one_or_none()
    if rel_row is None:
        return None, None, None

    delivery_id = rel_row.delivery_id
    if delivery_id is None and rel_row.task_id is not None:
        delivery_id = connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == ctx.project_id,
            project_deliveries.c.task_id == rel_row.task_id,
        ))
    if delivery_id is None:
        delivery_id = connection.scalar(
            select(project_deliveries.c.delivery_id)
            .where(
                project_deliveries.c.project_id == ctx.project_id,
                project_deliveries.c.release_id == release_id,
            )
            .order_by(project_deliveries.c.created_at.desc(), project_deliveries.c.delivery_id.desc())
            .limit(1)
        )
    return release_id, delivery_id, rel_row.task_id


def _prepare_deployments_in_order(
    ctx: AutopilotContext,
    *,
    release_id: str,
    delivery_id: str | None,
    task_id: str | None,
) -> AutopilotOutcome:
    """严格按目标环境顺序逐个推进：只处理第一个尚未通过上线观察的环境，绝不跳步并行启动后续环境。"""
    runtime = ctx.runtime
    next_binding_id: str | None = None
    next_config_revision: int = 0

    with UnitOfWork(runtime.control_engine) as uow:
        db = uow.connection
        validity = check_release_validity(db, ctx.project_id, release_id)
        if not validity.valid:
            return AutopilotOutcome("completed", validity.reasons[0] if validity.reasons else "release_invalid")

        targets = delivery_targets(db, task_id=task_id, delivery_id=delivery_id, release_id=release_id)
        if not targets:
            return AutopilotOutcome("completed", "release_without_deployment_targets")

        rows = db.execute(select(environment_bindings).where(
            environment_bindings.c.project_id == ctx.project_id,
            environment_bindings.c.binding_id.in_(targets),
        )).mappings().all()
        bindings = {row["binding_id"]: row for row in rows}
        now = db.scalar(select(func.clock_timestamp()))
        monitoring_policy = resolve_monitoring_policy(
            db,
            ctx.project_id,
            delivery_id=delivery_id,
            release_id=release_id,
        )

        for binding_id in targets:
            row = bindings.get(binding_id)
            if row is None:
                return AutopilotOutcome("failed", "environment_binding_not_found")
            passed, monitoring_hold = _environment_release_gate(
                db,
                ctx.project_id,
                row,
                release_id,
                monitoring_policy=monitoring_policy,
            )
            if passed:
                continue
            if monitoring_hold is not None:
                return monitoring_hold

            # 停在第一个尚未通过上线观察的环境，绝不同时启动排在后面的环境。
            active_op = row["active_operation_id"]
            if active_op is not None:
                results = step_results(db, active_op)
                if any(res.status in {"failed_known", "unknown"} for res in results.values()):
                    return AutopilotOutcome("waiting_user", "environment_execution_pending")
                return AutopilotOutcome("waiting_external", "environment_execution_pending")
            if environment_operation_conflict(db, binding_id, now=now) is not None:
                return AutopilotOutcome("waiting_external", "environment_execution_pending")
            binding = EnvironmentBinding.model_validate(row["value_json"])
            if target_reconciliation_pending(db, binding.installation_id):
                return AutopilotOutcome("waiting_external", "target_executor_reconciliation_pending")
            if _has_approved_unstarted_plan(db, ctx.project_id, row, release_id, now):
                return AutopilotOutcome("waiting_external", "deployment_awaiting_remote_agent")
            try:
                fresh_target(db, binding)
            except TaskBoundaryError as error:
                return AutopilotOutcome("waiting_external", error.code)
            next_binding_id = binding_id
            next_config_revision = int(row["config_revision"])
            break

    if next_binding_id is None:
        return AutopilotOutcome("completed", "all_target_environments_deployed")

    # 幂等键带上当前工作流短摘要，避免容量释放或环境解锁后重放旧的 409 拒绝结果。
    prep_key = make_bounded_dedupe_key(
        "auto-prepare-plan",
        delivery_id or "manual",
        release_id,
        next_binding_id,
        f"cfgrev{next_config_revision}",
        _short_hash(ctx.workflow_id),
    )
    prepared = prepare_deployment(
        runtime.engine,
        runtime.control_engine,
        ctx.actor,
        ctx.project_id,
        next_binding_id,
        PrepareDeploymentRequest(release_id=release_id, delivery_id=delivery_id),
        idempotency_key=prep_key,
    ).body
    if prepared.outcome == "rejected":
        if prepared.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")
        return AutopilotOutcome("failed", prepared.code)
    if prepared.outcome == "config_needed":
        return AutopilotOutcome("waiting_user", "deployment_configuration_required")
    if prepared.readiness is None or not prepared.readiness.ready:
        code = (
            next((check.code for check in prepared.readiness.checks if not check.passed), "deployment_readiness_failed")
            if prepared.readiness is not None
            else "deployment_readiness_required"
        )
        return AutopilotOutcome("waiting_user", code)

    approved = approve_prepared_plan(runtime, prepared)
    if approved is None or approved.body.code == "deployment_manual_approval_required":
        return AutopilotOutcome("waiting_user", "deployment_manual_approval_required")
    if approved.body.outcome != "approved":
        if approved.body.code in {"deployment_target_capacity_exceeded", "remote_target_capacity_unavailable"}:
            return AutopilotOutcome("waiting_external", "waiting_host_capacity")
        return AutopilotOutcome("failed", approved.body.code)
    return AutopilotOutcome("waiting_external", "deployment_queued")


def handle_release_prepare_deployments(ctx: AutopilotContext) -> AutopilotOutcome:
    """按目标环境顺序逐个推进 Release 部署，前序环境过关前不启动后续环境。"""
    runtime = ctx.runtime
    if runtime is None:
        raise RuntimeError("autopilot_runtime_missing")
    with UnitOfWork(runtime.control_engine) as uow:
        release_id, delivery_id, task_id = _resolve_prepare_subject(uow.connection, ctx)
    if release_id is None:
        return AutopilotOutcome("failed", "release_not_found")
    return _prepare_deployments_in_order(
        ctx, release_id=release_id, delivery_id=delivery_id, task_id=task_id,
    )


def handle_deployment_rework(ctx: AutopilotContext) -> AutopilotOutcome:
    """部署失败时执行三路分流：环境配置入待办、节点容量交维护、仅代码问题创建返工任务。"""
    from modules.delivery.deployment_rework import create_deployment_rework
    from modules.identity.errors import IdentityError

    runtime = ctx.runtime
    if runtime is None or runtime.engineering is None:
        return AutopilotOutcome("failed", "deployment_rework_runtime_unavailable")
    if ctx.dedupe_key.startswith("auto-deploy-rework-"):
        plan_id = ctx.dedupe_key.removeprefix("auto-deploy-rework-")
    elif ctx.dedupe_key.startswith("auto-deploy-failed-"):
        plan_id = ctx.dedupe_key.removeprefix("auto-deploy-failed-")
    else:
        return AutopilotOutcome("failed", "autopilot_deploy_rework_key_unrecognized")

    agents_proxy = SimpleNamespace(
        engine=runtime.engine,
        control_engine=runtime.control_engine,
        client=runtime.client,
        engineering_registration=runtime.engineering.registry.registration,
    )
    try:
        result = create_deployment_rework(
            agents_proxy,
            ctx.actor,
            ctx.project_id,
            plan_id,
            CreateDeploymentReworkRequest(),
            idempotency_key=f"auto-deploy-rework-task-{_short_hash(plan_id)}",
            trigger="auto",
        )
    except (TaskBoundaryError, IdentityError) as error:
        return AutopilotOutcome("waiting_user", error.code)

    primary = result.reason_codes[0] if result.reason_codes else None
    if result.category == "environment_config":
        return AutopilotOutcome("waiting_user", primary or "deployment_configuration_required")
    if result.category == "node_or_capacity":
        return AutopilotOutcome("waiting_user", primary or "deployment_node_or_capacity_issue")
    if result.already_exists:
        return AutopilotOutcome("completed", "deployment_rework_already_exists")
    return AutopilotOutcome("ready", "deployment_rework_queued")


def register_delivery_autopilot_handlers() -> None:
    register_autopilot_handler("task.after_completed", handle_after_completed, admit_task)
    register_autopilot_handler("task.after_release_check", handle_after_release_check, admit_task)
    register_autopilot_handler("delivery.advance_source", handle_delivery_advance_source, admit_delivery)
    register_autopilot_handler("delivery.after_build", handle_delivery_advance_source, admit_delivery)
    register_autopilot_handler("delivery.after_release_validation", handle_after_release_validation, admit_delivery)
    register_autopilot_handler("release.prepare_deployments", handle_release_prepare_deployments, admit_release)
    register_autopilot_handler("release.deployment_rework", handle_deployment_rework, admit_release)
