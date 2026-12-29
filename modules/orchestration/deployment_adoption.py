"""采纳部署分析或直接创建项目开发任务，按项目描述生成通用验收配置。"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, insert, select

from database.commands import save_result
from database.uow import UnitOfWork
from modules.agent_runtime.tables import agent_runs, agent_sessions
from modules.common.errors import TaskBoundaryError
from modules.collaboration.project_inputs import create_bound_task, project_checks
from modules.tasks.tables import work_items
from modules.tasks.writable_paths import DEFAULT_PROTECTED_GLOBS, project_writable_globs
from modules.execution import engineering_registry
from modules.integration.git_merge import MergeGitStore
from modules.collaboration.repair_source import register_task_commit
from modules.projects.deliveries import record_delivery
from modules.orchestration.deployment_analysis import project_command, read_adoption, registered_source
from modules.compose.deployment_inventory import read_project_descriptor
from modules.projects.deployment_store import insert_deployment_adoption_in_uow
from modules.projects.deployment_tables import deployment_adoptions, deployment_analyses
from modules.projects.tables import projects
from modules.repositories.revisions import register_source_revision_in_uow
from modules.sync.events import append_event
from modules.common.git_objects import GitObjectStore
from modules.common.errors import WorkspaceFileError
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.projects.deployment_analysis import AdoptDeployment, DeploymentAdoption
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME, ProjectDescriptor
from packages.contracts.projects.sources import make_source_revision_id, normalize_target_branch
from packages.contracts.workflow.commands import ProjectTaskResult


class _AdoptionCommand(Contract):
    analysis_id: Identifier
    selection: AdoptDeployment


@dataclass(frozen=True, slots=True)
class _ResolvedRevisionInfo:
    source_revision_id: str
    tree_id: str
    file_manifest_digest: str


def _validate_target_branch(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return normalize_target_branch(value)
    except ValueError:
        raise TaskBoundaryError("git_target_branch_invalid", status_code=422) from None


def _inspect_head(
    registration,
    source,
    commit,
    globs,
    directory=".",
    *,
    selection: Literal["pinned", "latest", "adoption"] = "pinned",
    target_branch: str | None = None,
    source_revision_id: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[str, ...], ProjectDescriptor | None, _ResolvedRevisionInfo | None]:
    effective_source = source.model_copy(update={"target_branch": target_branch}) if target_branch else source
    try:
        with (
            engineering_registry.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
            git.register_source(effective_source)
            if selection == "adoption":
                current_tip = MergeGitStore(git).current_tip(effective_source)
                if current_tip != commit:
                    raise TaskBoundaryError("deployment_source_changed")
                if not globs:
                    return commit, (), DEFAULT_PROTECTED_GLOBS, None, None
            elif selection == "latest":
                commit = MergeGitStore(git).current_tip(effective_source)
            resolved_globs: tuple[str, ...] = ()
            merged_protected: list[str] = list(DEFAULT_PROTECTED_GLOBS)
            seen_protected = {item.casefold() for item in merged_protected}
            effective_descriptor: ProjectDescriptor | None = None
            open_ctx = (
                git.open_revision(effective_source, source_revision_id, commit)
                if source_revision_id is not None and selection == "pinned"
                else git.open_commit(effective_source, commit)
            )
            with open_ctx as (tree, read_file):
                tree_id = tree.tree_id
                file_manifest_digest = tree.manifest_digest
                files = {entry.path: entry for entry in tree.files}
                for folder in dict.fromkeys((".", directory)):
                    path = DESCRIPTOR_FILENAME if folder == "." else folder + "/" + DESCRIPTOR_FILENAME
                    state, descriptor = read_project_descriptor(files.get(path), read_file, [])
                    if state in ("invalid", "restricted"):
                        raise TaskBoundaryError("project_descriptor_unavailable")
                    if descriptor is not None:
                        effective_descriptor = descriptor
                    try:
                        resolved, protected = project_writable_globs(
                            descriptor, globs if globs else None, app_directory=folder,
                        )
                    except ValueError:
                        raise TaskBoundaryError("project_writable_path_not_allowed", status_code=422) from None
                    resolved_globs = resolved
                    for item in protected:
                        key = item.casefold()
                        if key not in seen_protected:
                            seen_protected.add(key)
                            merged_protected.append(item)
            revision_info: _ResolvedRevisionInfo | None = None
            if selection == "latest":
                resolved_revision_id = make_source_revision_id(
                    effective_source.source_id, commit, effective_source.source_prefix,
                )
                git.retain_revision_ref(effective_source, resolved_revision_id, commit)
                revision_info = _ResolvedRevisionInfo(
                    source_revision_id=resolved_revision_id,
                    tree_id=tree_id,
                    file_manifest_digest=file_manifest_digest,
                )
            return commit, resolved_globs, tuple(merged_protected), effective_descriptor, revision_info
    except WorkspaceFileError as error:
        if error.code in {"git_target_branch_unavailable", "git_target_branch_symbolic"}:
            raise TaskBoundaryError(error.code, status_code=422) from None
        raise TaskBoundaryError("source_commit_unavailable") from None
    except (OSError, engineering_registry.DevelopmentStorageError, engineering_registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None


def verify_repository_head(
    registration,
    source,
    commit,
    globs,
    directory=".",
    *,
    selection: Literal["pinned", "latest", "adoption"] = "pinned",
    target_branch: str | None = None,
    source_revision_id: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[str, ...], ProjectDescriptor | None]:
    resolved_commit, resolved_globs, protected, descriptor, _ = _inspect_head(
        registration,
        source,
        commit,
        globs,
        directory,
        selection=selection,
        target_branch=target_branch,
        source_revision_id=source_revision_id,
    )
    return resolved_commit, resolved_globs, protected, descriptor


def _target_branch(connection, project_id, source, requested):
    if requested is not None:
        return _validate_target_branch(requested)
    return connection.scalar(select(projects.c.delivery_policy["target_branch"].astext).where(
        projects.c.project_id == project_id,
    )) or source.target_branch


def _start_development(
    uow, agents, actor, project_id, revision, command, ref, checks, globs, protected_globs,
    development, *, target_branch: str, origin: str, source_revision_id: str | None = None,
):
    workflow = development.workflow
    policy = uow.connection.execute(select(
        projects.c.delivery_policy, projects.c.default_human_test, projects.c.default_human_test_skip_allowed,
    ).where(projects.c.project_id == project_id)).one()
    if (
        policy.delivery_policy.get("acceptance") == "required"
        and checks.acceptance_mode == "none"
        and workflow.mode != "code_only"
        and workflow.run_acceptance
    ):
        raise TaskBoundaryError("project_acceptance_required", status_code=422)
    allow_disabled_human_test = (
        workflow.mode == "code_only" and development.human_test == "disabled"
    )
    if policy.default_human_test == "required" and not allow_disabled_human_test and (
        development.human_test != "required"
        or (development.skip_allowed and not policy.default_human_test_skip_allowed)
    ):
        raise TaskBoundaryError("project_human_test_required", status_code=422)
    result = create_bound_task(
        uow, actor, project_id, revision, command.command_id, ref, checks,
        title=development.title, goal=development.goal, budget=development.budget,
        paths=globs, protected_globs=protected_globs,
        target_branch=target_branch, human_test=development.human_test,
        skip_allowed=development.skip_allowed,
        workflow=workflow,
        client=agents.client,
    )
    delivery_id = record_delivery(
        uow.connection, project_id, command.command_id, result.task.task_id, origin, ref, target_branch,
        workflow=workflow,
        source_revision_id=source_revision_id,
    )
    return result.model_copy(update={"delivery_id": delivery_id})


def create_project_task(agents, actor, project_id, body, key):
    with UnitOfWork(agents.engine) as uow:
        _, _, previous = project_command(uow, actor, project_id, body, key, "project-development-r1", write=True)
        if previous:
            return ProjectTaskResult.model_validate(previous.result)
        source, _ = registered_source(uow.connection, project_id, body.source_ref)
        normalized_branch = _target_branch(uow.connection, project_id, source, body.target_branch)
    requested = body.writable_globs if "writable_globs" in body.model_fields_set else ()
    resolved_commit, writable_globs, protected_globs, descriptor, revision_info = _inspect_head(
        agents.engineering_registration, source, body.source_ref.revision,
        requested, selection="latest" if body.follow_latest else "pinned", target_branch=normalized_branch,
    )
    checks = project_checks(descriptor, workflow=body.workflow)
    with UnitOfWork(agents.engine) as uow:
        auth, command, previous = project_command(
            uow, actor, project_id, body, key, "project-development-r1", write=True,
        )
        if previous:
            return ProjectTaskResult.model_validate(previous.result)
        effective_ref = body.source_ref
        resolved_revision_id = None
        if revision_info is not None:
            observed_at = uow.connection.scalar(select(func.clock_timestamp()))
            revision_record = register_source_revision_in_uow(
                uow.connection,
                project_id=project_id,
                repository_id=source.source_id,
                branch=normalized_branch,
                commit_sha=resolved_commit,
                subdirectory=source.source_prefix,
                tree_id=revision_info.tree_id,
                file_manifest_digest=revision_info.file_manifest_digest,
                origin_kind="git_fetch",
                origin_operation_id=None,
                command_id=command.command_id,
                authorization_decision_id=auth.decision_id,
                created_at=observed_at,
            )
            resolved_revision_id = revision_record.source_revision_id
            if resolved_commit != body.source_ref.revision:
                effective_ref = register_task_commit(
                    uow.connection, project_id, source.source_id, resolved_commit, observed_at, auth,
                )
        result = _start_development(
            uow, agents, actor, project_id, body.expected_project_revision, command,
            effective_ref, checks, writable_globs, protected_globs, body,
            target_branch=normalized_branch, origin="requirement",
            source_revision_id=resolved_revision_id,
        )
        save_result(uow.connection, command, result, status_code=201, authorization=auth)
        return result


def _selection(uow, actor, project_id, scoped, key):
    db, body = uow.connection, scoped.selection
    auth, command, previous = project_command(
        uow, actor, project_id, scoped, key, "deployment-adoption-r1", write=bool(body.selected_paths),
    )
    if previous:
        return auth, command, None, DeploymentAdoption.model_validate(previous.result)
    a, r = deployment_analyses.c, agent_runs.c
    row = db.execute(select(a.source_ref_json, a.app_directory, a.handoff_json, a.output_ref_json, r.run_id, r.state)
        .select_from(deployment_analyses.join(agent_sessions).join(agent_runs)).where(
            a.project_id == project_id, a.analysis_id == scoped.analysis_id, r.source_command_id == a.command_id,
        ).with_for_update(of=deployment_analyses)).one_or_none()
    if row is None:
        raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
    if row.source_ref_json != body.expected_source_ref.model_dump(mode="json"):
        raise TaskBoundaryError("deployment_source_changed")
    if (row.state != "succeeded" or not row.handoff_json or not row.output_ref_json
            or row.output_ref_json["object_id"] != row.run_id):
        raise TaskBoundaryError("deployment_analysis_not_completed")
    if not set(body.selected_paths).issubset(change["path"] for change in row.handoff_json["proposed_changes"]):
        raise TaskBoundaryError("deployment_selection_invalid", status_code=422)
    if read_adoption(db, scoped.analysis_id):
        raise TaskBoundaryError("deployment_analysis_already_adopted")
    return auth, command, row, None


def adopt_analysis(agents, actor, project_id, analysis_id, body, key):
    scoped = _AdoptionCommand(analysis_id=analysis_id, selection=body)
    with UnitOfWork(agents.engine) as uow:
        _, _, row, previous = _selection(uow, actor, project_id, scoped, key)
        if previous:
            return previous
        source, _ = registered_source(uow.connection, project_id, body.expected_source_ref)
        branch = _target_branch(uow.connection, project_id, source, None) if body.development else source.target_branch
    _, writable_globs, protected_globs, descriptor = verify_repository_head(
        agents.engineering_registration, source, body.expected_source_ref.revision,
        body.selected_paths, row.app_directory, selection="adoption", target_branch=branch,
    )
    checks = project_checks(descriptor, workflow=body.development.workflow) if body.development else None
    with UnitOfWork(agents.engine) as uow:
        db = uow.connection
        auth, command, row, previous = _selection(uow, actor, project_id, scoped, key)
        if previous:
            return previous
        registered_source(db, project_id, body.expected_source_ref)
        task_id = work_item_id = None
        if body.development:
            result = _start_development(
                uow, agents, actor, project_id, auth.resource_revision, command,
                body.expected_source_ref, checks, writable_globs, protected_globs, body.development,
                target_branch=branch, origin="adoption",
            )
            task_id = result.task.task_id
            work_item_id = db.execute(select(work_items.c.work_item_id).where(
                work_items.c.task_id == task_id,
                work_items.c.required.is_(True),
            )).scalar_one()
        adoption = DeploymentAdoption(
            adoption_id="adoption-" + command.command_id, analysis_id=analysis_id,
            decision=body.decision, selected_paths=body.selected_paths,
            task_id=task_id, work_item_id=work_item_id,
        )
        insert_deployment_adoption_in_uow(db, {
            "adoption_id": adoption.adoption_id, "analysis_id": analysis_id,
            "project_id": project_id, "expected_source_ref_json": row.source_ref_json,
            "decision": body.decision, "selected_paths_json": list(body.selected_paths),
            "task_id": task_id, "work_item_id": work_item_id, "created_by": actor.principal.subject_id,
        })
        save_result(db, command, adoption, status_code=201, authorization=auth)
        append_event(
            db, command_id=command.command_id, project_id=project_id,
            aggregate_kind="deployment_analysis", aggregate_id=analysis_id, aggregate_version=2,
            event_type="project.deployment_analysis_adopted", schema_version="deployment-adoption-r1",
            payload=adoption,
        )
        return adoption
