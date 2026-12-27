"""通用正式验收的受控入口：按项目验收配置执行阶段并归档报告。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import rfc8785
from sqlalchemy import insert, select

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import check_task_revisions, require_ordinary_progress, task_resource
from modules.tasks.records import read_fact_source, read_registered_reference, reference_key, register_reference
from packages.contracts.common.primitives import delivery_digest
from modules.integration.candidates import current_candidate_input, candidate_operation_access, read_candidate_record, candidate_reference
from modules.integration.reference_acceptance import CollectedPhase, collect_candidate_phase
from modules.integration.tables import verification_dependencies
from modules.integration.verification_readable import VerificationPublication, publish_verification
from modules.sync.events import append_event
from modules.sync.tables import event_log
from packages.contracts.common.references import EvidenceRecord, InputSet, input_set_digest
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.integration.verification import (
    FinalizeVerificationRequest,
    VERIFICATION_SCHEMA,
    VerificationListView,
    VerificationPhase,
    VerificationPhaseRequest,
    VerificationReport,
    VerificationSelection,
    VerificationSummaryItem,
)
from packages.contracts.nodes.runner_checks import NodePhase
from packages.contracts.projects.descriptor import ProjectAcceptanceConfig
from packages.contracts.releases.build_records import BuildRunRecord, BuildView
from packages.contracts.releases.build_requests import BuildDefinition
from packages.contracts.tasks.facts import (
    AcceptanceMetadata,
    BUILD_VERIFIED_CHECK_ID,
    EvidenceMetadata,
    RegisteredReference,
    SourceMetadata,
)

GENERIC_VERIFICATION_SCOPE = "generic_acceptance"
AcceptanceMode = Literal["none", "commands", "http_checks"]


@dataclass(frozen=True, slots=True)
class VerificationSpec:
    """由项目验收配置或已登记验收元数据解析出的通用验收规格。"""

    acceptance_mode: AcceptanceMode
    phases: tuple[str, ...]
    expected_check_ids: tuple[str, ...]
    bundle_digest: str
    support_scope: tuple[str, ...] = (GENERIC_VERIFICATION_SCOPE,)
    acceptance: ProjectAcceptanceConfig = field(
        default_factory=lambda: ProjectAcceptanceConfig(mode="none"),
    )

    @property
    def required_check_ids(self) -> tuple[str, ...]:
        return self.expected_check_ids

    def phase_check_ids(self, phase: str) -> tuple[str, ...]:
        if phase == "commands":
            return tuple(item.id for item in self.acceptance.commands)
        if phase == "http_checks":
            return tuple(item.id for item in self.acceptance.http_checks)
        return ()


def acceptance_bundle_digest(acceptance: ProjectAcceptanceConfig) -> str:
    """对规范化后的项目验收配置计算摘要。"""
    return delivery_digest(acceptance.model_dump(mode="json"))


def verification_spec_from_acceptance(acceptance: ProjectAcceptanceConfig) -> VerificationSpec:
    """根据 ProjectAcceptanceConfig 生成通用验收规格。"""
    mode = acceptance.mode
    if mode == "none":
        phases: tuple[str, ...] = ()
        expected = (BUILD_VERIFIED_CHECK_ID,)
    else:
        phase_list: list[str] = []
        if acceptance.commands:
            phase_list.append("commands")
        if acceptance.http_checks:
            phase_list.append("http_checks")
        phases = tuple(phase_list)
        expected = acceptance.check_ids() or (BUILD_VERIFIED_CHECK_ID,)
    return VerificationSpec(
        acceptance_mode=mode,
        phases=phases,
        expected_check_ids=expected,
        bundle_digest=acceptance_bundle_digest(acceptance),
        support_scope=(GENERIC_VERIFICATION_SCOPE,),
        acceptance=acceptance,
    )


def verification_spec_from_metadata(metadata: AcceptanceMetadata) -> VerificationSpec:
    """仅持有 AcceptanceMetadata 时构造最小通用验收规格。"""
    mode = metadata.acceptance_mode
    if mode == "none":
        phases: tuple[str, ...] = ()
        expected = metadata.required_check_ids or (BUILD_VERIFIED_CHECK_ID,)
    elif mode == "commands":
        phases = ("commands",)
        expected = metadata.required_check_ids
    else:
        phases = ("http_checks",)
        expected = metadata.required_check_ids
    digest = delivery_digest({
        "acceptance_mode": mode,
        "required_check_ids": list(expected),
    })
    return VerificationSpec(
        acceptance_mode=mode,
        phases=phases,
        expected_check_ids=expected,
        bundle_digest=digest,
        support_scope=(GENERIC_VERIFICATION_SCOPE,),
    )


def verification_spec(
    source: VerificationSpec | ProjectAcceptanceConfig | BuildDefinition | BuildRunRecord | BuildView | AcceptanceMetadata,
) -> VerificationSpec:
    """统一从构建定义、构建记录、验收配置或验收元数据解析通用验收规格。"""
    if isinstance(source, VerificationSpec):
        return source
    if isinstance(source, ProjectAcceptanceConfig):
        return verification_spec_from_acceptance(source)
    if isinstance(source, BuildDefinition):
        return verification_spec_from_acceptance(source.acceptance)
    if isinstance(source, BuildRunRecord):
        return verification_spec_from_acceptance(source.fixed_inputs.definition.acceptance)
    if isinstance(source, BuildView):
        return verification_spec_from_acceptance(source.record.fixed_inputs.definition.acceptance)
    if isinstance(source, AcceptanceMetadata):
        return verification_spec_from_metadata(source)
    raise TaskBoundaryError("verification_asset_revision_unsupported")


def verification_phases(spec: VerificationSpec) -> tuple[str, ...]:
    return spec.phases


def verification_scope(spec: VerificationSpec | None = None) -> tuple[str, ...]:
    return spec.support_scope if spec is not None else (GENERIC_VERIFICATION_SCOPE,)


def _event(connection, event_id, event_type, model):
    payload = connection.scalar(select(event_log.c.payload).where(
        event_log.c.event_id == event_id, event_log.c.event_type == event_type,
    ))
    return model.model_validate(payload) if payload is not None else None


def _prepare(uow, actor, task_id, request, key):
    task, authorization = lock_task_access(uow, actor, task_id, "fact.archive")
    source = read_fact_source(uow.connection, task["project_id"], request.source_id)
    if (source.principal != actor.principal or source.producer_domain != "integration"
            or source.authority != "integration" or source.purpose != "product"):
        raise TaskBoundaryError("verification_product_source_required", status_code=403)
    resource = task_resource(task)
    intent = CommandIntent(
        request_schema_revision=VERIFICATION_SCHEMA, caller=actor.principal,
        scope=resource.scope, target=resource.target_scope, action="fact.archive",
        expected_resource_revision=request.expected_version,
    )
    envelope = CommandEnvelope(
        **intent.model_dump(), command_id=uuid4().hex, idempotency_key=key,
        request_digest=request_digest(intent, request),
    )
    return task, authorization, envelope, lock_and_get(uow.connection, envelope)


def _append(uow, command_id, task, event_id, event_type, payload, *, correlation_id=None):
    resolved_correlation = correlation_id
    if resolved_correlation is None and event_type in {"verification.phase_started", "verification.phase_finished"}:
        resolved_correlation = event_id
    aggregate_id = resolved_correlation or event_id
    append_event(
        uow.connection, command_id=command_id, project_id=task["project_id"],
        aggregate_kind="verification", aggregate_id=aggregate_id, aggregate_version=1,
        event_id=event_id, event_type=event_type, schema_version=VERIFICATION_SCHEMA,
        correlation_id=resolved_correlation, payload=payload,
    )


def read_verification_asset_records(connection, project_id, candidate):
    acceptance_ref = next(ref for ref in candidate.input_set.references if ref.kind == "acceptance_assets")
    acceptance = read_registered_reference(connection, project_id, acceptance_ref)
    method = read_registered_reference(connection, project_id, acceptance.metadata.method_ref)
    return acceptance, method


def check_verification_asset_records(spec: VerificationSpec, acceptance: RegisteredReference, method: RegisteredReference):
    if not isinstance(acceptance.metadata, AcceptanceMetadata):
        raise TaskBoundaryError("verification_asset_revision_unsupported")
    if (acceptance.metadata.method_ref != method.reference
            or acceptance.metadata.acceptance_mode != spec.acceptance_mode
            or acceptance.metadata.required_check_ids != spec.expected_check_ids):
        raise TaskBoundaryError("verification_asset_revision_unsupported")


def read_verification_assets(connection, project_id, candidate, build=None):
    acceptance, method = read_verification_asset_records(connection, project_id, candidate)
    if build is None:
        from modules.builds.queries import read_build_intent

        _, build = read_build_intent(connection, candidate.build_operation_id)
    spec = verification_spec(build)
    check_verification_asset_records(spec, acceptance, method)
    return spec, acceptance, method


def report_evidence_ref(report: VerificationReport):
    metadata = EvidenceMetadata(
        evidence=report.evidence, role="verification",
        check_ids=report.expected_check_ids, acceptance_assets_ref=report.acceptance_assets_ref,
    )
    return candidate_reference("evidence", report.report_id, VERIFICATION_SCHEMA, "integration", metadata)


def _node_phase(spec: VerificationSpec, phase: str, result: NodePhase) -> CollectedPhase:
    if result.phase != phase or result.asset_bundle_digest != spec.bundle_digest:
        raise TaskBoundaryError("runner_check_phase_mismatch")
    if phase not in spec.phases:
        raise TaskBoundaryError("runner_check_phase_mismatch")
    phase_expected = set(spec.phase_check_ids(phase) or spec.expected_check_ids)
    passed_set = set(result.passed_check_ids)
    failed_set = set(result.failed_check_ids)
    if (len(passed_set) != len(result.passed_check_ids)
            or len(failed_set) != len(result.failed_check_ids)
            or passed_set & failed_set):
        raise TaskBoundaryError("runner_check_ids_mismatch")
    reported = passed_set | failed_set
    if not reported <= phase_expected:
        raise TaskBoundaryError("runner_check_ids_mismatch")
    if result.checks:
        check_ids = [item.check_id for item in result.checks]
        if len(set(check_ids)) != len(check_ids) or not set(check_ids) <= phase_expected:
            raise TaskBoundaryError("runner_check_ids_mismatch")
        detail_passed = {item.check_id for item in result.checks if item.status == "passed"}
        detail_failed = {item.check_id for item in result.checks if item.status in {"failed", "error"}}
        if detail_passed != passed_set or detail_failed != failed_set:
            raise TaskBoundaryError("runner_check_ids_mismatch")
    errors = result.integrity_errors
    if not errors:
        if reported != phase_expected:
            errors = ("verification_check_set_incomplete",)
        elif not result.output_digest:
            errors = ("verification_output_invalid",)
        elif (not result.failed_check_ids and result.exit_code not in (0, None)) or (
            result.failed_check_ids and result.exit_code == 0
        ):
            errors = ("verification_exit_code_mismatch",)
    # 阶段完成时间以 Hub 收到结果的时间为准，避免跨机器时钟偏差。
    return CollectedPhase(
        phase=phase,
        spec=spec,
        passed_check_ids=result.passed_check_ids,
        failed_check_ids=result.failed_check_ids,
        checks=result.checks,
        integrity_errors=errors,
        exit_code=result.exit_code,
        output_digest=result.output_digest or "",
        observed_at=datetime.now(UTC),
        failure_detail=result.failure_detail,
        stdout_tail=result.stdout_tail,
        stderr_tail=result.stderr_tail,
    )


class VerificationApplication:
    def __init__(self, engine, control_engine, repository=None):
        self.engine, self.control_engine, self.repository = engine, control_engine, repository

    def run_phase(self, actor, task_id, request: VerificationPhaseRequest, *, base_url=None, idempotency_key,
                  timeout_seconds=300, instance=None, checks=None):
        """执行并归档单个通用验收阶段；若已有未结束记录，不自动重跑。"""
        with UnitOfWork(self.engine) as uow:
            task, authorization, command, existing = _prepare(uow, actor, task_id, request, idempotency_key)
            if existing is not None:
                phase_id = "verification-phase-" + existing.envelope.command_id
                candidate = read_candidate_record(uow.connection, task, request.candidate_id)
                candidate_operation_access(uow, actor, task, candidate.build_operation_id)
                result = _event(uow.connection, phase_id, "verification.phase_finished", VerificationPhase)
                if result is None:
                    raise TaskBoundaryError("verification_phase_outcome_unknown", object_ids=(phase_id,))
                return result
            require_ordinary_progress(
                uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision,
            )
            candidate = read_candidate_record(uow.connection, task, request.candidate_id)
            candidate_operation_access(uow, actor, task, candidate.build_operation_id)
            if (candidate.control_revision != task["control_revision"]
                    or candidate.input_validity_revision != task["input_validity_revision"]
                    or current_candidate_input(uow.connection, task) != reference_key(
                        task["project_id"], candidate.source_input_set_ref)):
                raise TaskBoundaryError("verification_candidate_not_current")
            spec, _, _ = read_verification_assets(uow.connection, task["project_id"], candidate)
            if request.phase not in spec.phases:
                raise TaskBoundaryError("verification_phase_mismatch")
            setup = read_registered_reference(uow.connection, task["project_id"], request.setup_evidence_ref)
            proof = setup.metadata
            expected_target = delivery_digest({
                "base_url": base_url,
                "phase": request.phase,
                "candidate_id": candidate.candidate_id,
                "input_set_digest": candidate.input_set.set_digest,
            })
            if (read_fact_source(uow.connection, task["project_id"], setup.source_id).purpose != "product"
                    or not isinstance(proof, EvidenceMetadata) or proof.evidence.result != "passed"
                    or proof.evidence.subject_ref != candidate_reference(
                        "candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
                    or proof.evidence.input_set_ref != candidate_reference(
                        "input_set", candidate.input_set.input_set_id, candidate.schema_revision,
                        "integration", candidate.input_set)
                    or proof.evidence.environment_ref != candidate.environment_ref
                    or request.phase not in proof.evidence.support_scope or proof.fact_digest != expected_target):
                raise TaskBoundaryError("verification_setup_evidence_mismatch")
            phase_id = "verification-phase-" + command.command_id
            _append(uow, command.command_id, task, None, "verification.phase_started", request, correlation_id=phase_id)
            save_result(uow.connection, command, request, status_code=202, authorization=authorization.envelope)

        if checks is not None:
            collected = _node_phase(spec, request.phase, checks.send("collect", request.phase))
        else:
            try:
                collected = collect_candidate_phase(
                    spec, phase=request.phase, base_url=base_url,
                    timeout_seconds=timeout_seconds, instance=instance,
                )
            except (TaskBoundaryError, ValueError):
                collected = CollectedPhase(
                    phase=request.phase, spec=spec, passed_check_ids=(), failed_check_ids=(), checks=(),
                    integrity_errors=("verification_execution_unavailable",),
                    exit_code=None, output_digest="", observed_at=datetime.now(UTC),
                )
        result = VerificationPhase(
            phase_id=phase_id, project_id=task["project_id"], task_id=task_id,
            candidate_id=candidate.candidate_id, round_id=request.round_id, phase=request.phase,
            setup_evidence_ref=request.setup_evidence_ref, asset_bundle_digest=collected.spec.bundle_digest,
            passed_check_ids=collected.passed_check_ids, failed_check_ids=collected.failed_check_ids,
            checks=collected.checks, failure_detail=collected.failure_detail,
            integrity_errors=collected.integrity_errors, exit_code=collected.exit_code,
            output_digest=collected.output_digest or None,
            stdout_tail=collected.stdout_tail, stderr_tail=collected.stderr_tail,
            observed_at=collected.observed_at,
        )
        with UnitOfWork(self.engine) as uow:
            current, _ = lock_task_access(uow, actor, task_id, "fact.archive")
            _append(
                uow, command.command_id, current, phase_id, "verification.phase_finished",
                result, correlation_id=phase_id,
            )
        return result

    def finalize(self, actor, task_id, request: FinalizeVerificationRequest, *, idempotency_key):
        with UnitOfWork(self.engine) as uow:
            task, authorization, command, existing = _prepare(uow, actor, task_id, request, idempotency_key)
            if existing is not None:
                report = VerificationReport.model_validate(existing.result)
                candidate_operation_access(uow, actor, task, report.build_operation_id)
                return report
            check_task_revisions(
                task, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision,
            )
            candidate = read_candidate_record(uow.connection, task, request.candidate_id)
            candidate_operation_access(uow, actor, task, candidate.build_operation_id)
            from modules.builds.queries import read_build_intent

            _, build = read_build_intent(uow.connection, candidate.build_operation_id)
            spec, acceptance, method = read_verification_assets(uow.connection, task["project_id"], candidate, build)
            phases: list[VerificationPhase] = []
            errors: list[str] = []
            for phase_id in request.phase_ids:
                phase = _event(uow.connection, phase_id, "verification.phase_finished", VerificationPhase)
                if phase is None:
                    errors.append("verification_phase_unfinished")
                    continue
                if (phase.project_id != task["project_id"] or phase.task_id != task_id
                        or phase.candidate_id != candidate.candidate_id or phase.round_id != request.round_id):
                    raise TaskBoundaryError("verification_phase_binding_mismatch")
                phases.append(phase)
                errors.extend(phase.integrity_errors)
                if phase.asset_bundle_digest != spec.bundle_digest:
                    errors.append("verification_asset_bundle_changed")
            if len({p.phase for p in phases}) != len(phases):
                errors.append("verification_duplicate_phase")
            passed = {item for phase in phases for item in phase.passed_check_ids}
            failed = {item for phase in phases for item in phase.failed_check_ids}
            expected = set(spec.expected_check_ids)
            missing = expected - passed - failed
            result = (
                "failed" if failed else
                "not_run" if not phases and not errors else
                "unknown" if errors or missing or any(p.exit_code not in (0, None) for p in phases) else
                "passed"
            )
            report_id = "verification-" + command.command_id
            source_ref = candidate_reference(
                "source", "candidate-source-" + candidate.candidate_id,
                build.fixed_inputs.candidate.candidate_commit, "integration",
                SourceMetadata(commit=build.fixed_inputs.candidate.candidate_commit),
            )
            refs = (
                *candidate.input_set.references, source_ref,
                candidate_reference("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate),
                *(phase.setup_evidence_ref for phase in phases),
            )
            refs = tuple({ref.model_dump_json(): ref for ref in refs}.values())
            digest = input_set_digest(refs)
            inputs = InputSet(input_set_id="verification-inputs-" + digest[7:], references=refs, set_digest=digest)
            evidence = EvidenceRecord(
                evidence_id=report_id,
                subject_ref=candidate_reference("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate),
                input_set_ref=candidate_reference("input_set", inputs.input_set_id, VERIFICATION_SCHEMA, "integration", inputs),
                method_ref=method.reference, environment_ref=candidate.environment_ref,
                result=result, observed_at=datetime.now(UTC), support_scope=verification_scope(spec),
            )
            report = VerificationReport(
                report_id=report_id, project_id=task["project_id"], task_id=task_id,
                candidate_id=candidate.candidate_id, build_operation_id=candidate.build_operation_id,
                round_id=request.round_id, source_input_set_ref=candidate.source_input_set_ref,
                source_ref=source_ref, input_set=inputs, control_revision=candidate.control_revision,
                input_validity_revision=candidate.input_validity_revision,
                acceptance_assets_ref=acceptance.reference, asset_bundle_digest=spec.bundle_digest,
                expected_check_ids=spec.expected_check_ids,
                passed_check_ids=tuple(sorted(passed - failed)),
                failed_check_ids=tuple(sorted(failed)),
                missing_check_ids=tuple(sorted(missing)),
                integrity_errors=tuple(sorted(set(errors))),
                phases=tuple(phases), evidence=evidence,
            )
            _append(uow, command.command_id, task, report_id, "verification.reported", report)
            metadata = EvidenceMetadata(
                evidence=evidence, role="verification", check_ids=report.expected_check_ids,
                acceptance_assets_ref=acceptance.reference,
            )
            registered = RegisteredReference(
                project_id=task["project_id"], registration_id=report_id,
                source_id=request.source_id, source_record_id=report_id, reference=report_evidence_ref(report),
                metadata=metadata, observed_at_utc=evidence.observed_at,
            )
            register_reference(
                uow.connection, registered, source_bytes=rfc8785.dumps(metadata.model_dump(mode="json")),
                authorization=authorization.envelope,
            )
            project_id = task["project_id"]
            dep_refs = (*inputs.references, candidate.source_input_set_ref)
            # _prepare 持有与作废操作相同的项目策略锁。
            invalidated = uow.connection.scalar(select(event_log.c.event_id).where(
                event_log.c.project_id == project_id, event_log.c.event_type == "verification.invalidated",
                event_log.c.payload["producer_ref"].in_([ref.model_dump(mode="json") for ref in dep_refs]),
            ).limit(1))
            applicability = "needs_review" if invalidated is not None else "valid"
            keys = {reference_key(project_id, ref) for ref in dep_refs}
            uow.connection.execute(insert(verification_dependencies), [
                dict(report_id=report_id, producer_key=key, task_id=task_id, applicability=applicability)
                for key in sorted(keys)
            ])
            save_result(uow.connection, command, report, status_code=201, authorization=authorization.envelope)
            return report

    def generate_report(self, actor, task_id, request: FinalizeVerificationRequest,
                        *, idempotency_key) -> VerificationPublication:
        """归档验收报告并按当前有效状态生成可读版本。"""
        report = self.finalize(actor, task_id, request, idempotency_key=idempotency_key)
        return publish_verification(self.query(actor, task_id, report.report_id))

    def accept(self, actor, task_id, request, *, idempotency_key):
        """选定当前正式验收报告；工作项验收仍单独记录。"""
        from modules.integration.validity import require_verified_report

        with UnitOfWork(self.engine) as uow:
            task, authorization = lock_task_access(uow, actor, task_id, "task.command")
            resource = task_resource(task)
            intent = CommandIntent(
                request_schema_revision="verification-accept-r1", caller=actor.principal,
                scope=resource.scope, target=resource.target_scope, action="task.command",
                expected_resource_revision=request.expected_version,
            )
            command = CommandEnvelope(
                **intent.model_dump(), command_id=uuid4().hex, idempotency_key=idempotency_key,
                request_digest=request_digest(intent, request),
            )
            existing = lock_and_get(uow.connection, command)
            if existing is not None:
                return VerificationSelection.model_validate(existing.result)
            require_ordinary_progress(
                uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision,
            )
            view = require_verified_report(uow.connection, task, request.report_id)
            candidate_operation_access(uow, actor, task, view.report.build_operation_id)
            context = TaskCommandContext(uow, actor, task, authorization, command)
            update_task(context)
            result = VerificationSelection(
                command_id=command.command_id, task_id=task_id,
                version=context.task["version"], report_id=request.report_id,
            )
            append_event(
                uow.connection, command_id=command.command_id, project_id=task["project_id"],
                aggregate_kind="task", aggregate_id=task_id, aggregate_version=result.version,
                event_id="verification-selection-" + command.command_id, event_type="verification.accepted",
                schema_version=VERIFICATION_SCHEMA, payload=result,
            )
            save_result(uow.connection, command, result, status_code=200, authorization=authorization.envelope)
            return result

    def query(self, actor, task_id, report_id):
        from modules.integration.validity import verification_view

        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            view = verification_view(uow.connection, task, report_id)
            candidate_operation_access(uow, actor, task, view.report.build_operation_id)
            return view

    def list_reports(self, actor, task_id) -> VerificationListView:
        from modules.integration.validity import verification_view

        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            rows = uow.connection.execute(
                select(event_log.c.event_id, event_log.c.payload)
                .where(
                    event_log.c.project_id == task["project_id"],
                    event_log.c.event_type == "verification.reported",
                    event_log.c.payload["task_id"].astext == task_id,
                )
                .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc())
                .limit(128)
            ).mappings().all()
            items: list[VerificationSummaryItem] = []
            for row in rows:
                try:
                    view = verification_view(uow.connection, task, row["event_id"])
                    candidate_operation_access(uow, actor, task, view.report.build_operation_id)
                except TaskBoundaryError:
                    continue
                items.append(VerificationSummaryItem(
                    report_id=view.report.report_id,
                    candidate_id=view.report.candidate_id,
                    round_id=view.report.round_id,
                    result=view.report.evidence.result,
                    applicability=view.applicability,
                    usable=view.usable,
                    reason_code=view.reason_code,
                    evidence_ref=view.evidence_ref,
                    passed_count=len(view.report.passed_check_ids),
                    failed_count=len(view.report.failed_check_ids),
                    observed_at=view.report.evidence.observed_at,
                ))
            return VerificationListView(items=tuple(items))
