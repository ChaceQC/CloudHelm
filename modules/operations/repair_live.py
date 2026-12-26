"""核对各服务的来源操作、线上版本和构建所用的 Git 提交。兼容无库项目与故障停机现场。"""

import time
from contextlib import closing, contextmanager
from datetime import timedelta
from importlib import import_module

from sqlalchemy import select

from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.writable_paths import DEFAULT_PROTECTED_GLOBS, project_writable_globs
from modules.builds.queries import read_build_intent
from modules.delivery.closeout_application import original_deployment
from modules.delivery.deployment_planning import _database_service_role
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import environment_revisions, target_observations
from modules.delivery.target_facts import fresh_target, latest_observation, target_reconciliation_pending
from modules.integration.git_merge import _create_ref, _reference, _target
from modules.integration.merge_builds import read_registered_candidate_source
from modules.operations.drift import effective_plan_id
from modules.operations.restart_tables import restart_unconfirmed
from modules.projects.deployment_inventory import _read_descriptor
from modules.repositories.revisions import read_source_revision
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.operations.repair import RepairSource
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME, ProjectDescriptor


def _current_downtime_services(db, project_id, binding_id, environment_revision):
    plan_id = db.scalar(select(effective_plan_id(binding_id, environment_revision)))
    if not plan_id:
        return None, None
    plan = read_object(db, project_id, "plan", plan_id).value
    downtime = set(plan.step_inputs.get("service_update", {}).get("downtime_services") or ())
    return plan, downtime


def _check_services(db, binding, release, state, config_id, identity):
    artifacts = {item.role: item for item in release.artifacts}
    if set(state.services) != artifacts.keys():
        raise TaskBoundaryError("repair_release_mismatch",
                                object_ids=tuple(sorted(artifacts.keys() ^ state.services.keys())))
    revisions = environment_revisions.c
    deployed = dict(db.execute(select(revisions.operation_id, revisions.plan_id).where(
        revisions.binding_id == binding.binding_id, revisions.environment_revision <= state.environment_revision,
        revisions.operation_id.in_({service.operation_id for service in state.services.values() if service.operation_id}),
    )).tuples().all())
    db_role = _database_service_role(release.definition, release.runtime.services)
    current_plan, current_downtime = _current_downtime_services(
        db, binding.project_id, binding.binding_id, state.environment_revision,
    )
    origins = {}
    for role, service in state.services.items():
        item = artifacts[role]
        image = item.manifest_digest if identity == "oci_manifest" else item.config_digest
        if (service.docker_identity_kind != identity or service.loaded_image_id != image
                or service.manifest_digest != item.manifest_digest or service.config_digest != item.config_digest):
            raise TaskBoundaryError("repair_image_mismatch", object_ids=(role,))
        if not service.release_id:
            raise TaskBoundaryError("repair_release_mismatch", object_ids=(role,))
        if not service.config_revision_id:
            raise TaskBoundaryError("repair_configuration_mismatch", object_ids=(role,))
        retained = (
            current_plan is not None
            and current_downtime is not None
            and role not in current_downtime
            and role in current_plan.expected_state.services
        )
        # 保留的数据库或未改动服务可沿用原发布和配置标签；其余服务必须与当前线上版本一致。
        if role != db_role and not retained:
            if service.release_id != release.release_id:
                raise TaskBoundaryError("repair_release_mismatch", object_ids=(role,))
            if service.config_revision_id != config_id:
                raise TaskBoundaryError("repair_configuration_mismatch", object_ids=(role,))
        operation = service.operation_id
        if operation not in deployed:
            raise TaskBoundaryError("repair_operation_mismatch", object_ids=(role,))
        if operation not in origins:
            _, plan, approval = original_deployment(db, binding.project_id, operation)
            if plan.object_id != deployed[operation]:
                raise TaskBoundaryError("repair_operation_mismatch", object_ids=(role,))
            origins[operation] = plan.value, approval
        origin, approval = origins[operation]
        update = origin.step_inputs["service_update"]
        if (origin.binding != binding or origin.release_id != service.release_id
                or approval.config_revision_id != service.config_revision_id
                or update["expected_loaded_image_ids"].get(role) != service.loaded_image_id
                or update["expected_config_digests"].get(role) != service.config_digest):
            raise TaskBoundaryError("repair_operation_mismatch", object_ids=(role,))


