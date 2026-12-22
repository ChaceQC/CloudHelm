"""采纳只创建开发输入和工作项，不写 Git 或用户接管的工作区。"""

from contextlib import closing
from importlib import import_module

from sqlalchemy import insert, select

from database.commands import save_result
from database.uow import UnitOfWork
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.guards import read_task
from modules.collaboration.project_inputs import create_bound_task, handbook_checks
from modules.collaboration.tables import work_items
from modules.collaboration.writable_paths import project_writable_paths
from modules.integration.git_merge import MergeGitStore
from modules.projects.deployment_analysis import project_command, read_adoption, registered_source
from modules.projects.deployment_inventory import _read_descriptor
from modules.projects.deployment_tables import deployment_adoptions, deployment_analyses
from modules.sync.events import append_event
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.project_descriptor import DESCRIPTOR_FILENAME
from packages.contracts.p1.reference_requests import ReferenceTaskResult
from packages.contracts.p2.deployment_analysis import AdoptDeployment, DeploymentAdoption


class _AdoptionCommand(Contract):
    analysis_id: Identifier
    selection: AdoptDeployment


def _check_head(registration, source, commit, paths, directory="."):
    registry = import_module("services.dev-runner.engineering_registry")
    try:
        with (registry.EngineeringRegistry(registration).admit(0) as storage,
              closing(GitObjectStore(storage.git_root)) as git):
            git.register_source(source)
            if MergeGitStore(git).current_tip(source) != commit:
                raise TaskBoundaryError("deployment_source_changed")
            if not paths:
                return
            with git.open_commit(source, commit) as (tree, read_file):
                files = {entry.path: entry for entry in tree.files}
                for folder in dict.fromkeys((".", directory)):
                    path = DESCRIPTOR_FILENAME if folder == "." else folder + "/" + DESCRIPTOR_FILENAME
                    state, descriptor = _read_descriptor(files.get(path), read_file, [])
                    if state in ("invalid", "restricted"):
                        raise TaskBoundaryError("project_descriptor_unavailable")
                    try:
                        project_writable_paths(paths, descriptor, app_directory=folder)
                    except ValueError:
                        raise TaskBoundaryError("project_writable_path_not_allowed", status_code=422) from None
    except WorkspaceFileError:
        raise TaskBoundaryError("source_commit_unavailable") from None
    except (OSError, registry.DevelopmentStorageError, registry.EngineeringRegistryError):
        raise TaskBoundaryError("source_storage_unavailable", status_code=503) from None


def _start_development(uow, agents, actor, project_id, revision, command, ref, checks, paths, development):
    return create_bound_task(uow, actor, project_id, revision, command.command_id, ref, checks,
        title=development.title, goal=development.goal, budget=development.budget, paths=paths,
        human_test=development.human_test, mode=development.collaboration_mode, client=agents.client)


def create_project_task(agents, actor, project_id, body, key):
    with UnitOfWork(agents.engine) as uow:
        _, _, previous = project_command(uow, actor, project_id, body, key, "project-development-r1", write=True)
        if previous:
            return ReferenceTaskResult.model_validate(previous.result)
        source, _ = registered_source(uow.connection, project_id, body.source_ref)
    _check_head(agents.engineering_registration, source, body.source_ref.revision, body.writable_paths)
    checks = handbook_checks(body.acceptance)
    with UnitOfWork(agents.engine) as uow:
        auth, command, previous = project_command(uow, actor, project_id, body, key, "project-development-r1", write=True)
        if previous:
            return ReferenceTaskResult.model_validate(previous.result)
        result = _start_development(uow, agents, actor, project_id, body.expected_project_revision, command,
                                    body.source_ref, checks, body.writable_paths, body)
        save_result(uow.connection, command, result, status_code=201, authorization=auth)
        return result


def _selection(uow, actor, project_id, scoped, key):
    db, body = uow.connection, scoped.selection
    auth, command, previous = project_command(uow, actor, project_id, scoped, key, "deployment-adoption-r1",
                                                write=bool(body.selected_paths))
    if previous:
        return auth, command, None, DeploymentAdoption.model_validate(previous.result)
    a = deployment_analyses.c
    row = db.execute(select(deployment_analyses).where(
        a.project_id == project_id, a.analysis_id == scoped.analysis_id).with_for_update()).one_or_none()
    if row is None:
        raise TaskBoundaryError("deployment_analysis_not_found", status_code=404)
    if row.source_ref_json != body.expected_source_ref.model_dump(mode="json"):
        raise TaskBoundaryError("deployment_source_changed")
    if not row.handoff_json or read_task(db, row.task_id)["state"] != "completed":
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
    _check_head(agents.engineering_registration, source, body.expected_source_ref.revision,
                body.selected_paths, row.app_directory)
    checks = handbook_checks(body.development.acceptance) if body.development else None
    with UnitOfWork(agents.engine) as uow:
        db = uow.connection
        auth, command, row, previous = _selection(uow, actor, project_id, scoped, key)
        if previous:
            return previous
        task_id = work_item_id = None
        if body.development:
            result = _start_development(uow, agents, actor, project_id, auth.resource_revision, command,
                body.expected_source_ref, checks, body.selected_paths, body.development)
            task_id = result.task.task_id
            work_item_id = db.execute(select(work_items.c.work_item_id).where(
                work_items.c.task_id == task_id)).scalar_one()
        adoption = DeploymentAdoption(adoption_id="adoption-" + command.command_id, analysis_id=analysis_id,
            decision=body.decision, selected_paths=body.selected_paths, task_id=task_id, work_item_id=work_item_id)
        db.execute(insert(deployment_adoptions).values(adoption_id=adoption.adoption_id, analysis_id=analysis_id,
            project_id=project_id, expected_source_ref_json=row.source_ref_json, decision=body.decision,
            selected_paths_json=list(body.selected_paths), task_id=task_id, work_item_id=work_item_id,
            created_by=actor.principal.subject_id))
        save_result(db, command, adoption, status_code=201, authorization=auth)
        append_event(db, command_id=command.command_id, project_id=project_id, aggregate_kind="deployment_analysis",
            aggregate_id=analysis_id, aggregate_version=2, event_type="project.deployment_analysis_adopted",
            schema_version="deployment-adoption-r1", payload=adoption)
        return adoption
