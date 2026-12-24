"""登记分析或开发任务的六项输入，在调用方的事务内创建并绑定任务。"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from importlib import import_module
from typing import Literal

import rfc8785
from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.input_commands import bind_initial_input_in_uow
from modules.collaboration.lifecycle_commands import create_task, start_task_in_uow
from modules.collaboration.records import (
    contract_digest, read_registered_reference, reference_key, register_fact_source, register_reference,
)
from modules.collaboration.tables import task_reference_records
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.integration.verification import acceptance_bundle_digest
from modules.projects.tables import projects
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p1.engineering_commands import ProjectTaskResult
from packages.contracts.p1.project_descriptor import (
    DESCRIPTOR_FILENAME,
    MAX_DESCRIPTOR_BYTES,
    ProjectAcceptanceConfig,
    ProjectDescriptor,
    parse_project_descriptor_bytes,
)
from packages.contracts.p1.task_facts import (
    BUILD_VERIFIED_CHECK_ID,
    DEFAULT_PROTECTED_GLOBS,
    WEB_READ_CAPABILITY,
    AcceptanceMetadata,
    HumanPolicyMetadata,
    InputSetMetadata,
    MethodMetadata,
    RegisteredReference,
    RequirementMetadata,
    ResourcePolicyMetadata,
    TaskFactSource,
)
from packages.contracts.p1.task_internal import BindInitialTaskInputRequest
from packages.contracts.p1.task_requests import CreateTaskRequest, StartTaskRequest, TaskDeclaration

REQUIRED_CAPABILITIES = ("workspace.write", "candidate.submit", "operation.request")
AcceptanceMode = Literal["none", "commands", "http_checks"]


def _identity(*values) -> str:
    return hashlib.sha256(rfc8785.dumps(values)).hexdigest()


def _ref(kind, object_id, revision, authority, metadata) -> EngineeringRef:
    return EngineeringRef(
        kind=kind, object_id=object_id, revision=revision, authority=authority,
        digest=contract_digest(metadata), digest_algorithm="sha256",
    )


def _archive(uow, project_id, source_id, reference, metadata, source_record_id, authorization) -> None:
    key = reference_key(project_id, reference)
    existing = uow.connection.scalar(select(task_reference_records.c.reference_key).where(
        task_reference_records.c.reference_key == key,
    ))
    if existing is not None:
        old = read_registered_reference(uow.connection, project_id, reference)
        if old.source_id != source_id or old.source_record_id != source_record_id or old.metadata != metadata:
            raise TaskBoundaryError("reference_identity_conflict")
        return
    record = RegisteredReference(
        project_id=project_id, registration_id="project-input-" + _identity(project_id, key),
        source_id=source_id, source_record_id=source_record_id, reference=reference, metadata=metadata,
        observed_at_utc=datetime.now(UTC),
    )
    register_reference(
        uow.connection, record, source_bytes=rfc8785.dumps(metadata.model_dump(mode="json")),
        authorization=authorization.envelope,
    )


@dataclass(frozen=True, slots=True)
class RegisteredTaskInputs:
    declaration: TaskDeclaration
    input_set_ref: EngineeringRef
    resource_scope_id: str = "project-development"


@dataclass(frozen=True)
class ProjectChecks:
    name: str
    method: MethodMetadata
    check_ids: tuple[str, ...]
    acceptance_mode: AcceptanceMode = "none"


ANALYSIS_CHECKS = ProjectChecks(
    "deployment-analysis",
    MethodMetadata(description=(
        "Hub 按登记提交核对每条发现的文件与行号、缺少的部署声明、建议文件范围和原文件差异。仅检查分析输出。"
    )),
    ("deployment.structure", "deployment.sources", "deployment.missing", "deployment.changes"),
    "none",
)


def project_checks(descriptor: ProjectDescriptor | ProjectAcceptanceConfig | None = None) -> ProjectChecks:
    """直接依据项目描述的 acceptance 配置生成任务验收元数据。"""
    if isinstance(descriptor, ProjectAcceptanceConfig):
        acceptance = descriptor
    elif isinstance(descriptor, ProjectDescriptor):
        acceptance = descriptor.acceptance
    elif descriptor is None:
        acceptance = ProjectAcceptanceConfig(mode="none")
    else:
        raise TaskBoundaryError("project_acceptance_invalid", status_code=422)

    bundle = acceptance_bundle_digest(acceptance)
    mode = acceptance.mode
    if mode == "none":
        description = (
            f"项目未声明独立验收检查项，以集成构建成功（{BUILD_VERIFIED_CHECK_ID}）确认制品可用。"
            f"验收配置摘要 {bundle}。"
        )
        return ProjectChecks(
            name="generic-build-verified",
            method=MethodMetadata(description=description[:512]),
            check_ids=(BUILD_VERIFIED_CHECK_ID,),
            acceptance_mode="none",
        )

    check_ids = acceptance.check_ids()
    preview_ids = "、".join(check_ids[:6]) + (" 等" if len(check_ids) > 6 else "")
    mode_label = "命令验收" if mode == "commands" else "HTTP 接口验收"
    name = "generic-commands" if mode == "commands" else "generic-http-checks"
    description = (
        f"按项目描述执行{mode_label}，共 {len(check_ids)} 项（{preview_ids}）。"
        f"验收配置摘要 {bundle}。"
    )
    return ProjectChecks(
        name=name,
        method=MethodMetadata(description=description[:512]),
        check_ids=check_ids,
        acceptance_mode=mode,
    )


def _load_source_descriptor(
    connection, project_id: str, source_ref: EngineeringRef, *, target_branch: str | None = None,
) -> ProjectDescriptor | None:
    """尽力从已登记托管仓库读取根目录 cloudhelm.project.json，用于合并验收保护路径。"""
    if source_ref.kind != "source":
        return None
    from modules.projects.source_tables import project_git_sources
    from modules.workspaces.git_objects import GitObjectStore
    from modules.workspaces.safe_paths import WorkspaceFileError
    from packages.contracts.p1.workspace_git import RegisteredGitSource

    row = connection.execute(select(project_git_sources.c.source_json).where(
        project_git_sources.c.project_id == project_id,
        project_git_sources.c.source_id == source_ref.object_id,
    )).mappings().one_or_none()
    if row is None:
        return None
    registry_module = import_module("services.dev-runner.engineering_registry")
    try:
        registration = registry_module.load_registration()
        if registration is None:
            return None
        source = RegisteredGitSource.model_validate(row["source_json"])
        if target_branch is not None:
            source = source.model_copy(update={"target_branch": target_branch})
        with (
            registry_module.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            git.register_source(source)
            with git.open_commit(source, source_ref.revision) as (tree, read_file):
                entry = next((item for item in tree.files if item.path == DESCRIPTOR_FILENAME), None)
                if entry is None or entry.size_bytes > MAX_DESCRIPTOR_BYTES:
                    return None
                return parse_project_descriptor_bytes(read_file(entry))
    except (
        OSError, ValueError, WorkspaceFileError,
        registry_module.DevelopmentStorageError, registry_module.EngineeringRegistryError,
    ):
        return None


def _merge_acceptance_protected_globs(
    protected_globs,
    descriptor: ProjectDescriptor | None,
) -> tuple[str, ...]:
    merged = list(protected_globs)
    if descriptor is None or not descriptor.acceptance.protected_paths:
        return tuple(merged)
    seen = {item.casefold() for item in merged}
    for pattern in descriptor.acceptance.protected_paths:
        key = pattern.casefold()
        if key not in seen:
            seen.add(key)
            merged.append(pattern)
    return tuple(merged)


def register_project_inputs(
    uow, actor, project_id, revision, source_ref, checks: ProjectChecks, goal, paths, human_test,
    *, skip_allowed: bool = False, protected_globs=DEFAULT_PROTECTED_GLOBS,
    descriptor: ProjectDescriptor | None = None, target_branch: str | None = None,
):
    project = AuthoritativeResource(project_id, "project", project_id)
    manage = authorize_current(uow, actor, project, "project.manage")
    archive = authorize_current(uow, actor, project, "fact.archive")
    name = checks.name
    method = _ref("method", name + "-method", revision, "integration", checks.method)
    sources = {}
    for domain in ("projects", "integration", "identity", "collaboration"):
        source = TaskFactSource(
            project_id=project_id, source_id=f"{name}-{domain}-{revision}",
            producer_domain=domain, authority=domain, principal=actor.principal,
            purpose="product", method_ref=method,
        )
        sources[domain] = register_fact_source(uow.connection, source, authorization=manage.envelope)
    readonly = checks is ANALYSIS_CHECKS
    effective_descriptor = descriptor
    if not readonly and effective_descriptor is None:
        effective_descriptor = _load_source_descriptor(
            uow.connection, project_id, source_ref, target_branch=target_branch,
        )
    effective_protected = _merge_acceptance_protected_globs(protected_globs, effective_descriptor)
    requirement = RequirementMetadata(statement=goal)
    assets = AcceptanceMetadata(
        required_check_ids=checks.check_ids,
        method_ref=method,
        acceptance_mode=checks.acceptance_mode,
    )
    web_access_enabled = bool(uow.connection.scalar(select(projects.c.web_access_enabled).where(
        projects.c.project_id == project_id,
    )))
    base_capabilities = ("resource.read", "operation.query") if readonly else REQUIRED_CAPABILITIES
    capabilities = (*base_capabilities, WEB_READ_CAPABILITY) if web_access_enabled else base_capabilities
    resources = ResourcePolicyMetadata(
        resource_scope_ids=("deployment-read" if readonly else "project-development",),
        allowed_capabilities=capabilities,
        task_mode="read_only" if readonly else "develop",
        writable_globs=() if readonly else (tuple(paths) if paths else ("**/*",)),
        protected_globs=effective_protected,
    )
    human = HumanPolicyMetadata(is_completion_gate=human_test == "required", skip_allowed=skip_allowed)
    requirement_ref = _ref("requirement", name + "-goal", revision, "projects", requirement)
    acceptance_ref = _ref("acceptance_assets", name + "-checks", revision, "integration", assets)
    scope_ref = _ref("policy", name + "-resources", revision, "identity", resources)
    human_ref = _ref("policy", name + "-human", revision, "identity", human)
    refs = (requirement_ref, acceptance_ref, source_ref, scope_ref, human_ref, method)
    digest = input_set_digest(refs)
    value = InputSet(input_set_id=name + "-" + digest[7:], references=refs, set_digest=digest)
    metadata = InputSetMetadata(input_set=value)
    input_ref = _ref("input_set", value.input_set_id, revision, "collaboration", metadata)
    for ref, record in (
        (method, checks.method), (requirement_ref, requirement), (acceptance_ref, assets),
        (scope_ref, resources), (human_ref, human), (input_ref, metadata),
    ):
        _archive(uow, project_id, sources[ref.authority], ref, record, ref.object_id, archive)
    return input_ref, dict(
        requirement_ref=requirement_ref, acceptance_assets_ref=acceptance_ref,
        source_ref=source_ref, resource_scope_ref=scope_ref, human_test_policy_ref=human_ref,
    )


def create_bound_task(
    uow, actor, project_id, project_revision, command_id, source_ref, checks: ProjectChecks,
    *, title, goal, budget, paths=(), protected_globs=DEFAULT_PROTECTED_GLOBS,
    descriptor: ProjectDescriptor | None = None, target_branch: str | None = None,
    human_test="disabled", skip_allowed=False, mode="single", client=None,
):
    input_ref, refs = register_project_inputs(
        uow, actor, project_id, command_id, source_ref, checks, goal,
        paths, human_test, skip_allowed=skip_allowed,
        protected_globs=protected_globs, descriptor=descriptor, target_branch=target_branch,
    )
    declaration = TaskDeclaration(title=title, goal=goal, budget=budget, **refs)
    result = create_task(
        uow, actor, project_id, CreateTaskRequest(
            expected_project_revision=project_revision,
            declaration=declaration, collaboration_mode=mode,
        ), "project-task-" + command_id, is_internal=checks is ANALYSIS_CHECKS,
    )
    if result.status_code != 201:
        raise TaskBoundaryError(result.body.code, status_code=result.status_code)
    task = result.body
    bound = bind_initial_input_in_uow(
        uow, actor, task.task_id, BindInitialTaskInputRequest(
            expected_version=task.version,
            expected_input_validity_revision=task.input_validity_revision,
            expected_control_revision=task.control_revision,
            input_set_ref=input_ref,
        ), idempotency_key="bind-" + command_id,
    )
    if bound.status_code != 200:
        raise TaskBoundaryError(bound.body.code, status_code=bound.status_code)
    task = bound.body
    if client is not None:
        started = start_task_in_uow(
            uow, actor, task.task_id, StartTaskRequest(
                expected_version=task.version,
                expected_input_validity_revision=task.input_validity_revision,
                expected_control_revision=task.control_revision,
            ), client, idempotency_key="start-" + command_id,
        )
        if started.status_code != 202:
            raise TaskBoundaryError(started.body.code, status_code=started.status_code)
        task = started.body
    return ProjectTaskResult(task=task, input_set_ref=input_ref)
