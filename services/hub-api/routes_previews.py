"""人工测试决策与预览环境生命周期 API 路由，统一走已认证命令边界。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from database.uow import UnitOfWork
from modules.tasks.command_support import lock_task_access
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import task_resource
from modules.tasks.records import read_registered_reference
from modules.builds.queries import read_build_intent
from modules.identity.authorization import authorize_current
from modules.common.errors import IdentityError
from modules.identity.policy import OWNER_ACTIONS, ROLE_ACTIONS
from modules.identity.tables import role_bindings, users
from modules.integration.candidates import read_candidate_record
from modules.integration.merge_validity import (
    build_completion_projection, latest_merged_build_entry, require_merged_build, require_merged_report,
    task_acceptance_mode, verified_final_build,
)
from modules.integration.validity import selected_verification
from modules.projects.tables import projects
from modules.sandboxes.preview_access import read_preview_environment_row
from modules.builds.preview_profiles import describe_preview_profile
from packages.contracts.common.primitives import Identifier
from packages.contracts.integration.human_tests import (
    AvailableTester,
    HumanTestCommandResult,
    HumanTestConclusionRequest,
    HumanTestOption,
    HumanTestOptions,
    HumanTestSession,
    HumanTestSessionGuard,
    StartHumanTestRequest,
)
from packages.contracts.sandboxes.previews import (
    AttachDevelopmentPreviewRequest,
    PreviewAccessRequest,
    PreviewAuthorizationRecord,
    PreviewEnvironmentControlRequest,
    PreviewEnvironmentResult,
    PreviewEnvironmentView,
    PreviewRevocationResult,
    StartCandidatePreviewRequest,
)
from packages.contracts.tasks.facts import HumanPolicyMetadata
from .auth import control_actor, get_runtime, normal_actor
from .requests import strict_body

router = APIRouter(prefix="/api", tags=["previews"])
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]
Normal = Annotated[object, Depends(normal_actor)]
Control = Annotated[object, Depends(control_actor)]

_HUMAN_OPTION_SOFT_ERRORS = {
    "project_integration_required",
    "project_integration_not_accepted",
    "integration_attempt_not_current",
    "integration_final_candidate_required",
    "integration_final_evidence_required",
    "verification_not_applicable",
    "preview_profile_not_supported",
    "preview_environment_binding_forbidden",
}


def _merged_no_acceptance_candidate(connection, task):
    """兼容 acceptance_mode == 'none'：与 HumanTestApplication.start 一致，基于已合入构建定位可测候选。"""
    if task["input_status"] != "valid" or task["cancel_requested_at"] is not None:
        return None
    if task_acceptance_mode(connection, task) != "none":
        return None
    merged_entry = latest_merged_build_entry(connection, task["task_id"])
    if merged_entry is None or merged_entry.build_operation_id is None:
        return None
    require_merged_build(connection, task, merged_entry.build_operation_id)
    bview = verified_final_build(connection, task, merged_entry, merged_entry.build_operation_id)
    declaration = read_declaration(connection, task)
    acceptance = read_registered_reference(connection, task["project_id"], declaration.acceptance_assets_ref)
    build_proj = build_completion_projection(bview, merged_entry, acceptance)
    candidate_id = bview.record.fixed_inputs.candidate.candidate_id
    label = bview.record.fixed_inputs.candidate.candidate_commit
    profile_subject = SimpleNamespace(build_operation_id=bview.record.operation_id)
    return candidate_id, profile_subject, label, bview.record.operation_id, build_proj.artifact_refs


@router.get("/tasks/{task_id}/human-tests", response_model=tuple[HumanTestSession, ...])
def human_tests(request: Request, task_id: Identifier, actor: Control):
    return get_runtime(request).human_tests.list(actor, task_id)


_REQUIRED_TESTER_ACTIONS = frozenset({"resource.read", "human_test.enter"})


def _available_testers(connection, project_id: str, current_user_id: str) -> tuple[AvailableTester, ...]:
    eligible_ids: set[str] = set()
    owner_user_id = connection.scalar(
        select(projects.c.owner_user_id).where(projects.c.project_id == project_id)
    )
    if owner_user_id and _REQUIRED_TESTER_ACTIONS <= OWNER_ACTIONS:
        eligible_ids.add(owner_user_id)
    rb = role_bindings.c
    binding_rows = connection.execute(
        select(rb.user_id, rb.role, rb.actions).where(
            rb.project_id == project_id,
            rb.revoked_at.is_(None),
        )
    ).mappings().all()
    grants_by_user: dict[str, set[str]] = {}
    for row in binding_rows:
        ceiling = ROLE_ACTIONS.get(row["role"], frozenset())
        grants_by_user.setdefault(row["user_id"], set()).update(
            action for action in row["actions"] if action in ceiling
        )
    for user_id, actions in grants_by_user.items():
        if _REQUIRED_TESTER_ACTIONS <= actions:
            eligible_ids.add(user_id)
    if not eligible_ids:
        return ()
    u = users.c
    user_rows = connection.execute(
        select(u.user_id, u.display_name).where(
            u.user_id.in_(tuple(eligible_ids)),
            u.status == "active",
        )
    ).mappings().all()
    ordered = sorted(
        user_rows,
        key=lambda row: (row["user_id"] != current_user_id, row["display_name"].lower(), row["user_id"]),
    )
    return tuple(
        AvailableTester(user_id=row["user_id"], display_name=row["display_name"])
        for row in ordered[:128]
    )


@router.get("/tasks/{task_id}/human-test-options", response_model=HumanTestOptions)
def human_options(request: Request, task_id: Identifier, actor: Control):
    runtime = get_runtime(request)
    with UnitOfWork(runtime.pools.control) as uow:
        task, _ = lock_task_access(uow, actor, task_id, "resource.read")
        available_testers = _available_testers(uow.connection, task["project_id"], actor.principal.subject_id)
        try:
            authorize_current(uow, actor, task_resource(task), "human_test.enter")
        except IdentityError as error:
            if error.code != "permission_denied":
                raise
            tester_id = None
        else:
            tester_id = actor.principal.subject_id

        selected = selected_verification(uow.connection, task)
        verification_report_ref = None
        build_operation_id = None
        if selected is not None and selected.usable:
            try:
                require_merged_report(uow.connection, task, selected)
                candidate = read_candidate_record(uow.connection, task, selected.report.candidate_id)
                profile = describe_preview_profile(uow.connection, candidate)
            except TaskBoundaryError as error:
                if error.code not in _HUMAN_OPTION_SOFT_ERRORS:
                    raise
                return HumanTestOptions(
                    tester_id=tester_id,
                    available_testers=available_testers,
                    unavailable_reason=error.code,
                )
            candidate_id = candidate.candidate_id
            label = selected.report.source_ref.revision
            verification_report_ref = selected.evidence_ref
            build_operation_id = candidate.build_operation_id
            artifacts = tuple(
                ref for ref in candidate.input_set.references
                if ref.kind == "artifact" and ref.authority == "artifacts"
            )
        else:
            try:
                fallback = _merged_no_acceptance_candidate(uow.connection, task)
            except TaskBoundaryError as error:
                if error.code not in _HUMAN_OPTION_SOFT_ERRORS:
                    raise
                return HumanTestOptions(
                    tester_id=tester_id,
                    available_testers=available_testers,
                    unavailable_reason=error.code,
                )
            if fallback is None:
                return HumanTestOptions(
                    tester_id=tester_id,
                    available_testers=available_testers,
                    unavailable_reason="human_test_verification_required",
                )
            candidate_id, profile_subject, label, build_operation_id, artifacts = fallback
            try:
                profile = describe_preview_profile(uow.connection, profile_subject)
            except TaskBoundaryError as error:
                if error.code not in _HUMAN_OPTION_SOFT_ERRORS:
                    raise
                return HumanTestOptions(
                    tester_id=tester_id,
                    available_testers=available_testers,
                    unavailable_reason=error.code,
                )

        _, build = read_build_intent(uow.connection, build_operation_id)
        entries = build.fixed_inputs.definition.preview.all_entries()
        declaration = read_declaration(uow.connection, task)
        policy = read_registered_reference(uow.connection, task["project_id"], declaration.human_test_policy_ref)
        if not isinstance(policy.metadata, HumanPolicyMetadata):
            raise TaskBoundaryError("human_test_policy_invalid")
        verification_mode = "artifact_review" if profile.mode == "none" else "live_preview"
        blocker = None if verification_mode == "artifact_review" else runtime.preview_environments.start_blocker(uow)
        option = HumanTestOption(
            candidate_id=candidate_id,
            label=label,
            test_config_ref=profile.test_config_ref,
            dataset_ref=profile.dataset_ref,
            verification_mode=verification_mode,
            preview_mode=profile.mode,
            entry_service=profile.entry_service,
            health_path=profile.health_path,
            docs_path=profile.docs_path,
            entries=entries,
            verification_report_ref=verification_report_ref,
            build_operation_id=build_operation_id,
            artifact_refs=artifacts,
        )
        return HumanTestOptions(
            candidates=(option,),
            tester_id=tester_id,
            available_testers=available_testers,
            unavailable_reason=blocker,
            skip_allowed=policy.metadata.skip_allowed,
        )


@router.post("/tasks/{task_id}/human-tests", response_model=HumanTestCommandResult, status_code=202)
def start_human(request: Request, task_id: Identifier, actor: Normal, idempotency_key: Key,
                body: StartHumanTestRequest = Depends(strict_body(StartHumanTestRequest))):
    return get_runtime(request).human_tests.start(actor, task_id, body, idempotency_key=idempotency_key)


@router.get("/human-tests/{session_id}", response_model=HumanTestSession)
def human_session(request: Request, session_id: Identifier, actor: Control):
    return get_runtime(request).human_tests.query(actor, session_id)


@router.post("/human-tests/{session_id}/ready", response_model=HumanTestCommandResult)
def human_ready(request: Request, session_id: Identifier, actor: Normal, idempotency_key: Key,
                body: HumanTestSessionGuard = Depends(strict_body(HumanTestSessionGuard))):
    return get_runtime(request).human_tests.mark_ready(actor, session_id, body, idempotency_key=idempotency_key)


@router.post("/human-tests/{session_id}/conclusion", response_model=HumanTestCommandResult)
def human_conclusion(request: Request, session_id: Identifier, actor: Normal, idempotency_key: Key,
                     body: HumanTestConclusionRequest = Depends(strict_body(HumanTestConclusionRequest))):
    return get_runtime(request).human_tests.conclude(actor, session_id, body, idempotency_key=idempotency_key)


def _human_control(action):
    def control(request: Request, session_id: Identifier, actor: Normal, idempotency_key: Key,
                body: HumanTestSessionGuard = Depends(strict_body(HumanTestSessionGuard))):
        return get_runtime(request).human_tests.control(actor, session_id, body, action, idempotency_key=idempotency_key)
    return control


for path, action in (("activity", "activity"), ("renew", "renew"), ("yield", "give_up"), ("cancel", "cancel")):
    router.add_api_route("/human-tests/{session_id}/" + path, _human_control(action), methods=["POST"],
                         response_model=HumanTestCommandResult, name="human_test." + action)


@router.get(
    "/projects/{project_id}/tasks/{task_id}/preview-environments",
    response_model=tuple[PreviewEnvironmentView, ...],
)
def task_preview_environments(request: Request, project_id: Identifier, task_id: Identifier, actor: Control):
    return get_runtime(request).preview_environments.list_for_task(actor, project_id, task_id)


@router.post("/tasks/{task_id}/candidate-previews", response_model=PreviewEnvironmentResult, status_code=202)
def candidate_preview(request: Request, task_id: Identifier, actor: Normal, idempotency_key: Key,
                      body: StartCandidatePreviewRequest = Depends(strict_body(StartCandidatePreviewRequest))):
    return get_runtime(request).preview_environments.start(actor, task_id, body, idempotency_key=idempotency_key)


@router.post("/tasks/{task_id}/development-previews", response_model=PreviewEnvironmentResult, status_code=202)
def development_preview(request: Request, task_id: Identifier, actor: Normal, idempotency_key: Key,
                        body: AttachDevelopmentPreviewRequest = Depends(strict_body(AttachDevelopmentPreviewRequest))):
    return get_runtime(request).preview_environments.start(actor, task_id, body,
                                                           idempotency_key=idempotency_key, development=True)


@router.get("/preview-environments/{environment_id}", response_model=PreviewEnvironmentView)
def preview_environment(request: Request, environment_id: Identifier, actor: Control, for_open: bool = False):
    return get_runtime(request).preview_environments.query(actor, environment_id, for_open=for_open)


@router.post("/preview-environments/{environment_id}/stop", response_model=PreviewEnvironmentResult, status_code=202)
def stop_preview(request: Request, environment_id: Identifier, actor: Normal, idempotency_key: Key,
                 body: PreviewEnvironmentControlRequest = Depends(strict_body(PreviewEnvironmentControlRequest))):
    return get_runtime(request).preview_environments.stop(actor, environment_id, body, idempotency_key=idempotency_key)


@router.get("/preview-environments/{environment_id}/access-request", response_model=PreviewAccessRequest)
def access_parameters(request: Request, environment_id: Identifier, actor: Control):
    runtime = get_runtime(request)
    with UnitOfWork(runtime.pools.control) as uow:
        initial = read_preview_environment_row(uow.connection, environment_id)
        task, _ = lock_task_access(uow, actor, initial.task_id, "resource.read")
        environment = runtime.preview_environments.refresh_in_uow(uow, environment_id)
        return PreviewAccessRequest(expected_version=task["version"], expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"],
            expected_environment_revision=environment.revision, expires_at=environment.expires_at)


@router.post("/preview-environments/{environment_id}/access")
def preview_access(request: Request, environment_id: Identifier, actor: Normal, idempotency_key: Key,
                   body: PreviewAccessRequest = Depends(strict_body(PreviewAccessRequest))):
    # 仅受信任的管理后台文档可接收该响应并由隐藏 POST 表单兑换票据。
    runtime = get_runtime(request)
    result = runtime.previews.issue(actor, environment_id, body, idempotency_key, request.headers.get("origin", ""))
    return JSONResponse({"authorization": result.authorization.model_dump(mode="json"),
                         "ticket": result.ticket.get_secret_value() if result.ticket else None},
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/preview-authorizations/{authorization_id}", response_model=PreviewAuthorizationRecord)
def preview_authorization(request: Request, authorization_id: Identifier, actor: Control):
    return get_runtime(request).previews.query(actor, authorization_id)


@router.post("/preview-authorizations/{authorization_id}/revoke", response_model=PreviewRevocationResult)
def revoke(request: Request, authorization_id: Identifier, actor: Normal, idempotency_key: Key):
    return get_runtime(request).previews.revoke(actor, authorization_id, idempotency_key)
