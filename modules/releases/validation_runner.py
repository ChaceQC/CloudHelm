"""发布验证的测试配置生成、本地与节点执行器调度及中断恢复清理。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import logging
import re

from dbos import DBOS
from sqlalchemy import func, select

from database.uow import DatabaseFailure, UnitOfWork
from modules.common.errors import TaskBoundaryError
from modules.tasks.tables import tasks as tasks_table
from modules.compose.compose import ComposeParseError
from modules.compose.compose_fields import validate_parameter_value
from modules.common.errors import ResourceError
from modules.identity.actors import AuthoritativeResource, RecordedCommandActor, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.autopilot import source_permission_revision
from modules.projects.tables import project_deliveries
from modules.releases.tables import release_validations
from modules.compose.validation_recipe import (
    artifacts_digest,
    build_runtime,
    delivery_digest,
    validation_secret_digest,
)
from modules.releases.validation_results import (
    RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE,
    ReleaseValidationDiagnostic,
    RuntimeValidationObservation,
    _archive_validation_evidence,
    _persist_validation_update,
    _read_validation_by_id,
    append_validation_diagnostic,
    build_validation_diagnostic,
    require_release_validation_progress,
    verify_validation_basis,
)
from modules.sync.tables import event_log
from modules.workflow.hooks import require_hook
from packages.contracts.releases.compose import (
    ComposeEnvironmentConfig,
    ComposeParameterSlot,
    ComposeReleaseSpec,
    EnvironmentConfigFileRef,
)
from packages.contracts.releases.validations import ReleaseValidationRecord

logger = logging.getLogger(__name__)

_CLEANUP_UNCERTAIN_CODES = frozenset({
    "release_validation_cleanup_unconfirmed",
    "release_validation_reconciliation_required",
    "runner_check_stop_unconfirmed",
    "runner_check_unconfirmed",
})


@dataclass(slots=True)
class _ValidationRunState:
    record: ReleaseValidationRecord
    phase: str = "preflight"


def validation_config_file_content(slot_name: str, target: str) -> str:
    """为发布前校验生成确定性的只读配置文件占位文本。"""
    return "{}\n" if target.endswith(".json") else f"# validation config for {slot_name}\n"


def _fail_param(path: str, code: str) -> None:
    raise ComposeParseError(path, code)


def _validation_parameter_value(name: str, slot: ComposeParameterSlot) -> str:
    if slot.default is not None:
        validate_parameter_value(slot, slot.default, f"$.parameters.{name}", _fail_param)
        return slot.default
    if slot.kind == "enum" and slot.allowed_values:
        return slot.allowed_values[0]
    if slot.kind == "boolean":
        return "false"
    if slot.kind == "integer":
        low = slot.min_value if slot.min_value is not None else 1
        if slot.max_value is not None and low > slot.max_value:
            low = slot.max_value
        return str(low)
    if slot.kind == "url":
        scheme = slot.allowed_schemes[0] if slot.allowed_schemes else "http"
        return f"{scheme}://validation.internal"
    if slot.kind == "string":
        min_len, max_len = slot.min_length or 0, slot.max_length
        for base in ("validation", "default", "test", "a", "1", "true", "0", ""):
            candidate = (base or "a").ljust(min_len, "a") if len(base) < min_len else base
            if max_len is not None:
                candidate = candidate[:max_len]
            try:
                validate_parameter_value(slot, candidate, f"$.parameters.{name}", _fail_param)
                return candidate
            except ComposeParseError:
                continue
    raise TaskBoundaryError("release_validation_parameter_unresolvable", status_code=422)


def build_validation_configuration(
    operation_id: str, release_runtime: ComposeReleaseSpec,
) -> tuple[ComposeEnvironmentConfig, dict[str, str]]:
    """按编译后的 Release 规格动态生成隔离测试样本参数、密钥引用和配置文件引用。"""
    parameters = {
        name: _validation_parameter_value(name, slot)
        for name, slot in sorted(release_runtime.parameter_contract.items())
    }
    secret_refs: dict[str, str] = {}
    secret_digests: dict[str, str] = {}
    for name in sorted(release_runtime.secret_reference_contract):
        ref = f"secret://validation/{name}@v1"
        secret_refs[name] = ref
        secret_digests[name] = validation_secret_digest(ref)

    config_files: dict[str, EnvironmentConfigFileRef] = {}
    for name, slot in sorted(release_runtime.config_file_contract.items()):
        if not slot.required:
            continue
        content = validation_config_file_content(name, slot.target)
        config_files[name] = EnvironmentConfigFileRef(
            file_version_id=f"validation-{name}-v1",
            content_sha256="sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    return ComposeEnvironmentConfig(
        config_revision_id="validation-" + operation_id,
        parameters=parameters, secret_refs=secret_refs, config_files=config_files,
    ), secret_digests


def stop_validation_group(group):
    """停止隔离资源组并核对进程组与临时盘已完全回收。"""
    resource = group.request.resources
    try:
        group.stop()
        receipt = group.dispatcher.runner.query(resource.identity.reservation_id)
    except (OSError, ValueError, ResourceError, DatabaseFailure):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed") from None
    if receipt is None or receipt.identity != resource.identity or receipt.request_digest != resource.request_digest:
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    if receipt.state == "closed_unstarted":
        raise TaskBoundaryError("release_validation_start_rejected")
    if (
        receipt.state != "stopped"
        or receipt.process_binding != group.binding
        or not receipt.disk_reclaimed
        or receipt.disk_remaining_bytes != 0
        or not all(
            receipt.evidence.get(key) is True
            for key in ("process_group_removed", "runtime_tmpfs_reclaimed", "backing_owner_retained")
        )
    ):
        raise TaskBoundaryError("release_validation_cleanup_unconfirmed")
    return receipt


def _execute_local(runtime, run_id, operation_id, build, configuration, progress, *, on_reserved=None):
    executor = getattr(runtime, "local_release_validator", None) or require_hook("releases.execute_local_validation")
    resources = runtime.resources
    with runtime.registry.admit(0) as storage:
        binding = dict(operation_id=operation_id, deadline=datetime.now(UTC) + timedelta(hours=1), storage=storage)
        if resources.binding(**binding, start=False) is not None:
            raise TaskBoundaryError("release_validation_reconciliation_required")
        group = None
        try:
            group = resources.binding(**binding, start=True)
            if on_reserved is not None:
                on_reserved(group.request.resources.identity.reservation_id)
            result = executor(resources, storage, group, run_id, build, configuration, progress)
        finally:
            group = group or resources.binding(**binding, start=False)
            if group is not None:
                receipt = stop_validation_group(group)
    return result, receipt


def _authorize_project_actor(uow, actor: RecordedCommandActor, project_id: str):
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    authorize_current(uow, actor, project, "resource.read")
    archive = authorize_current(uow, actor, project, "fact.archive")
    return manage, archive


def _enqueue_after_validation_in_uow(uow, client, record: ReleaseValidationRecord) -> None:
    if client is None or record.state != "succeeded":
        return
    delivery_id = record.delivery_id
    if delivery_id is None and record.task_id is not None:
        delivery_id = uow.connection.scalar(select(project_deliveries.c.delivery_id).where(
            project_deliveries.c.project_id == record.project_id, project_deliveries.c.task_id == record.task_id,
        ))
    if delivery_id is not None:
        from modules.releases.requests import enqueue_delivery_advance_in_uow

        permission = source_permission_revision(uow, record.project_id, record.command_id)
        enqueue_delivery_advance_in_uow(
            uow, client, project_id=record.project_id, delivery_id=delivery_id,
            source_command_id=record.command_id, permission_revision=permission,
            action="delivery.after_release_validation",
            dedupe_key=f"auto-after-release-validation-{record.operation_id}",
            subject_kind="delivery", subject_id=delivery_id, trigger_kind="release_validation_finished",
            related_object_kind="release_validation", related_object_id=record.operation_id,
        )
        return
    if record.task_id is not None:
        task_row = uow.connection.execute(select(tasks_table).where(
            tasks_table.c.task_id == record.task_id, tasks_table.c.deleted_at.is_(None),
        ).with_for_update()).mappings().one_or_none()
        if task_row is not None and task_row["state"] == "completed" and task_row["cancel_requested_at"] is None:
            from modules.tasks.autopilot import enqueue_autopilot

            enqueue_autopilot(
                uow, client, "task.after_release_check", record.task_id, record.command_id,
                f"auto-after-release-check-{record.operation_id}",
                trigger_kind="release_validation_finished",
                related_object_kind="release_validation", related_object_id=record.operation_id,
            )


def _transition_validation(
    runtime,
    operation_id: str,
    *,
    event_type: str | None = None,
    diagnostic: ReleaseValidationDiagnostic | None = None,
    **changes,
) -> ReleaseValidationRecord:
    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
        if current is None:
            raise TaskBoundaryError("release_validation_not_found", status_code=404)
        if current.state in {"succeeded", "failed", "revoked"}:
            return current
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        updated = current.model_copy(update={**changes, "updated_at": now})
        _persist_validation_update(uow.connection, updated, event_type=event_type)
        if diagnostic is not None:
            append_validation_diagnostic(uow.connection, updated, diagnostic)
        return updated


def _classify_error_code(error: Exception) -> str:
    code = getattr(error, "code", None) or getattr(error, "category", None)
    if type(error) is ValueError and str(error).startswith(("engineering_", "resource_")):
        code = str(error)
    if not isinstance(code, str) or not re.fullmatch("[a-z][a-z0-9_]{0,95}", code):
        return "validation_execution_error"
    return code


def _recover_interrupted_validation(
    runtime, record: ReleaseValidationRecord, *, wait_node: bool = False,
) -> ReleaseValidationRecord:
    with UnitOfWork(runtime.control_engine) as uow:
        verified = uow.connection.scalar(select(event_log.c.payload).where(
            event_log.c.project_id == record.project_id,
            event_log.c.event_type == "release.runtime_verified",
            event_log.c.aggregate_id == record.operation_id,
        ))
    if verified is not None:
        obs = RuntimeValidationObservation.model_validate(verified)
        with UnitOfWork(runtime.engine) as uow:
            current = _read_validation_by_id(uow.connection, record.operation_id, for_update=True)
            if current is None or current.state in {"succeeded", "failed", "revoked"}:
                return current or record
            now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
            updated = current.model_copy(update={
                "state": "succeeded", "stage": "finished", "reservation_id": obs.reservation_id,
                "verification_configuration": obs.verification_configuration,
                "verification_config_digest": delivery_digest(obs.verification_configuration),
                "verification_refs": obs.verification_refs, "reason_code": None,
                "updated_at": now, "finished_at": now,
            })
            _persist_validation_update(uow.connection, updated, event_type="release.validation_succeeded")
            _enqueue_after_validation_in_uow(uow, runtime.client, updated)
            return updated

    if record.stage != "cleanup":
        record = _transition_validation(runtime, record.operation_id, stage="cleanup")

    def _mark_cleanup(_step: str) -> None:
        nonlocal record
        if record.stage != "cleanup":
            record = _transition_validation(runtime, record.operation_id, stage="cleanup")

    if not require_hook("runner_gateway.recover_node_check")(runtime.resources, record, _mark_cleanup, wait=wait_node):
        group = runtime.resources.binding(operation_id=record.operation_id, storage=None, deadline=None, start=False)
        if group is not None:
            stop_validation_group(group)

    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, record.operation_id, for_update=True)
        if current is None or current.state in {"succeeded", "failed", "revoked"}:
            return current or record
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        failed = current.model_copy(update={
            "state": "failed", "stage": "finished",
            "reason_code": current.reason_code or "validation_interrupted",
            "updated_at": now, "finished_at": now,
        })
        _persist_validation_update(uow.connection, failed, event_type="release.validation_failed")
        has_diag = uow.connection.scalar(
            select(event_log.c.event_id).where(
                event_log.c.project_id == failed.project_id,
                event_log.c.aggregate_kind == "release_validation",
                event_log.c.aggregate_id == failed.operation_id,
                event_log.c.event_type == RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE,
            ).limit(1)
        )
        if has_diag is None:
            diagnostic = build_validation_diagnostic(
                None,
                reason_code=failed.reason_code or "validation_interrupted",
                fallback_step="cleanup" if current.stage == "cleanup" else "runtime",
            )
            append_validation_diagnostic(uow.connection, failed, diagnostic)
        return failed


def _run_validation_executor(
    runtime, actor: RecordedCommandActor, state: _ValidationRunState,
    operation_id: str, process, build, configuration: ComposeEnvironmentConfig,
):
    def on_progress(step_name: str) -> None:
        if step_name == "cleanup":
            if state.record.stage != "cleanup":
                state.record = _transition_validation(runtime, operation_id, stage="cleanup")
            return
        if step_name in {"database_migrate", "service_update"}:
            with UnitOfWork(runtime.control_engine) as uow:
                _authorize_project_actor(uow, actor, state.record.project_id)
                require_release_validation_progress(uow.connection, state.record.project_id, operation_id)

    def on_reserved(reservation_id: str) -> None:
        state.record = _transition_validation(runtime, operation_id, reservation_id=reservation_id)

    run_id = state.record.command_id
    if process is None:
        result, receipt = _execute_local(
            runtime, run_id, operation_id, build, configuration, on_progress, on_reserved=on_reserved,
        )
    else:
        from modules.releases.node_runtime import runtime_recipe, verify_node_runtime

        checks = require_hook("runner_gateway.create_node_checks")(
            runtime.resources, process, build, run_id, operation_id=operation_id, configuration=configuration,
        )
        on_reserved(checks.first.step.reservation_id)
        result = checks.send("runtime")
        verify_node_runtime(runtime_recipe(run_id, build, configuration, checks.request.resources), result)
        receipt = checks.receipt

    facts = dict(
        result, reservation_id=receipt.identity.reservation_id,
        reservation_digest=receipt.request_digest, stop_sequence=receipt.sequence,
    )
    return facts, receipt


def _settle_validation_success(
    runtime, actor: RecordedCommandActor, operation_id: str, fallback_record: ReleaseValidationRecord,
    build, artifacts, configuration: ComposeEnvironmentConfig, config_digest: str,
    release_runtime: ComposeReleaseSpec, facts: dict, receipt,
) -> ReleaseValidationRecord:
    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
        if current is None or current.state in {"succeeded", "failed", "revoked"}:
            return current or fallback_record
        manage, archive = _authorize_project_actor(uow, actor, current.project_id)
        latest_basis = verify_validation_basis(
            uow.connection, current.project_id, current.source_kind, current.build_operation_id,
            expected_acceptance_ref=current.acceptance_ref,
        )
        if latest_basis.build_view != build:
            raise TaskBoundaryError("release_evidence_not_applicable")
        verification_refs = _archive_validation_evidence(
            uow, actor, current, latest_basis, manage, archive, configuration, release_runtime, facts,
        )
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        settled = current.model_copy(update={
            "state": "succeeded", "stage": "finished", "reservation_id": receipt.identity.reservation_id,
            "artifacts": artifacts, "artifacts_digest": artifacts_digest(artifacts),
            "verification_configuration": configuration, "verification_config_digest": config_digest,
            "verification_refs": verification_refs, "reason_code": None,
            "updated_at": now, "finished_at": now,
        })
        _persist_validation_update(uow.connection, settled, event_type="release.validation_succeeded")
        _enqueue_after_validation_in_uow(uow, runtime.client, settled)
        return settled


def _settle_validation_failure(
    runtime,
    operation_id: str,
    current_record: ReleaseValidationRecord,
    error: Exception,
    *,
    fallback_step: str = "preflight",
) -> ReleaseValidationRecord:
    code = _classify_error_code(error)
    if code == "validation_execution_error":
        logger.warning(
            "release_validation_unexpected_error operation_id=%s stage=%s error_type=%s",
            operation_id, current_record.stage, type(error).__name__,
        )
    diagnostic = build_validation_diagnostic(
        getattr(error, "details", None),
        reason_code=code,
        fallback_step="cleanup" if current_record.stage == "cleanup" else fallback_step,
    )
    if code in _CLEANUP_UNCERTAIN_CODES or current_record.stage == "cleanup":
        return _transition_validation(
            runtime, operation_id, state="running", stage="cleanup", reason_code=code, diagnostic=diagnostic,
        )
    with UnitOfWork(runtime.engine) as uow:
        current = _read_validation_by_id(uow.connection, operation_id, for_update=True)
        if current is None or current.state in {"succeeded", "failed", "revoked"}:
            return current or current_record
        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
        failed = current.model_copy(update={
            "state": "failed", "stage": "finished", "reason_code": code,
            "updated_at": now, "finished_at": now,
        })
        _persist_validation_update(uow.connection, failed, event_type="release.validation_failed")
        append_validation_diagnostic(uow.connection, failed, diagnostic)
        return failed


def execute_release_validation(runtime, operation_id: str) -> ReleaseValidationRecord:
    """在隔离资源组中加载制品并完成健康与回收验证，中断恢复时先确认原实例已停止。"""
    with UnitOfWork(runtime.control_engine) as uow:
        record = _read_validation_by_id(uow.connection, operation_id)
        if record is None:
            raise TaskBoundaryError("release_validation_not_found", status_code=404)
        if record.state in {"succeeded", "failed", "revoked"}:
            return record
        actor = actor_for_command(uow, record.command_id)

    state = _ValidationRunState(record=record)
    try:
        if state.record.state == "running":
            return _recover_interrupted_validation(runtime, state.record, wait_node=False)

        with UnitOfWork(runtime.control_engine) as uow:
            _authorize_project_actor(uow, actor, state.record.project_id)
            basis = verify_validation_basis(
                uow.connection, state.record.project_id, state.record.source_kind,
                state.record.build_operation_id, expected_acceptance_ref=state.record.acceptance_ref,
            )
            process = require_hook("runner_gateway.node_runner")(uow.connection, basis.build_view)

        build = basis.build_view
        artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
        release_runtime = build_runtime(build.record.fixed_inputs.definition, artifacts)
        configuration, _ = build_validation_configuration(operation_id, release_runtime)
        config_digest = delivery_digest(configuration)

        state.record = _transition_validation(
            runtime, operation_id, state="running", stage="running",
            verification_configuration=configuration, verification_config_digest=config_digest,
            event_type="release.validation_running",
        )
        state.phase = "runtime"
        facts, receipt = _run_validation_executor(runtime, actor, state, operation_id, process, build, configuration)
        state.phase = "finalize"
        return _settle_validation_success(
            runtime, actor, operation_id, state.record, build, artifacts,
            configuration, config_digest, release_runtime, facts, receipt,
        )
    except Exception as error:
        return _settle_validation_failure(runtime, operation_id, state.record, error, fallback_step=state.phase)


def maintain_release_validation_cleanup(runtime) -> int:
    """扫描中断在 running/cleanup 的发布验证，确认停止并回收资源后转为 failed。"""
    with UnitOfWork(runtime.control_engine) as uow:
        rows = uow.connection.execute(
            select(release_validations.c.operation_id, release_validations.c.stage)
            .where(release_validations.c.state == "running")
            .order_by(release_validations.c.updated_at.asc(), release_validations.c.operation_id.asc())
            .limit(16)
        ).all()

    recovered = 0
    for operation_id, current_stage in rows:
        if current_stage != "cleanup":
            workflow = DBOS.get_workflow_status("engineering-" + operation_id)
            if workflow is not None and workflow.status in {"ENQUEUED", "PENDING", "DELAYED"}:
                continue
        result = execute_release_validation(runtime, operation_id)
        if result.state in {"failed", "succeeded"}:
            recovered += 1
    return recovered
