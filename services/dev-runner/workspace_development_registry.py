"""在开发环境意图受理前进行只读元数据与计划解析。"""

from __future__ import annotations

from packages.contracts.sandboxes.development import WorkspaceDevelopmentEnvironmentSpec

from modules.builds.toolchain import ProbeFailure
from modules.execution.engineering_registry import EngineeringRegistry, EngineeringRegistryError, load_registration
from .workspace_development_inputs import resolve_workspace_development_plan
from .workspace_development_source import observe_workspace_source


def registered_development_spec(*, binding, request, command_id, environment_id, current_environment):
    """只做只读观测和规格推导，不创建容器、不拉镜像、不写业务库。"""
    registration = load_registration()
    if registration is None:
        raise EngineeringRegistryError("engineering_execution_not_configured")
    registry = EngineeringRegistry(registration)
    with registry.admit(16 * 1024**2) as storage:
        source = observe_workspace_source(
            storage,
            binding,
            resolve_migration=True,
            existing_environment_id=environment_id if current_environment is not None else None,
        )
        plan = resolve_workspace_development_plan(storage, binding)
        after = observe_workspace_source(storage, binding)
        if source.manifest_digest != after.manifest_digest:
            raise ProbeFailure("workspace_development_source_changed_during_resolution")

        data_revision = plan.data_revision if current_environment is None else current_environment["data_revision"]
        if request.action == "reset_data":
            data_revision = request.target_data_revision
        data_generation = 0 if current_environment is None else current_environment["data_generation"]
        migration_revision = (
            source.migration.revision
            if source.migration is not None
            else (None if current_environment is None else current_environment["migration_revision"])
        )

        return WorkspaceDevelopmentEnvironmentSpec(
            environment_id=environment_id,
            binding=binding,
            storage_ref=registration.storage,
            profile_revision=plan.profile_revision,
            toolchain=None,
            source_manifest_digest=source.manifest_digest,
            original_lock_digest=plan.original_lock_digest,
            dependency_cache_key=plan.dependency_cache_key,
            migration_revision=migration_revision,
            data_revision=data_revision,
            data_generation=data_generation,
            services=tuple(svc.name for svc in plan.services),
            dev_image=plan.dev_image,
            setup_commands=plan.setup_commands,
        )
