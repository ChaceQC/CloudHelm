"""Authenticated engineering intents and observations."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from starlette.responses import JSONResponse, Response

from modules.agent_runtime.deployment import safe_deployment_text
from modules.agent_runtime.task_files import read_returned_diff
from modules.delivery.deployment_requirements import inspect_compose
from modules.identity.actors import AuthenticatedActor
from modules.integration.verification_readable import publish_verification
from modules.integration.product_checks import query_checks, query_release_checks, start_check, start_release_check
from modules.projects.deployment_requirements import read_deployment_requirements
from modules.projects.deployment_analysis import analyses, analysis_detail, cancel_analysis, start_analysis
from modules.projects.deployment_adoption import adopt_analysis, create_project_task
from packages.contracts.integration.product_checks import (
    CheckStatus,
    FinalCheckRequest,
    ProductCheck,
    ReleaseCheckRequest,
)
from packages.contracts.projects.deployment_analysis import (
    AdoptDeployment,
    AnalysisDetail,
    AnalysisList,
    AnalysisStarted,
    AnalyzeDeployment,
    DeploymentAdoption,
)
from packages.contracts.tasks.requests import CreateProjectTask
from modules.workspaces.handoff_editor import read_workspace_editor
from modules.workspaces.queries import WorkspaceOperationView
from packages.contracts.agent.sessions import TaskAgentDiff
from packages.contracts.common.primitives import Identifier
from packages.contracts.integration.candidates import (
    FixCandidateCommandResult,
    FixCandidateRequest,
    FixedCandidateView,
    RegisterVerificationEnvironmentRequest,
    VerificationEnvironmentListView,
    VerificationEnvironmentView,
)
from packages.contracts.integration.verification import (
    AcceptVerificationRequest,
    DependencyImpactRequest,
    DependencyImpactResult,
    VerificationListView,
    VerificationSelection,
    VerificationView,
)
from packages.contracts.projects.deployment_requirements import (
    DeploymentRequirements,
    DeploymentRequirementsRequest,
)
from packages.contracts.projects.sources import (
    CreateGitCredentialRequest,
    FetchGitSourceRequest,
    GitCredentialListView,
    GitCredentialView,
    GitPushConfigView,
    ImportGitSourceRequest,
    PushGitSourceRequest,
    SourceImportCommandResult,
    SourceImportListView,
    SourceImportView,
    SourcePushCommandResult,
    SourcePushListView,
    UpdateGitPushConfigRequest,
)
from packages.contracts.releases.build_records import BuildView
from packages.contracts.releases.build_requests import BuildCommandResult, RequestBuildRequest
from packages.contracts.workflow.commands import ProjectTaskResult
from packages.contracts.workspaces.handoffs import (
    WorkspaceEditorRequest,
    WorkspaceEditorView,
    WorkspaceHandoffInputConfirmationRequest,
    WorkspaceHandoffInputConfirmationResult,
    WorkspaceHandoffRecord,
    WorkspaceHandoffRequest,
    WorkspaceHandoffResult,
)
from packages.contracts.workspaces.records import PhysicalCandidateRecord
from packages.contracts.workspaces.requests import (
    CreateWorkspaceRequest,
    MaterializeWorkspaceRequest,
    SubmitWorkspaceCandidateRequest,
    WorkspaceCommandResult,
    WorkspaceMutationUpload,
    WorkspaceView,
)
from .auth import control_actor, get_runtime, normal_actor
from .contracts import ApiErrorResponse
from .errors import ApiRequestError
from .requests import strict_body
from .workspace_ingress import accept_uploaded_mutation

router = APIRouter(prefix="/api", tags=["engineering"])
NormalActor = Annotated[AuthenticatedActor, Depends(normal_actor)]
ControlActor = Annotated[AuthenticatedActor, Depends(control_actor)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]


def _response(result):
    return JSONResponse(status_code=result.status_code, content=result.body.model_dump(mode="json"))


def _command_errors(model):
    return {status: {"model": model | ApiErrorResponse} for status in (409, 422)}


@router.get("/projects/{project_id}/source-imports", response_model=SourceImportListView)
def list_source_imports(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).sources.list_imports(actor, project_id)


@router.post("/projects/{project_id}/git-source-imports", response_model=SourceImportCommandResult, status_code=202,
             responses=_command_errors(SourceImportCommandResult))
def import_git_source(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                      body: ImportGitSourceRequest = Depends(strict_body(ImportGitSourceRequest))):
    return _response(get_runtime(request).sources.import_git_repository(actor, project_id, body,
                                                                       idempotency_key=idempotency_key))


@router.post("/projects/{project_id}/git-source-fetches", response_model=SourceImportCommandResult, status_code=202,
             responses=_command_errors(SourceImportCommandResult))
def fetch_git_source(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                     body: FetchGitSourceRequest = Depends(strict_body(FetchGitSourceRequest))):
    return _response(get_runtime(request).sources.fetch_git_repository(actor, project_id, body,
                                                                      idempotency_key=idempotency_key))


@router.get("/projects/{project_id}/git-source-pushes", response_model=SourcePushListView)
def list_git_source_pushes(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).sources.list_pushes(actor, project_id)


@router.post("/projects/{project_id}/git-source-pushes", response_model=SourcePushCommandResult, status_code=202,
             responses=_command_errors(SourcePushCommandResult))
def push_git_source(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                    body: PushGitSourceRequest = Depends(strict_body(PushGitSourceRequest))):
    return _response(get_runtime(request).sources.push_git_repository(actor, project_id, body,
                                                                     idempotency_key=idempotency_key))


@router.get("/projects/{project_id}/git-push-config", response_model=GitPushConfigView)
def get_git_push_config(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).sources.get_push_config(actor, project_id)


@router.post("/projects/{project_id}/git-push-config", response_model=GitPushConfigView)
def update_git_push_config(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                           body: UpdateGitPushConfigRequest = Depends(strict_body(UpdateGitPushConfigRequest))):
    return get_runtime(request).sources.update_push_config(actor, project_id, body, idempotency_key=idempotency_key)


@router.post("/projects/{project_id}/git-credentials", response_model=GitCredentialView, status_code=201)
def create_git_credential(request: Request, project_id: Identifier, actor: NormalActor,
                          body: CreateGitCredentialRequest = Depends(strict_body(CreateGitCredentialRequest))):
    return get_runtime(request).sources.create_git_credential(actor, project_id, body)


@router.get("/projects/{project_id}/git-credentials", response_model=GitCredentialListView)
def list_git_credentials(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).sources.list_git_credentials(actor, project_id)


@router.post("/projects/{project_id}/git-credentials/{credential_id}/revoke", response_model=GitCredentialView)
def revoke_git_credential(request: Request, project_id: Identifier, credential_id: Identifier, actor: NormalActor):
    return get_runtime(request).sources.revoke_git_credential(actor, project_id, credential_id)


@router.get("/projects/{project_id}/source-imports/{operation_id}", response_model=SourceImportView)
def source_status(request: Request, project_id: Identifier, operation_id: Identifier, actor: ControlActor):
    return get_runtime(request).sources.query(actor, project_id, operation_id)


@router.post("/projects/{project_id}/source-imports/{operation_id}/deployment-requirements",
             response_model=DeploymentRequirements, name="projects.deployment_requirements")
def deployment_requirements(
    request: Request, project_id: Identifier, operation_id: Identifier, actor: ControlActor,
    body: DeploymentRequirementsRequest = Depends(strict_body(DeploymentRequirementsRequest)),
):
    """省略 commit 时检查导入提交。临时路径或 Compose 草稿只用于本次检查。"""
    runtime = get_runtime(request)
    return read_deployment_requirements(runtime.pools.control, runtime.agents.engineering_registration,
                                        actor, project_id, operation_id, body)


@router.post("/projects/{project_id}/deployment-analyses", response_model=AnalysisStarted, status_code=202)
def analyze_deployment(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                       body: AnalyzeDeployment = Depends(strict_body(AnalyzeDeployment))):
    return start_analysis(get_runtime(request).agents, actor, project_id, body, idempotency_key)


@router.get("/projects/{project_id}/deployment-analyses", response_model=AnalysisList)
def list_analyses(request: Request, project_id: Identifier, actor: ControlActor):
    return analyses(get_runtime(request).pools.control, actor, project_id)


@router.get("/projects/{project_id}/deployment-analyses/{analysis_id}", response_model=AnalysisDetail)
def get_analysis(request: Request, project_id: Identifier, analysis_id: Identifier, actor: ControlActor):
    return analysis_detail(get_runtime(request).pools.control, actor, project_id, analysis_id)


@router.post("/projects/{project_id}/deployment-analyses/{analysis_id}/cancel",
             response_model=AnalysisStarted, status_code=202)
def cancel_deployment_analysis(request: Request, project_id: Identifier, analysis_id: Identifier, actor: NormalActor,
                               idempotency_key: IdempotencyKey):
    return cancel_analysis(get_runtime(request).pools.control, actor, project_id, analysis_id, idempotency_key)


@router.post("/projects/{project_id}/deployment-analyses/{analysis_id}/adoptions",
             response_model=DeploymentAdoption, status_code=201)
def adopt_deployment(request: Request, project_id: Identifier, analysis_id: Identifier, actor: NormalActor,
                     idempotency_key: IdempotencyKey, body: AdoptDeployment = Depends(strict_body(AdoptDeployment))):
    return adopt_analysis(get_runtime(request).agents, actor, project_id, analysis_id, body, idempotency_key)


@router.post("/projects/{project_id}/project-tasks", response_model=ProjectTaskResult, status_code=201)
def project_task(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                 body: CreateProjectTask = Depends(strict_body(CreateProjectTask))):
    return create_project_task(get_runtime(request).agents, actor, project_id, body, idempotency_key)


@router.get("/projects/{project_id}/verification-environments", response_model=VerificationEnvironmentListView)
def list_verification_environments(request: Request, project_id: Identifier, actor: ControlActor):
    return get_runtime(request).candidates.list_environments(actor, project_id)


@router.post("/projects/{project_id}/verification-environments", response_model=VerificationEnvironmentView, status_code=201)
def register_verification_environment(
    request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
    body: RegisterVerificationEnvironmentRequest = Depends(strict_body(RegisterVerificationEnvironmentRequest)),
):
    return get_runtime(request).candidates.register_environment(actor, project_id, body, idempotency_key=idempotency_key)


@router.post("/tasks/{task_id}/workspaces", response_model=WorkspaceCommandResult, status_code=201,
             responses=_command_errors(WorkspaceCommandResult))
def create_workspace(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                     body: CreateWorkspaceRequest = Depends(strict_body(CreateWorkspaceRequest))):
    return _response(get_runtime(request).workspaces.create(actor, task_id, body, idempotency_key=idempotency_key))


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceView)
def workspace_status(request: Request, workspace_id: Identifier, actor: ControlActor):
    return get_runtime(request).workspaces.query(actor, workspace_id)


@router.post("/workspaces/{workspace_id}/editor", response_model=WorkspaceEditorView)
def workspace_editor(request: Request, workspace_id: Identifier, actor: ControlActor,
                     body: WorkspaceEditorRequest = Depends(strict_body(WorkspaceEditorRequest))):
    return read_workspace_editor(get_runtime(request).pools.control, actor, workspace_id, body)


@router.post("/workspaces/{workspace_id}/handoffs", response_model=WorkspaceHandoffResult, status_code=202)
def request_handoff(request: Request, workspace_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                    body: WorkspaceHandoffRequest = Depends(strict_body(WorkspaceHandoffRequest))):
    return get_runtime(request).handoffs.request(actor, workspace_id, body, idempotency_key=idempotency_key)


@router.get("/workspaces/{workspace_id}/handoffs/{handoff_id}", response_model=WorkspaceHandoffRecord)
def handoff_status(request: Request, workspace_id: Identifier, handoff_id: Identifier, actor: ControlActor):
    return get_runtime(request).handoffs.query(actor, workspace_id, handoff_id)


@router.get("/workspaces/{workspace_id}/handoffs/{handoff_id}/diff", response_model=TaskAgentDiff)
def returned_diff(request: Request, workspace_id: Identifier, handoff_id: Identifier, actor: ControlActor):
    return read_returned_diff(get_runtime(request).pools.control, actor, workspace_id, handoff_id)


@router.post("/workspaces/{workspace_id}/handoffs/{handoff_id}/confirm-input",
             response_model=WorkspaceHandoffInputConfirmationResult)
def confirm_handoff_input(request: Request, workspace_id: Identifier, handoff_id: Identifier, actor: NormalActor,
                          idempotency_key: IdempotencyKey, body: WorkspaceHandoffInputConfirmationRequest = Depends(
                              strict_body(WorkspaceHandoffInputConfirmationRequest))):
    return get_runtime(request).handoffs.confirm_input(actor, workspace_id, handoff_id, body,
                                                      idempotency_key=idempotency_key)


@router.post("/workspaces/{workspace_id}/materialize", response_model=WorkspaceCommandResult, status_code=202,
             responses=_command_errors(WorkspaceCommandResult))
def materialize_workspace(request: Request, workspace_id: Identifier, actor: NormalActor,
                          idempotency_key: IdempotencyKey,
                          body: MaterializeWorkspaceRequest = Depends(strict_body(MaterializeWorkspaceRequest))):
    return _response(get_runtime(request).workspaces.materialize(actor, workspace_id, body,
                                                                idempotency_key=idempotency_key))


@router.post("/workspaces/{workspace_id}/candidates", response_model=WorkspaceCommandResult, status_code=202,
             responses=_command_errors(WorkspaceCommandResult))
def submit_candidate(request: Request, workspace_id: Identifier, actor: NormalActor,
                     idempotency_key: IdempotencyKey,
                     body: SubmitWorkspaceCandidateRequest = Depends(strict_body(SubmitWorkspaceCandidateRequest))):
    return _response(get_runtime(request).workspaces.submit_candidate(actor, workspace_id, body,
                                                                     idempotency_key=idempotency_key))


@router.post("/workspaces/{workspace_id}/files", response_model=WorkspaceCommandResult, status_code=202,
             responses=_command_errors(WorkspaceCommandResult))
def mutate_file(request: Request, workspace_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                body: WorkspaceMutationUpload = Depends(strict_body(WorkspaceMutationUpload))):
    return _response(accept_uploaded_mutation(get_runtime(request).workspaces, actor, workspace_id, body,
                                             idempotency_key=idempotency_key))


@router.get("/workspaces/{workspace_id}/operations/{operation_id}", response_model=WorkspaceOperationView)
def workspace_operation(request: Request, workspace_id: Identifier, operation_id: Identifier, actor: ControlActor):
    return get_runtime(request).workspaces.query_operation(actor, workspace_id, operation_id)


@router.get("/workspaces/{workspace_id}/candidates/{candidate_id}", response_model=PhysicalCandidateRecord)
def candidate_status(request: Request, workspace_id: Identifier, candidate_id: Identifier, actor: ControlActor):
    return get_runtime(request).workspaces.query_candidate(actor, workspace_id, candidate_id)


@router.post("/tasks/{task_id}/builds", response_model=BuildCommandResult, status_code=202,
             responses=_command_errors(BuildCommandResult))
def request_build(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                  body: RequestBuildRequest = Depends(strict_body(RequestBuildRequest))):
    definition = body.definition
    source = definition.compose_source
    if source is not None:
        if safe_deployment_text(source) != source:
            raise ApiRequestError("build_candidate_compose_sensitive_value")
        _, issues = inspect_compose(
            definition.compose.path, source.encode("utf-8"), {item.path for item in definition.context_files},
        )
        if issues:
            raise ApiRequestError(issues[0].code)
    return _response(get_runtime(request).builds.request(actor, task_id, body, idempotency_key=idempotency_key))


@router.get("/tasks/{task_id}/builds/{operation_id}", response_model=BuildView)
def build_status(request: Request, task_id: Identifier, operation_id: Identifier, actor: ControlActor):
    return get_runtime(request).builds.query(actor, task_id, operation_id)


@router.post("/tasks/{task_id}/final-verifications", response_model=ProductCheck, status_code=202)
def final_check(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                body: FinalCheckRequest = Depends(strict_body(FinalCheckRequest))):
    return start_check(get_runtime(request), actor, task_id, body, idempotency_key)


@router.post("/projects/{project_id}/release-validations", response_model=ProductCheck, status_code=202)
def release_check(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                  body: ReleaseCheckRequest = Depends(strict_body(ReleaseCheckRequest))):
    return start_release_check(get_runtime(request), actor, project_id, body, idempotency_key)


@router.get("/projects/{project_id}/release-validations/{subject_id}", response_model=CheckStatus)
def release_check_status(request: Request, project_id: Identifier, subject_id: Identifier, actor: ControlActor):
    return query_release_checks(get_runtime(request), actor, project_id, subject_id)


@router.get("/tasks/{task_id}/checks/{subject_id}", response_model=CheckStatus)
def check_status(request: Request, task_id: Identifier, subject_id: Identifier, actor: ControlActor):
    return query_checks(get_runtime(request), actor, task_id, subject_id)


@router.post("/tasks/{task_id}/candidates", response_model=FixCandidateCommandResult, status_code=201,
             responses=_command_errors(FixCandidateCommandResult))
def fix_candidate(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                  body: FixCandidateRequest = Depends(strict_body(FixCandidateRequest))):
    return _response(get_runtime(request).candidates.fix(actor, task_id, body, idempotency_key=idempotency_key))


@router.get("/tasks/{task_id}/candidates/{candidate_id}", response_model=FixedCandidateView)
def fixed_candidate_status(request: Request, task_id: Identifier, candidate_id: Identifier, actor: ControlActor):
    return get_runtime(request).candidates.query(actor, task_id, candidate_id)


@router.get("/tasks/{task_id}/verifications", response_model=VerificationListView)
def list_verifications(request: Request, task_id: Identifier, actor: ControlActor):
    return get_runtime(request).verifications.list_reports(actor, task_id)


@router.get("/tasks/{task_id}/verifications/{report_id}", response_model=VerificationView)
def verification_status(request: Request, task_id: Identifier, report_id: Identifier, actor: ControlActor):
    return get_runtime(request).verifications.query(actor, task_id, report_id)


@router.get("/tasks/{task_id}/verifications/{report_id}/markdown", response_class=Response,
            responses={200: {"content": {"text/markdown": {"schema": {"type": "string"}}}}})
def verification_markdown(request: Request, task_id: Identifier, report_id: Identifier, actor: ControlActor):
    view = get_runtime(request).verifications.query(actor, task_id, report_id)
    return Response(publish_verification(view).markdown, media_type="text/markdown", headers={"Cache-Control": "no-store"})


@router.post("/tasks/{task_id}/verification-selection", response_model=VerificationSelection)
def accept_verification(request: Request, task_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                        body: AcceptVerificationRequest = Depends(strict_body(AcceptVerificationRequest))):
    return get_runtime(request).verifications.accept(actor, task_id, body, idempotency_key=idempotency_key)


@router.post("/projects/{project_id}/verification-impacts", response_model=DependencyImpactResult)
def invalidate_verification(request: Request, project_id: Identifier, actor: NormalActor, idempotency_key: IdempotencyKey,
                            body: DependencyImpactRequest = Depends(strict_body(DependencyImpactRequest))):
    return get_runtime(request).verification_impacts.invalidate(actor, project_id, body, idempotency_key=idempotency_key)
