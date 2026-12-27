"""面向验收 Agent 的上下文构造与受控工具网关。"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from pydantic_ai.exceptions import ToolFailed
from sqlalchemy import select

from database.commands import CommandConflict, commands, get_by_id
from database.uow import UnitOfWork
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.records import read_registered_reference, reference_key
from modules.builds.queries import read_build_intent
from modules.identity.actors import actor_for_command
from modules.common.errors import IdentityError
from modules.integration.candidate_read import read_current_candidate_spec
from modules.integration.candidates import current_candidate_input, candidate_operation_access, read_candidate_record, candidate_reference
from modules.integration.validity import verification_view
from modules.integration.verification import (
    VerificationApplication,
    VerificationSpec,
    read_verification_assets,
    check_verification_asset_records,
    read_verification_asset_records,
    verification_phases,
    verification_spec,
)
from modules.integration.verification_readable import verification_headline, verification_report_path
from modules.sync.tables import event_log
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.references import EngineeringRef
from packages.contracts.integration.candidates import FixedCandidateRecord
from packages.contracts.integration.verification import (
    FinalizeVerificationRequest,
    MAX_VERIFICATION_PHASES,
    Phase,
    VerificationPhase,
    VerificationPhaseRequest,
)
from packages.contracts.tasks.facts import RegisteredReference
from modules.common.errors import RunDisqualified
from modules.agent_runtime.admission import current_run
from modules.common.text_safety import safe_context_text


@dataclass(frozen=True, slots=True)
class VerificationContextSpec:
    candidate: FixedCandidateRecord
    candidate_commit: str
    round_id: str
    acceptance: RegisteredReference
    method: RegisteredReference
    spec: VerificationSpec
    prepared_phase: Phase | None
    setup_evidence_ref: EngineeringRef | None


def read_verification_candidate_in_uow(uow, actor, task, request):
    binding = request.context.verification or request.context.review
    candidate = read_candidate_record(uow.connection, task, binding.candidate_id)
    lock_task_access(uow, actor, task["task_id"], "resource.read")
    candidate_operation_access(uow, actor, task, candidate.build_operation_id)
    if (candidate.source_input_set_ref != request.context.input_set_ref
            or candidate.control_revision != task["control_revision"]
            or candidate.input_validity_revision != task["input_validity_revision"]
            or current_candidate_input(uow.connection, task) != reference_key(task["project_id"], candidate.source_input_set_ref)
            or any(ref not in candidate.input_set.references for ref in (
                request.context.requirement_ref, request.context.acceptance_assets_ref, request.context.source_ref))):
        raise TaskBoundaryError("agent_verification_candidate_not_current")
    _, build = read_build_intent(uow.connection, candidate.build_operation_id)
    if (build.project_id != candidate.project_id or build.task_id != candidate.task_id
            or build.fixed_inputs.candidate.binding.work_item_id != request.context.work_item_id
            or build.control_revision != candidate.control_revision
            or build.input_validity_revision != candidate.input_validity_revision
            or build.fixed_inputs.source_input_set_ref != candidate.source_input_set_ref):
        raise TaskBoundaryError("agent_verification_candidate_not_current")
    return candidate, build


def read_bound_candidate_page(engine, run_id, role, reader, name, query):
    """在事务外读取当前 Run 绑定的候选文件页，读取后重新核对绑定。"""
    def resolve():
        with UnitOfWork(engine) as uow:
            task, _, run, request, _ = current_run(uow, run_id)
            context = request.context.verification if role == "verifier" else request.context.review
            if request.policy.role != role or context is None:
                raise TaskBoundaryError("agent_role_tool_not_allowed")
            actor = actor_for_command(uow, run["source_command_id"])
            candidate, build = read_verification_candidate_in_uow(uow, actor, task, request)
            spec = read_current_candidate_spec(uow.connection, task, build.fixed_inputs)
            return candidate, build, spec

    binding = resolve()
    if reader is None:
        raise TaskBoundaryError("agent_verification_candidate_reader_unavailable" if role == "verifier"
                                else "agent_review_candidate_reader_unavailable")
    _, _, spec = binding
    try:
        page = reader(spec, name, query)
    finally:
        if resolve() != binding:
            raise TaskBoundaryError("candidate_read_binding_mismatch")
    return page


def load_verification_context_in_uow(uow, actor, task, request):
    """在事务内解析候选、已登记验收元数据和通用验收规格。"""
    candidate, build = read_verification_candidate_in_uow(uow, actor, task, request)
    acceptance, method = read_verification_asset_records(uow.connection, task["project_id"], candidate)
    spec_obj = verification_spec(build)
    binding = request.context.verification
    setup = binding.setup
    spec = VerificationContextSpec(
        candidate=candidate,
        candidate_commit=build.fixed_inputs.candidate.candidate_commit,
        round_id=binding.round_id,
        acceptance=acceptance,
        method=method,
        spec=spec_obj,
        prepared_phase=setup.phase if setup else None,
        setup_evidence_ref=setup.setup_evidence_ref if setup else None,
    )
    return candidate, build, spec


def render_verification_context(context_spec: VerificationContextSpec, repository=None):
    """核对已登记验收元数据并返回给验收 Agent 的上下文。"""
    _ = repository
    acceptance, method, spec = context_spec.acceptance, context_spec.method, context_spec.spec
    check_verification_asset_records(spec, acceptance, method)
    setup_evidence_ref = context_spec.setup_evidence_ref
    return {
        "candidate": context_spec.candidate.model_dump(mode="json"),
        "candidate_commit": context_spec.candidate_commit,
        "round_id": context_spec.round_id,
        "acceptance_mode": spec.acceptance_mode,
        "acceptance": acceptance.metadata.model_dump(mode="json"),
        "method": {
            "reference": method.reference.model_dump(mode="json"),
            "content": method.metadata.model_dump(mode="json"),
        },
        "expected_check_ids": spec.expected_check_ids,
        "phases": verification_phases(spec),
        "prepared_phase": context_spec.prepared_phase,
        "setup_evidence_ref": setup_evidence_ref.model_dump(mode="json") if setup_evidence_ref else None,
    }


def verification_summary(view, *, human_summary=None):
    report = view.report
    return {
        "human_summary": human_summary if human_summary is not None else verification_headline(view),
        "readable_report_path": verification_report_path(view) + "/markdown",
        "report_id": report.report_id,
        "candidate_id": report.candidate_id,
        "candidate_commit": report.source_ref.revision,
        "round_id": report.round_id,
        "input_set_ref": candidate_reference(
            "input_set", report.input_set.input_set_id,
            report.schema_revision, "integration", report.input_set,
        ).model_dump(mode="json"),
        "environment_ref": report.evidence.environment_ref.model_dump(mode="json"),
        "method_ref": report.evidence.method_ref.model_dump(mode="json"),
        "evidence_ref": view.evidence_ref.model_dump(mode="json"),
        "result": report.evidence.result,
        "applicability": view.applicability,
        "usable": view.usable,
        "expected_check_ids": report.expected_check_ids,
        "passed_check_ids": report.passed_check_ids,
        "failed_check_ids": report.failed_check_ids,
        "missing_check_ids": report.missing_check_ids,
        "integrity_errors": report.integrity_errors,
        "phases": [
            {
                "phase_id": phase.phase_id,
                "phase": phase.phase,
                "exit_code": phase.exit_code,
                "output_digest": phase.output_digest,
                "observed_at": phase.observed_at.isoformat(),
                "failure_detail": phase.failure_detail,
                "checks": [item.model_dump(mode="json") for item in phase.checks],
                "stdout_tail": phase.stdout_tail,
                "stderr_tail": phase.stderr_tail,
            }
            for phase in report.phases
        ],
    }


def resolve_verification_handoff_in_uow(uow, run, request, handoff):
    if handoff["reason"] != "agent_verification_report_ready":
        return
    actor = actor_for_command(uow, run["source_command_id"])
    task, _ = lock_task_access(uow, actor, request.runtime_input.task_id, "resource.read")
    candidate, _ = read_verification_candidate_in_uow(uow, actor, task, request)
    view = verification_view(uow.connection, task, handoff["report_id"])
    candidate_operation_access(uow, actor, task, view.report.build_operation_id)
    if (view.report.candidate_id != candidate.candidate_id
            or view.report.round_id != request.context.verification.round_id
            or view.applicability != "valid"):
        raise TaskBoundaryError("agent_verification_report_binding_mismatch")
    handoff["verification"] = verification_summary(view)


def verification_handoff(output, stop_reason):
    if output is None and stop_reason is None:
        return None
    return {
        "reason": stop_reason or "agent_verification_" + output.reason,
        "summary": safe_context_text(output.summary) if output else "验收执行在记录边界处停止。",
        "next_action": safe_context_text(output.next_action) if output else "请先检查已提交记录和原验收步骤状态再继续。",
        "report_id": output.report_id if output else None,
    }


def _read_finished_phase(connection, project_id: str, phase_id: str | None) -> VerificationPhase | None:
    if not phase_id:
        return None
    payload = connection.scalar(
        select(event_log.c.payload)
        .where(
            event_log.c.project_id == project_id,
            event_log.c.correlation_id == phase_id,
            event_log.c.event_type == "verification.phase_finished",
        )
        .order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc())
        .limit(1)
    )
    return VerificationPhase.model_validate(payload) if payload is not None else None


def load_interrupted_verification_result_in_uow(uow, actor, task, request, call, action: str):
    """中断恢复时核对原有验收工具调用，不自动重跑结果不明的阶段。"""
    binding = request.context.verification
    if binding is None or action not in request.context.tool_names:
        return None
    if action == "verification.run_phase":
        phase_name = call.args_as_dict().get("phase")
        if not isinstance(phase_name, str) or not phase_name:
            return ToolFailed("tool_execution_interrupted: previous verification.run_phase arguments invalid")
        started = uow.connection.execute(select(event_log).where(
            event_log.c.project_id == task["project_id"],
            event_log.c.event_type == "verification.phase_started",
            event_log.c.payload["candidate_id"].astext == binding.candidate_id,
            event_log.c.payload["round_id"].astext == binding.round_id,
            event_log.c.payload["phase"].astext == phase_name,
        ).order_by(event_log.c.created_at.desc(), event_log.c.event_id.desc()).limit(1)).mappings().one_or_none()
        if started is None:
            return ToolFailed(
                f"tool_execution_interrupted: previous verification.run_phase ({phase_name}) did not start; retry if still needed"
            )
        phase = _read_finished_phase(uow.connection, task["project_id"], started["correlation_id"])
        if phase is None:
            return {"status": "unknown", "code": "verification_phase_outcome_unknown"}
        return phase.model_dump(mode="json")

    if action == "verification.finalize":
        identity = "\n".join((request.runtime_input.session_id, binding.candidate_id, binding.round_id, "finalize"))
        key = "agent-verification-" + sha256(identity.encode("utf-8")).hexdigest()
        previous_id = uow.connection.scalar(select(commands.c.command_id).where(
            commands.c.idempotency_key == key,
            commands.c.project_id == task["project_id"],
            commands.c.resource_kind == "task",
            commands.c.resource_id == task["task_id"],
            commands.c.caller_kind == actor.principal.kind,
            commands.c.subject_id == actor.principal.subject_id,
            commands.c.delegator_id == actor.principal.delegator_id,
        ).limit(1))
        if previous_id is None:
            return ToolFailed("tool_execution_interrupted: previous verification.finalize did not commit; retry if still needed")
        previous = get_by_id(uow.connection, previous_id)
        report_id = previous.result.get("report_id") if isinstance(previous.result, dict) else None
        if not isinstance(report_id, str) or not report_id:
            return ToolFailed("tool_execution_interrupted: previous verification.finalize receipt unreadable")
        view = verification_view(uow.connection, task, report_id)
        return verification_summary(view)
    return None


class VerificationGateway:
    def __init__(self, engine, repository, reader):
        self.engine, self.repository, self.reader = engine, repository, reader
        self.application = VerificationApplication(engine, engine, repository)

    def call(self, run_id, tool_call_id, name, query):
        try:
            if name.startswith("candidate."):
                return read_bound_candidate_page(self.engine, run_id, "verifier", self.reader, name, query)
            with UnitOfWork(self.engine) as uow:
                task, _, run, request, now = current_run(uow, run_id)
                if request.context.verification is None or request.policy.role != "verifier":
                    raise TaskBoundaryError("agent_role_tool_not_allowed")
                actor = actor_for_command(uow, run["source_command_id"])
                candidate, build = read_verification_candidate_in_uow(uow, actor, task, request)
                binding = request.context.verification
                if name == "verification.result":
                    view = verification_view(uow.connection, task, query.report_id)
                    if view.report.candidate_id != candidate.candidate_id or view.report.round_id != binding.round_id:
                        raise TaskBoundaryError("agent_verification_report_binding_mismatch")
                    return verification_summary(view)
                lock_task_access(uow, actor, task["task_id"], "fact.archive")
                spec, acceptance, _ = read_verification_assets(uow.connection, task["project_id"], candidate, build)
                revisions = dict(
                    expected_version=task["version"],
                    expected_control_revision=task["control_revision"],
                    expected_input_validity_revision=task["input_validity_revision"],
                    candidate_id=candidate.candidate_id,
                    round_id=binding.round_id,
                    source_id=acceptance.source_id,
                )
                events = uow.connection.execute(select(event_log).where(
                    event_log.c.project_id == task["project_id"],
                    event_log.c.event_type.in_(("verification.phase_started", "verification.phase_finished")),
                    event_log.c.payload["candidate_id"].astext == candidate.candidate_id,
                    event_log.c.payload["round_id"].astext == binding.round_id,
                )).mappings().all()
                identity = "\n".join((
                    request.runtime_input.session_id, candidate.candidate_id, binding.round_id,
                    query.phase if name == "verification.run_phase" else "finalize",
                ))
                key = "agent-verification-" + sha256(identity.encode("utf-8")).hexdigest()
                if name == "verification.run_phase":
                    setup = binding.setup
                    if setup is None or query.phase != setup.phase:
                        raise TaskBoundaryError("agent_verification_phase_not_prepared")
                    started = [
                        row for row in events
                        if row["event_type"] == "verification.phase_started"
                        and row["payload"]["phase"] == query.phase
                    ]
                    if started:
                        original = VerificationPhaseRequest.model_validate(started[0]["payload"])
                        if original.setup_evidence_ref != setup.setup_evidence_ref:
                            raise TaskBoundaryError("agent_verification_round_requires_new_identity")
                        phase = _read_finished_phase(
                            uow.connection, task["project_id"], started[0]["correlation_id"],
                        )
                        if phase is None:
                            raise TaskBoundaryError("verification_phase_outcome_unknown")
                        return phase.model_dump(mode="json")
                    order = verification_phases(spec)
                    if query.phase not in order:
                        raise TaskBoundaryError("agent_verification_phase_not_prepared")
                    finished = {
                        row["payload"]["phase"]: VerificationPhase.model_validate(row["payload"])
                        for row in events if row["event_type"] == "verification.phase_finished"
                    }
                    preceding = order[:order.index(query.phase)]
                    if any(phase not in finished for phase in preceding):
                        raise TaskBoundaryError("agent_verification_preceding_phase_required")
                    if preceding:
                        proof = read_registered_reference(uow.connection, task["project_id"], setup.setup_evidence_ref)
                        if proof.metadata.evidence.observed_at <= finished[preceding[-1]].observed_at:
                            raise TaskBoundaryError("agent_verification_setup_predates_preceding_phase")
                    timeout_seconds = (
                        300
                        if run["deadline_at"] is None
                        else min(300, max(0, (run["deadline_at"] - now).total_seconds()))
                    )
                    phase_request = VerificationPhaseRequest(
                        **revisions, phase=query.phase, setup_evidence_ref=setup.setup_evidence_ref,
                    )
                else:
                    phase_ids = tuple(sorted({row["correlation_id"] for row in events if row["correlation_id"]}))
                    if len(phase_ids) > MAX_VERIFICATION_PHASES:
                        raise TaskBoundaryError("agent_verification_round_requires_new_identity")
                    final_request = FinalizeVerificationRequest(**revisions, phase_ids=phase_ids)

            # 实际检查在准入事务关闭后执行。
            if name == "verification.run_phase":
                phase = self.application.run_phase(
                    actor, task["task_id"], phase_request,
                    base_url=setup.base_url, idempotency_key=key, timeout_seconds=timeout_seconds,
                )
                return phase.model_dump(mode="json")
            publication = self.application.generate_report(actor, task["task_id"], final_request, idempotency_key=key)
            return verification_summary(publication.view, human_summary=publication.summary)
        except RunDisqualified:
            raise
        except (TaskBoundaryError, IdentityError, WorkspaceFileError) as error:
            return {
                "status": "unknown" if error.code == "verification_phase_outcome_unknown" else "rejected",
                "code": error.code,
            }
        except CommandConflict:
            return {"status": "rejected", "code": "agent_verification_round_requires_new_identity"}
