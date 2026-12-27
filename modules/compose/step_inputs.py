"""纯内存部署步骤输入与 PlanStep 组装：供 step_planning 与 Remote Agent 离线复算共用。"""

from __future__ import annotations

from modules.common.errors import TaskBoundaryError
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import PlanStep, STEP_LIMITS
from packages.contracts.releases.registry import RegistryImageSource


def build_artifact_prepare_input(
    manifest,
    config,
    local_tags: dict[str, str],
    registry_sources: tuple[RegistryImageSource, ...],
) -> dict:
    artifact_prepare: dict = {
        "delivery_mode": "registry" if registry_sources else "archive",
        "artifacts": {item.role: item.model_dump(mode="json") for item in manifest.artifacts},
        "local_tags": local_tags,
        "verify": ["archive_sha256", "config_digest", "platform", "loaded_image_id"],
        "pull": "never",
        "build": False,
        "archive_bytes": sum({item.storage_id: item.archive_bytes for item in manifest.artifacts}.values()),
        "total_writable_disk_limit_bytes": config.resources.disk_bytes,
        "require_load_unpack_space_preflight": True,
    }
    if registry_sources:
        artifact_prepare["registry_sources"] = {
            item.role: {
                "registry_host": item.registry_host,
                "repository": item.repository,
                "reference": item.reference,
                "manifest_digest": item.manifest_digest,
                "config_digest": item.config_digest,
                "platform": item.platform,
                "credential_id": item.credential_id,
                "max_bytes": item.max_bytes,
            }
            for item in registry_sources
        }
    return artifact_prepare


def build_runtime_input_check(binding, config, normalized, local_tags: dict[str, str]) -> dict:
    return {
        "spec": normalized.model_dump(mode="json"),
        "namespace": binding.namespace,
        "local_tags": local_tags,
        "resources": config.resources.model_dump(mode="json"),
        "resource_scope": "all_processes_and_writable_storage",
        "secret_refs": config.configuration.secret_refs,
        "secret_digests": config.secret_digests,
        "config_files": {
            key: value.model_dump(mode="json")
            for key, value in config.configuration.config_files.items()
        },
        "networks": list(normalized.networks),
        "volumes": list(normalized.volumes),
    }


def build_database_inputs(
    manifest,
    binding,
    state,
    local_tags: dict[str, str],
    expected_loaded_image_ids: dict[str, str],
    service_config_digests: dict[str, str],
    *,
    database_role: str | None,
    migration_service: str | None,
    target_revision: str | None,
    live_db,
    allow_database_restart: bool,
    effective_rotated_slots: list[str],
    effective_skip_migrations: bool,
    recovery_of,
) -> dict[str, dict]:
    definition = manifest.definition
    db_inputs: dict[str, dict] = {}
    if not recovery_of and database_role is not None:
        if definition.has_migrations and not effective_skip_migrations and live_db is None:
            db_inputs["database_prepare"] = {
                "mode": "init",
                "namespace": binding.namespace,
                "database_service": database_role,
                "local_tag": local_tags[database_role],
                "expected_loaded_image_id": expected_loaded_image_ids[database_role],
                "service_config_digest": service_config_digests[database_role],
                "rotated_secret_slots": [],
                "allow_database_restart": bool(allow_database_restart),
                "migration_service": migration_service,
                "target_database_revision": target_revision,
            }
        elif live_db is not None and allow_database_restart and effective_rotated_slots:
            db_inputs["database_prepare"] = {
                "mode": "rotate",
                "namespace": binding.namespace,
                "database_service": database_role,
                "local_tag": local_tags[database_role],
                "expected_loaded_image_id": expected_loaded_image_ids[database_role],
                "service_config_digest": service_config_digests[database_role],
                "rotated_secret_slots": effective_rotated_slots,
                "allow_database_restart": True,
                "migration_service": migration_service,
                "target_database_revision": target_revision,
            }

    if definition.has_migrations and not effective_skip_migrations:
        if not migration_service:
            raise TaskBoundaryError("deployment_migration_chain_required", status_code=422)
        if definition.migration_config is not None:
            migrate_cmd = list(definition.migration_config.command)
            version_cmd = (
                list(definition.migration_config.version_command)
                if definition.migration_config.version_command is not None
                else None
            )
        else:
            migrate_cmd = ["alembic", "upgrade", "head"]
            version_cmd = None
        db_inputs["database_migrate"] = {
            "mode": "command",
            "service": migration_service,
            "database_service": database_role,
            "command": migrate_cmd,
            "version_command": version_cmd,
            "expected_database_revision": state.database_revision,
            "target_database_revision": target_revision,
            "allow_existing_database": True,
        }
    return db_inputs


def build_service_update_input(
    binding,
    normalized,
    target,
    artifacts: dict,
    local_tags: dict[str, str],
    expected_loaded_image_ids: dict[str, str],
    service_config_digests: dict[str, str],
    *,
    order: list[str],
    downtime_services: list[str],
    init_services: list[str],
    allow_database_restart: bool,
    effective_rotated_slots: list[str],
    effective_skip_migrations: bool,
    recovery_of,
) -> dict:
    service_update: dict = {
        "namespace": binding.namespace,
        "spec_digest": normalized.plan_digest,
        "local_tags": local_tags,
        "docker_identity_kind": target.docker_identity_kind,
        "expected_loaded_image_ids": expected_loaded_image_ids,
        "expected_config_digests": {role: item.config_digest for role, item in artifacts.items()},
        "service_config_digests": service_config_digests,
        "order": order,
        "downtime_services": downtime_services,
        "init_services": init_services,
        "allow_database_restart": bool(allow_database_restart),
        "rotated_secret_slots": effective_rotated_slots,
        "pull": "never",
        "build": False,
    }
    workloads = getattr(normalized, "workloads", None) or {}
    if workloads:
        service_update["workloads"] = {
            role: workloads[role].model_dump(mode="json")
            for role in order
            if role in workloads
        }
        service_update["queue_services"] = [
            role for role in order if role in workloads and workloads[role].kind == "queue"
        ]
        service_update["worker_services"] = [
            role for role in order if role in workloads and workloads[role].kind == "worker"
        ]
    if effective_skip_migrations:
        service_update["rollback_skip_migrations"] = True
    if recovery_of:
        service_update["recovery_of"] = recovery_of
    return service_update


def make_steps(inputs, state, *, recovery_of=None):
    steps, previous = [], {"initial_state_digest": delivery_digest(state)}
    for step_id, value in inputs.items():
        kind = "approved_compensation" if recovery_of and step_id == "service_update" else step_id
        post = {"required_fact": kind + "_verified", "subject_digest": delivery_digest(value)}
        limit, stop_mode = STEP_LIMITS[kind]
        value["preconditions"] = previous
        value["postconditions"] = post
        steps.append(PlanStep(
            step_id=step_id,
            kind=kind,
            input_ref=step_id,
            input_digest=delivery_digest(value),
            preconditions_digest=delivery_digest(previous),
            postconditions_digest=delivery_digest(post),
            max_runtime_seconds=limit,
            stop_mode=stop_mode,
            result_query_ref="original-operation-" + kind,
        ))
        previous = post
    return tuple(steps), inputs
