"""Task completion eligibility and cancellation ownership projections."""

from datetime import UTC, datetime

from packages.contracts.common.references import EngineeringRef
from packages.contracts.identity.auth import (
    CommandEnvelope,
    CommandIntent,
    Principal,
    ResourceScope,
    request_digest,
)
from packages.contracts.tasks.control import (
    TASK_CONTROL_SCHEMA,
    CancellationTarget,
    CompletionBasis,
    CurrentTaskAccess,
    HumanTestCompletionFact,
    TaskControlCommand,
    TaskControlFacts,
    TaskControlRequest,
    cancellation_route,
    decide_completion,
)
from packages.contracts.tasks.requests import (
    AcceptWorkItemResultRequest,
    TaskDeclaration,
    TaskWorkflowPolicy,
    resolve_workflow_stages,
)

DIGEST = "sha256:" + "a" * 64


def _ref(kind: str, revision: str = "r1") -> EngineeringRef:
    return EngineeringRef(kind=kind, object_id=kind, revision=revision, authority="hub",
                          digest=DIGEST, digest_algorithm="sha256")


def run_checks() -> dict[str, bool]:
    person = Principal(kind="human", subject_id="person")
    scope = ResourceScope(project_id="project", resource_kind="task", resource_id="task")
    request = TaskControlRequest(action="complete_task", expected_control_revision=5,
                                 expected_input_validity_revision=7)
    intent = CommandIntent(request_schema_revision=TASK_CONTROL_SCHEMA, caller=person, scope=scope,
                           target=scope, action="task.command", expected_resource_revision=3)
    envelope = CommandEnvelope(**intent.model_dump(), command_id="command", idempotency_key="key",
                               request_digest=request_digest(intent, request))
    command = TaskControlCommand(envelope=envelope, request=request)
    access = CurrentTaskAccess(
        command_id="command", caller=person, scope=scope, task_id="task", action="complete_task",
        authorization_decision_id="decision", permission_revision=2, command_allowed=True,
        report_read_allowed=True,
    )
    basis = CompletionBasis(
        requirement_ref=_ref("requirement"), acceptance_assets_ref=_ref("acceptance_assets"),
        final_candidate_ref=_ref("candidate"), integrated_source_ref=_ref("source", "a" * 40),
        input_set_ref=_ref("input_set"), input_validity_revision=7, required_check_ids=("acceptance",),
        required_evidence_refs=(_ref("evidence"),),
        human_test=HumanTestCompletionFact(policy_ref=_ref("policy"), policy_current=True),
    )
    facts = TaskControlFacts(
        task_id="task", state="active", version=3, control_revision=5, input_validity_revision=7,
        basis=basis, input_current=True, required_work_items_accepted=True,
        required_acceptance_satisfied=True, evidence_current=True, required_waits_satisfied=True,
        operation_set_current=True,
    )
    assert decide_completion(command, facts, access).outcome == "completion_eligible"
    stale = facts.model_copy(update={"input_current": False})
    assert decide_completion(command, stale, access).code == "input_not_current"

    shared = CancellationTarget(object_kind="operation", object_id="op", owner_kind="shared", owner_id="other")
    independent = CancellationTarget(object_kind="release", object_id="release", owner_kind="independent",
                                     owner_id="release-owner")
    assert cancellation_route("task", shared) == "detach_subscription"
    assert cancellation_route("task", independent) == "independent_control"

    # 校验单任务流程策略规范化、非法组合拦截与旧数据向后兼容。
    default_wf = TaskWorkflowPolicy()
    assert (default_wf.mode, default_wf.after_code, default_wf.run_build,
            default_wf.run_acceptance, default_wf.release_mode) == ("full", "merge", True, True, "inherit")
    code_only_wf = TaskWorkflowPolicy(mode="code_only")
    assert (code_only_wf.run_build, code_only_wf.run_acceptance, code_only_wf.release_mode) == (False, False, "manual")
    assert TaskWorkflowPolicy.model_validate(code_only_wf.model_dump(mode="json")) == code_only_wf
    assert TaskWorkflowPolicy(mode="code_only", run_build=True).run_build is True
    assert TaskWorkflowPolicy(mode="code_only", run_acceptance=True).run_build is True
    keep_wf = TaskWorkflowPolicy(mode="code_only", after_code="keep_candidate")
    assert (keep_wf.release_mode, keep_wf.run_build, keep_wf.run_acceptance) == ("manual", False, False)
    for bad_kwargs in (
        {"mode": "code_only", "run_build": False, "run_acceptance": True},
        {"mode": "code_only", "after_code": "keep_candidate", "release_mode": "pack_only"},
        {"mode": "code_only", "after_code": "keep_candidate", "release_mode": "deploy"},
        {"mode": "full", "run_build": False, "run_acceptance": False, "release_mode": "pack_only"},
        {"mode": "full", "release_mode": "manual", "deployment_binding_ids": ("b1",)},
        {"mode": "full", "release_mode": "deploy", "deployment_binding_ids": ("b1", "b1")},
    ):
        try:
            TaskWorkflowPolicy(**bad_kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected validation error for {bad_kwargs}")

    legacy_decl_raw = {
        "title": "旧声明", "goal": "验证无 workflow 字段回退默认 full",
        "requirement_ref": _ref("requirement").model_dump(mode="json"),
        "acceptance_assets_ref": _ref("acceptance_assets").model_dump(mode="json"),
        "source_ref": _ref("source", "a" * 40).model_dump(mode="json"),
        "source_prefix": None,
        "target_branch": None,
        "budget": {"amount": "1", "currency": "USD"},
        "resource_scope_ref": _ref("policy").model_dump(mode="json"),
        "human_test_policy_ref": _ref("policy").model_dump(mode="json"),
    }
    legacy_decl = TaskDeclaration.model_validate(legacy_decl_raw)
    assert legacy_decl.workflow == default_wf
    from modules.tasks.records import (
        completion_report_digest_matches,
        declaration_digest_matches,
        json_digest,
    )
    from packages.contracts.tasks.control import TaskCompletionReport
    legacy_decl_digest = json_digest(legacy_decl_raw)
    assert declaration_digest_matches(legacy_decl_raw, legacy_decl, legacy_decl_digest)
    tampered_decl = legacy_decl.model_copy(update={"goal": "被篡改的目标"})
    assert not declaration_digest_matches(legacy_decl_raw, tampered_decl, legacy_decl_digest)

    full_report = TaskCompletionReport(
        report_id="rep-legacy-1",
        task_id="task",
        completion_command=command,
        committed_version=4,
        committed_control_revision=6,
        committed_at_utc=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
        basis=basis,
    )
    legacy_report_raw = full_report.model_dump(mode="json")
    legacy_report_raw["basis"].pop("workflow_mode")
    legacy_report_raw["basis"].pop("completion_stage")
    legacy_report = TaskCompletionReport.model_validate(legacy_report_raw)
    legacy_report_digest = json_digest(legacy_report_raw)
    assert completion_report_digest_matches(legacy_report_raw, legacy_report, legacy_report_digest)
    tampered_report = legacy_report.model_copy(update={"committed_version": 99})
    assert not completion_report_digest_matches(legacy_report_raw, tampered_report, legacy_report_digest)
    assert basis.workflow_mode == "full" and basis.completion_stage == "integrated"
    assert resolve_workflow_stages(code_only_wf) == ("start", "develop", "merge")
    assert resolve_workflow_stages(keep_wf) == ("start", "develop")
    assert resolve_workflow_stages(default_wf, policy_release="after_acceptance") == (
        "start", "develop", "verify", "merge", "release",
    )
    AcceptWorkItemResultRequest(
        expected_version=1, expected_control_revision=1, expected_input_validity_revision=1,
        work_item_id="wi-1", expected_work_item_revision=1, expected_candidate_id="cand-1",
        candidate_only=True, input_set_ref=_ref("input_set"),
    )
    return {
        "completion_requires_current_input": True,
        "cancellation_respects_independent_ownership": True,
        "task_workflow_policy_and_backward_compat": True,
    }