def live_source(db, row, binding, *, requested=None):
    project_id, binding_id = binding.project_id, binding.binding_id
    if (row["active_operation_id"] or target_reconciliation_pending(db, binding.installation_id)
            or restart_unconfirmed(db, binding_id)):
        raise TaskBoundaryError("repair_environment_busy")
    try:
        target, observation, now = fresh_target(db, binding)
    except TaskBoundaryError as error:
        if error.code == "target_state_unknown":
            resources = latest_observation(db, binding).state.unregistered_resources
            if resources:
                raise TaskBoundaryError("repair_environment_drift", object_ids=resources) from None
        raise
    state = observation.state
    # 节点每轮上报都会换编号。只要用户查看的观测仍新鲜，且现场和执行器未变，就使用最新观测。
    if requested and requested != observation.observation_id:
        history = target_observations.c
        same = db.scalar(select(history.observation_id).where(history.observation_id == requested,
            history.binding_id == binding_id, history.observed_at > now - timedelta(seconds=60),
            history.value_json["executor_instance"].astext == target.executor_instance,
            history.value_json["generation"].astext == str(target.generation),
            history.value_json["reconciled"].as_boolean(), history.value_json["state"] == state.model_dump(mode="json")))
        if not same:
            raise TaskBoundaryError("repair_observation_changed")
    if not row["release_id"] or not row["config_revision_id"] or state.environment_revision != row["environment_revision"]:
        raise TaskBoundaryError("repair_release_mismatch")
    release = read_object(db, project_id, "release", row["release_id"]).value
    migrations = release.definition.deployment_migrations()
    if migrations:
        db_role = _database_service_role(release.definition, release.runtime.services)
        db_running = db_role is None or (db_role in state.services and state.services[db_role].state == "running")
        if state.database_revision is not None and state.database_revision != migrations[-1].revision:
            raise TaskBoundaryError("repair_database_mismatch")
        if state.database_revision is None and db_running:
            raise TaskBoundaryError("repair_database_mismatch")
    elif not release.definition.has_migrations and state.database_revision is not None:
        raise TaskBoundaryError("repair_database_mismatch")
    _check_services(db, binding, release, state, row["config_revision_id"], target.docker_identity_kind)
    if state.unregistered_resources:
        raise TaskBoundaryError("repair_environment_drift", object_ids=state.unregistered_resources)
    # 容器故障停机时，节点上报的汇总 release_id 和 config_revision_id 可能为空，各服务标签已在上方核对完毕。
    if state.release_id is not None and state.release_id != release.release_id:
        raise TaskBoundaryError("repair_release_mismatch")
    if state.config_revision_id is not None and state.config_revision_id != row["config_revision_id"]:
        raise TaskBoundaryError("repair_configuration_mismatch")

    _, build = read_build_intent(db, release.build_operation_id)
    if (build.project_id != project_id or build.task_id != release.task_id
            or build.source_revision_id != release.source_revision_id
            or build.build_run_id != release.build_run_id or build.build_input_digest != release.build_input_digest
            or build.fixed_inputs.source_commit != release.source_commit):
        raise TaskBoundaryError("repair_repository_mismatch")
    if build.source_kind == "source_revision" or release.task_id is None:
        repository = read_source_revision(db, project_id, release.source_revision_id).source
    else:
        repository = read_registered_candidate_source(db, build.fixed_inputs.candidate.binding)
    if repository.source_id != release.repository_id:
        raise TaskBoundaryError("repair_repository_mismatch")
    if repository.access_mode != "read_write":
        raise TaskBoundaryError("managed_source_read_only")
    source = RepairSource(
        binding_id=binding_id,
        environment_id=binding.environment_id,
        observation_id=observation.observation_id,
        observed_at=observation.observed_at,
        environment_revision=state.environment_revision,
        release_id=release.release_id,
        config_revision_id=row["config_revision_id"],
        database_revision=state.database_revision,
        services=state.services,
        original_task_id=release.task_id,
        source_revision_id=release.source_revision_id,
        build_operation_id=release.build_operation_id,
        repository_id=repository.source_id,
        source_commit=release.source_commit,
    )
    return source, repository, build.fixed_inputs.source_manifest_digest


def read_commit_descriptor(
    git, repository, commit: str,
) -> tuple[tuple[str, ...], tuple[str, ...], ProjectDescriptor | None]:
    """从线上实际运行的提交读取项目描述和允许写入路径，供无原任务的故障修复使用。"""
    try:
        with git.open_commit(repository, commit) as (tree, read_file):
            files = {entry.path: entry for entry in tree.files}
            state, descriptor = _read_descriptor(files.get(DESCRIPTOR_FILENAME), read_file, [])
            if state in ("invalid", "restricted"):
                raise TaskBoundaryError("project_descriptor_unavailable")
            writable_globs, protected_globs = project_writable_globs(descriptor, None, app_directory=".")
            return writable_globs, protected_globs, descriptor
    except WorkspaceFileError:
        raise TaskBoundaryError("repair_commit_unavailable") from None


@contextmanager
def verified_repository(registration, source, repository, manifest_digest):
    """在数据库事务外检查可达性和构建时的文件清单，提交不可读时不改用分支头。"""
    registry = import_module("services.dev-runner.engineering_registry")
    try:
        with (registry.EngineeringRegistry(registration).admit(0) as storage,
              closing(GitObjectStore(storage.git_root)) as git):
            git.register_source(repository)
            tree = git.inspect_commit(repository, source.source_commit)
            if tree.manifest_digest != manifest_digest:
                raise TaskBoundaryError("repair_commit_unavailable")
            yield git
    except WorkspaceFileError:
        raise TaskBoundaryError("repair_commit_unavailable") from None
    except (OSError, registry.DevelopmentStorageError, registry.EngineeringRegistryError):
        raise TaskBoundaryError("repair_storage_unavailable") from None


def ensure_branch(git, repository, branch, commit):
    """只创建空引用。上次写入结果不明时查同一分支，绝不移动已有分支。"""
    with git.integration_repository(repository) as directory:
        deadline = time.monotonic() + 5
        if _reference(directory, repository, branch, deadline) is None:
            _create_ref(directory, branch, commit, deadline)
        elif _target(directory, repository.model_copy(update={"target_branch": branch}), deadline) != commit:
            raise TaskBoundaryError("repair_branch_conflict")
