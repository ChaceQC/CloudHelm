"""核对各服务的来源操作、线上版本和构建所用的 Git 提交；支持混合版本按受影响服务定位来源，彻底脱离原任务依赖。"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing, contextmanager
from datetime import timedelta
from importlib import import_module
import time

from sqlalchemy import func, select

from modules.builds.queries import read_build_intent
from modules.collaboration.errors import TaskBoundaryError
from modules.collaboration.writable_paths import project_writable_globs
from modules.delivery.closeout_application import original_deployment
from modules.delivery.deployment_planning import _database_service_role
from modules.delivery.deployment_store import lock_binding, read_object
from modules.delivery.deployment_tables import environment_revisions, target_observations
from modules.delivery.environment_state import (
    confirmed_plan_record,
    require_live_source_ready,
    resolve_environment_runtime,
)
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.integration.git_merge import _create_ref, _reference, _target
from modules.maintenance.conflicts import environment_operation_conflict
from modules.operations.application import read_incident
from modules.projects.deployment_inventory import _read_descriptor
from modules.repositories.revisions import read_registered_repository, read_source_revision
from modules.workspaces.git_objects import GitObjectStore
from modules.workspaces.safe_paths import WorkspaceFileError
from packages.contracts.operations.repair import RepairSource
from packages.contracts.projects.descriptor import DESCRIPTOR_FILENAME, ProjectDescriptor


def _normalize_target_services(names: Sequence[str] | None) -> tuple[str, ...]:
    if not names:
        return ()
    seen: list[str] = []
    for name in names:
        if isinstance(name, str):
            trimmed = name.strip()
            if trimmed and trimmed not in seen:
                seen.append(trimmed)
                if len(seen) >= 16:
                    break
    return tuple(seen)


def _check_service_origin(db, binding, role, service, artifact, identity, deployed, origins):
    image = artifact.manifest_digest if identity == "oci_manifest" else artifact.config_digest
    if (
        service.docker_identity_kind != identity
        or service.loaded_image_id != image
        or service.manifest_digest != artifact.manifest_digest
        or service.config_digest != artifact.config_digest
    ):
        raise TaskBoundaryError("repair_image_mismatch", object_ids=(role,))
    if not service.release_id:
        raise TaskBoundaryError("repair_release_mismatch", object_ids=(role,))
    if not service.config_revision_id:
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
    if (
        origin.binding != binding
        or origin.release_id != service.release_id
        or approval.config_revision_id != service.config_revision_id
        or update["expected_loaded_image_ids"].get(role) != service.loaded_image_id
        or update["expected_config_digests"].get(role) != service.config_digest
    ):
        raise TaskBoundaryError("repair_operation_mismatch", object_ids=(role,))


def _check_services(db, row, binding, release, state, config_id, identity):
    artifacts = {item.role: item for item in release.artifacts}
    if set(state.services) != artifacts.keys():
        raise TaskBoundaryError(
            "repair_release_mismatch",
            object_ids=tuple(sorted(artifacts.keys() ^ state.services.keys())),
        )
    revisions = environment_revisions.c
    deployed = dict(
        db.execute(
            select(revisions.operation_id, revisions.plan_id).where(
                revisions.binding_id == binding.binding_id,
                revisions.environment_revision <= state.environment_revision,
                revisions.operation_id.in_(
                    {service.operation_id for service in state.services.values() if service.operation_id}
                ),
            )
        ).tuples().all()
    )
    db_role = _database_service_role(release.definition, release.runtime.services)
    confirmed_obj = confirmed_plan_record(db, row)
    current_plan = confirmed_obj.value if confirmed_obj is not None else None
    current_downtime = (
        set((current_plan.step_inputs.get("service_update") or {}).get("downtime_services") or ())
        if current_plan is not None
        else None
    )
    origins = {}
    for role, service in state.services.items():
        _check_service_origin(db, binding, role, service, artifacts[role], identity, deployed, origins)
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


def _check_selected_services(db, binding, release, state, selected_services: tuple[str, ...], identity):
    """混合版本场景下，逐一核对选定修复服务的镜像摘要、来源发布与历史部署审批。"""
    artifacts = {item.role: item for item in release.artifacts}
    selected_ops = {
        state.services[role].operation_id
        for role in selected_services
        if role in state.services and state.services[role].operation_id
    }
    revisions = environment_revisions.c
    deployed = (
        dict(
            db.execute(
                select(revisions.operation_id, revisions.plan_id).where(
                    revisions.binding_id == binding.binding_id,
                    revisions.environment_revision <= state.environment_revision,
                    revisions.operation_id.in_(selected_ops),
                )
            ).tuples().all()
        )
        if selected_ops
        else {}
    )
    origins = {}
    for role in selected_services:
        service = state.services.get(role)
        artifact = artifacts.get(role)
        if service is None or artifact is None:
            raise TaskBoundaryError("repair_source_unverified", object_ids=(role,))
        if service.release_id != release.release_id:
            raise TaskBoundaryError("repair_release_mismatch", object_ids=(role,))
        _check_service_origin(db, binding, role, service, artifact, identity, deployed, origins)


def _select_mixed_release(runtime, selected: tuple[str, ...]) -> tuple[str, str]:
    if not selected:
        raise TaskBoundaryError("repair_target_services_required")
    release_ids: set[str] = set()
    for svc_name in selected:
        svc = runtime.services.get(svc_name)
        if (
            svc is None
            or svc.state == "missing"
            or svc.status in {"drifted", "unverified"}
            or not svc.origin_release_id
            or not svc.origin_config_revision_id
        ):
            raise TaskBoundaryError("repair_source_unverified", object_ids=(svc_name,))
        release_ids.add(svc.origin_release_id)
    if len(release_ids) > 1:
        raise TaskBoundaryError("repair_services_multiple_releases", object_ids=tuple(sorted(release_ids)))
    release_id = next(iter(release_ids))
    config_id = runtime.services[selected[0]].origin_config_revision_id
    return release_id, config_id


def _resolve_release_repository(db, project_id: str, release):
    """直接经由构建记录、source_revisions 与 repositories 核验仓库和提交，绝不经原任务兜底。"""
    _, build = read_build_intent(db, release.build_operation_id)
    if (
        build.project_id != project_id
        or build.repository_id != release.repository_id
        or build.build_run_id != release.build_run_id
        or build.build_input_digest != release.build_input_digest
        or build.fixed_inputs.source_commit != release.source_commit
    ):
        raise TaskBoundaryError("repair_repository_mismatch")

    if release.source_kind == "source_revision":
        if not release.source_revision_id or build.source_revision_id != release.source_revision_id:
            raise TaskBoundaryError("repair_repository_mismatch")
        resolved = read_source_revision(db, project_id, release.source_revision_id)
        if (
            resolved.record.repository_id != release.repository_id
            or resolved.record.commit_sha != release.source_commit
        ):
            raise TaskBoundaryError("repair_repository_mismatch")
        repository = resolved.source
    elif release.source_revision_id:
        # task_merge 来自候选构建，source_revision_id 可能是合入后的新版本或开发起点版本。
        resolved = read_source_revision(db, project_id, release.source_revision_id)
        if resolved.record.repository_id != release.repository_id:
            raise TaskBoundaryError("repair_repository_mismatch")
        if (
            resolved.record.commit_sha != release.source_commit
            and release.source_revision_id != build.source_revision_id
        ):
            raise TaskBoundaryError("repair_repository_mismatch")
        repository = resolved.source
    else:
        _, repository = read_registered_repository(db, project_id, release.repository_id)

    if repository.source_id != release.repository_id:
        raise TaskBoundaryError("repair_repository_mismatch")
    if repository.access_mode != "read_write":
        raise TaskBoundaryError("managed_source_read_only")
    return repository, build.fixed_inputs.source_manifest_digest


def resolve_live_source(
    db,
    row,
    binding,
    *,
    incident=None,
    requested: str | None = None,
    target_services: Sequence[str] = (),
):
    """在已锁环境行上核验线上运行来源（兼容单版本与混合版本），返回 RepairSource、仓库与清单摘要。"""
    project_id, binding_id = binding.project_id, binding.binding_id
    now = db.scalar(select(func.clock_timestamp()))
    if (
        environment_operation_conflict(
            db,
            binding_id,
            active_deployment_operation_id=row["active_operation_id"],
            now=now,
        )
        is not None
        or target_reconciliation_pending(db, binding.installation_id)
    ):
        raise TaskBoundaryError("repair_environment_busy")

    runtime = resolve_environment_runtime(db, project_id, row, now)
    if runtime.observation_status in {"executor_takeover_pending", "missing", "stale"}:
        require_live_source_ready(runtime)

    if runtime.version_status in {"uninitialized", "not_deployed"}:
        raise TaskBoundaryError("repair_source_not_deployed")
    if runtime.version_status in {"unknown", "unverified"}:
        raise TaskBoundaryError(
            "repair_source_unverified",
            object_ids=runtime.observation_issues or (),
        )

    explicit_services = _normalize_target_services(target_services)
    incident_services = _normalize_target_services(incident.affected_services if incident is not None else ())

    if runtime.version_status == "mixed":
        require_live_source_ready(runtime)
        selected = explicit_services or incident_services
        effective_release_id, effective_config_id = _select_mixed_release(runtime, selected)
        resolved_target_services = selected
    elif runtime.version_status == "confirmed":
        require_live_source_ready(runtime)
        effective_release_id = runtime.effective_release_id or runtime.confirmed_release_id
        effective_config_id = runtime.effective_config_revision_id or runtime.confirmed_config_revision_id
        if not effective_release_id or not effective_config_id:
            raise TaskBoundaryError("repair_source_unverified")
        if explicit_services:
            for svc_name in explicit_services:
                svc = runtime.services.get(svc_name)
                if svc is None or svc.state == "missing" or svc.status in {"drifted", "unverified"}:
                    raise TaskBoundaryError("repair_source_unverified", object_ids=(svc_name,))
            resolved_target_services = explicit_services
        else:
            resolved_target_services = tuple(svc for svc in incident_services if svc in runtime.services)
    else:
        raise TaskBoundaryError("repair_source_unverified")

    target, observation, now = fresh_target(db, binding)
    state = observation.state
    # 节点每轮上报都会换编号。只要用户查看的观测仍新鲜，且现场和执行器未变，就使用最新观测。
    if requested and requested != observation.observation_id:
        history = target_observations.c
        same = db.scalar(
            select(history.observation_id).where(
                history.observation_id == requested,
                history.binding_id == binding_id,
                history.observed_at > now - timedelta(seconds=60),
                history.value_json["executor_instance"].astext == target.executor_instance,
                history.value_json["generation"].astext == str(target.generation),
                history.value_json["reconciled"].as_boolean(),
                history.value_json["state"] == state.model_dump(mode="json"),
            )
        )
        if not same:
            raise TaskBoundaryError("repair_source_changed")

    if state.environment_revision != row["environment_revision"]:
        raise TaskBoundaryError("repair_release_mismatch")
    if state.unregistered_resources:
        raise TaskBoundaryError("repair_environment_drift", object_ids=state.unregistered_resources)

    release = read_object(db, project_id, "release", effective_release_id).value
    if runtime.version_status == "confirmed":
        confirmed_obj = confirmed_plan_record(db, row)
        migrations = release.definition.deployment_migrations()
        if confirmed_obj is not None and confirmed_obj.value.rollback_skip_migrations:
            expected_db_rev = (confirmed_obj.value.step_inputs.get("health_verify") or {}).get("database_revision")
            if state.database_revision != expected_db_rev:
                raise TaskBoundaryError("repair_database_mismatch")
        elif migrations:
            db_role = _database_service_role(release.definition, release.runtime.services)
            db_running = db_role is None or (db_role in state.services and state.services[db_role].state == "running")
            if state.database_revision is not None and state.database_revision != migrations[-1].revision:
                raise TaskBoundaryError("repair_database_mismatch")
            if state.database_revision is None and db_running:
                raise TaskBoundaryError("repair_database_mismatch")
        elif not release.definition.has_migrations and state.database_revision is not None:
            raise TaskBoundaryError("repair_database_mismatch")
        _check_services(db, row, binding, release, state, effective_config_id, target.docker_identity_kind)
        # 容器故障停机时，节点上报的汇总 release_id 和 config_revision_id 可能为空，各服务标签已在上方核对完毕。
        if state.release_id is not None and state.release_id != release.release_id:
            raise TaskBoundaryError("repair_release_mismatch")
        if state.config_revision_id is not None and state.config_revision_id != effective_config_id:
            raise TaskBoundaryError("repair_configuration_mismatch")
    else:
        _check_selected_services(
            db, binding, release, state, resolved_target_services, target.docker_identity_kind,
        )

    repository, manifest_digest = _resolve_release_repository(db, project_id, release)
    source = RepairSource(
        binding_id=binding_id,
        environment_id=binding.environment_id,
        observation_id=observation.observation_id,
        observed_at=observation.observed_at,
        environment_revision=state.environment_revision,
        release_id=release.release_id,
        config_revision_id=effective_config_id,
        database_revision=state.database_revision,
        services=state.services,
        target_services=resolved_target_services,
        source_revision_id=release.source_revision_id,
        build_operation_id=release.build_operation_id,
        repository_id=repository.source_id,
        source_commit=release.source_commit,
    )
    return source, repository, manifest_digest


def live_source(
    db,
    project_id: str,
    incident_id: str,
    *,
    target_services: tuple[str, ...] = (),
    requested: str | None = None,
) -> RepairSource:
    """按故障和目标服务核验当前线上版本来源，返回不依赖原任务的 RepairSource。"""
    incident = read_incident(db, project_id, incident_id)
    row, binding = lock_binding(db, project_id, incident.binding_id)
    source, _, _ = resolve_live_source(
        db,
        row,
        binding,
        incident=incident,
        requested=requested,
        target_services=target_services,
    )
    return source


def read_commit_descriptor(
    git, repository, commit: str,
) -> tuple[tuple[str, ...], tuple[str, ...], ProjectDescriptor | None]:
    """从线上实际运行的提交读取项目描述和允许写入路径，若无描述文件则使用安全默认范围。"""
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
        with (
            registry.EngineeringRegistry(registration).admit(0) as storage,
            closing(GitObjectStore(storage.git_root)) as git,
        ):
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
