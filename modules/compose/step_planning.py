"""纯内存部署步骤规划：供 Hub 计划生成与独立 Remote Agent 离线复算共用。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from modules.common.errors import TaskBoundaryError
from modules.compose.compose import service_start_order
from modules.compose.step_inputs import (
    build_artifact_prepare_input,
    build_database_inputs,
    build_runtime_input_check,
    build_service_update_input,
    make_steps,
)
from modules.compose.step_probes import _health_checks
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import STEP_LIMITS
from packages.contracts.releases.registry import RegistryImageSource

STEP_KINDS = (
    "artifact_prepare",
    "runtime_input_check",
    "database_prepare",
    "database_migrate",
    "service_update",
    "health_verify",
)
SUPPORTED_STEPS = (*STEP_KINDS, "approved_compensation")


def release_migrations(manifest):
    try:
        return manifest.definition.deployment_migrations()
    except ValueError:
        raise TaskBoundaryError("deployment_migration_chain_required", status_code=422) from None


def database_service_role(definition, services) -> str | None:
    if definition.migration_config is not None:
        return definition.migration_config.database_service
    if definition.migration_chain is not None:
        for role, spec in services.items():
            if "POSTGRES_DB" in spec.environment or "POSTGRES_USER" in spec.environment:
                return role
        if "postgres" in services:
            return "postgres"
    return None


def _migration_service_role(definition, services, order, database_role: str | None) -> str | None:
    if definition.migration_config is not None:
        return definition.migration_config.service
    if definition.migration_chain is not None:
        for role in order:
            if role != database_role and "DATABASE_URL" in services[role].environment:
                return role
        if definition.entry_service and definition.entry_service in services and definition.entry_service != database_role:
            return definition.entry_service
        if "backend" in services and database_role != "backend":
            return "backend"
        for role in order:
            if role != database_role:
                return role
        return order[0] if order else None
    return None


def _init_services(normalized, order) -> list[str]:
    init_set = {
        dep_role
        for svc in normalized.services.values()
        for dep_role, dep in (svc.depends_on or {}).items()
        if dep.condition == "service_completed_successfully"
    }
    for role, workload in (getattr(normalized, "workloads", None) or {}).items():
        if workload.kind == "init":
            init_set.add(role)
    return [role for role in order if role in init_set]


def service_config_digest(manifest, config, normalized, role: str) -> str:
    """纯函数计算单服务完整启动输入摘要，供规划停机范围与 Remote Agent 离线复算共用。"""
    spec = normalized.services[role]
    limits = config.resources
    effective_memory_bytes = (
        min(spec.mem_limit_bytes, limits.memory_mib * 1024**2)
        if spec.mem_limit_bytes is not None
        else limits.memory_mib * 1024**2
    )
    effective_cpu_millicores = (
        min(spec.cpus_millicores, limits.cpu_millicores)
        if spec.cpus_millicores is not None
        else limits.cpu_millicores
    )
    effective_pids = min(spec.pids_limit, limits.pids) if spec.pids_limit is not None else limits.pids
    secrets = {
        name: {
            "ref": config.configuration.secret_refs.get(name),
            "digest": config.secret_digests.get(name),
        }
        for name, slot in sorted(manifest.runtime.secret_reference_contract.items())
        if role in slot.services
    }
    config_files = [item.model_dump(mode="json") for item in normalized.config_file_mounts.get(role, ())]
    secret_files = [
        {**item.model_dump(mode="json"), "digest": config.secret_digests.get(item.slot)}
        for item in normalized.secret_file_mounts.get(role, ())
    ]
    inline_configs = [
        {
            "source": mount.source,
            "target": mount.target,
            "mode": mount.mode,
            "digest": (normalized.configs or {}).get(mount.source).content_digest
            if (normalized.configs or {}).get(mount.source) is not None
            else None,
        }
        for mount in (spec.configs or ())
    ]
    payload: dict = {
        "role": role,
        "spec": spec.model_dump(mode="json"),
        "secrets": secrets,
        "config_file_mounts": config_files,
        "secret_file_mounts": secret_files,
        "inline_configs": inline_configs,
        "effective_resources": {
            "memory_bytes": effective_memory_bytes,
            "cpu_millicores": effective_cpu_millicores,
            "pids": effective_pids,
        },
    }
    workload = (getattr(normalized, "workloads", None) or {}).get(role)
    if workload is not None:
        payload["workload"] = workload.model_dump(mode="json")
    return delivery_digest(payload)


def _slot_binds_database_url(manifest, role: str, slot_name: str, slot) -> bool:
    if slot.kind != "env":
        return False
    if slot.target == "environment.DATABASE_URL":
        return True
    return any(
        env_key == "DATABASE_URL"
        for env_key, _ in manifest.runtime._service_secret_env_bindings(role, slot_name, slot)
    )


def _service_points_to_database(manifest, normalized, role: str, database_role: str) -> bool:
    spec = normalized.services.get(role)
    if spec is None:
        return False
    if database_role in (spec.depends_on or {}):
        return True
    raw_url = spec.environment.get("DATABASE_URL") or ""
    if f"@{database_role}:" in raw_url or f"@{database_role}/" in raw_url or f"//{database_role}:" in raw_url:
        return True
    workloads = getattr(normalized, "workloads", None) or None
    order = list(service_start_order(normalized.services, workloads=workloads))
    return role == _migration_service_role(manifest.definition, normalized.services, order, database_role)


def database_related_secret_slots(manifest, normalized, database_role: str | None) -> tuple[str, ...]:
    """返回数据库服务自身密钥槽位以及指向该数据库服务的 DATABASE_URL 密钥槽位。"""
    if database_role is None:
        return ()
    slots: set[str] = set()
    for slot_name, slot in manifest.runtime.secret_reference_contract.items():
        if database_role in slot.services:
            slots.add(slot_name)
            continue
        for role in slot.services:
            if _slot_binds_database_url(manifest, role, slot_name, slot) and _service_points_to_database(
                manifest, normalized, role, database_role,
            ):
                slots.add(slot_name)
                break
    return tuple(sorted(slots))


def _dependent_services(normalized, seed_roles: set[str]) -> set[str]:
    affected = set(seed_roles)
    changed = True
    while changed:
        changed = False
        for role, spec in normalized.services.items():
            if role not in affected and any(dep in affected for dep in (spec.depends_on or {})):
                affected.add(role)
                changed = True
    return affected


def _resolve_effective_rotated_slots(
    *,
    eligible_slots: set[str],
    allow_database_restart: bool,
    live_db,
    db_config_changed: bool,
    rotated_secret_slots: Sequence[str] | None,
    target,
) -> list[str]:
    if rotated_secret_slots is not None:
        declared = list(rotated_secret_slots)
    elif hasattr(target, "step_inputs") and isinstance(getattr(target, "step_inputs", None), Mapping):
        step_inputs = target.step_inputs
        prep_slots = (step_inputs.get("database_prepare") or {}).get("rotated_secret_slots")
        if prep_slots is not None:
            declared = list(prep_slots)
        else:
            upd_slots = (step_inputs.get("service_update") or {}).get("rotated_secret_slots")
            declared = list(upd_slots) if upd_slots is not None else []
    else:
        declared = sorted(eligible_slots) if (allow_database_restart and db_config_changed and eligible_slots) else []

    normalized_slots = sorted(set(declared))
    if not normalized_slots:
        return []
    if not allow_database_restart or live_db is None or any(slot not in eligible_slots for slot in normalized_slots):
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    return normalized_slots


def _validate_plan_inputs(
    manifest,
    normalized,
    state,
    target,
    registry_sources: tuple[RegistryImageSource, ...],
    *,
    applied_migrations,
    recovery_of,
    effective_skip_migrations: bool,
) -> tuple[dict, list[str], tuple]:
    artifacts = {item.role: item for item in manifest.artifacts}
    definition = manifest.definition
    if definition.platform != target.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    if not definition.matches_services(manifest.artifacts) or set(artifacts) != set(normalized.services):
        raise TaskBoundaryError("release_artifact_roles_incomplete")

    seen_registry: set[str] = set()
    for source in registry_sources:
        artifact = artifacts.get(source.role)
        if (
            source.role in seen_registry
            or artifact is None
            or source.platform != target.platform
            or source.platform != artifact.platform
            or source.manifest_digest != artifact.manifest_digest
            or source.config_digest != artifact.config_digest
        ):
            raise TaskBoundaryError("deployment_registry_source_invalid", status_code=422)
        seen_registry.add(source.role)

    chain = release_migrations(manifest)
    workloads = getattr(normalized, "workloads", None) or None
    order = list(service_start_order(normalized.services, workloads=workloads))
    if not effective_skip_migrations and chain and (
        chain[:len(applied_migrations)] != applied_migrations
        or (state.database_revision is not None and all(item.revision != state.database_revision for item in chain))
    ):
        raise TaskBoundaryError("deployment_migration_baseline_incompatible")
    if state.release_id is not None and not recovery_of and set(state.services) != set(artifacts):
        raise TaskBoundaryError("replan_required")
    return artifacts, order, chain


def _resolve_database_restart(
    manifest,
    config,
    normalized,
    state,
    target,
    artifacts: dict,
    expected_loaded_image_ids: dict[str, str],
    service_config_digests: dict[str, str],
    database_role: str | None,
    *,
    allow_database_restart: bool,
    rotated_secret_slots: Sequence[str] | None,
) -> tuple[object | None, list[str], bool]:
    eligible_db_slots = set(database_related_secret_slots(manifest, normalized, database_role))
    live_db = state.services.get(database_role) if database_role is not None else None
    db_config_changed = (
        live_db is not None
        and database_role is not None
        and (
            live_db.service_config_digest != service_config_digests[database_role]
            if live_db.service_config_digest is not None
            else live_db.config_revision_id != config.configuration.config_revision_id
        )
    )
    db_image_changed = (
        live_db is not None
        and database_role is not None
        and (
            live_db.manifest_digest != artifacts[database_role].manifest_digest
            or live_db.config_digest != artifacts[database_role].config_digest
            or live_db.loaded_image_id != expected_loaded_image_ids[database_role]
        )
    )
    effective_rotated_slots = _resolve_effective_rotated_slots(
        eligible_slots=eligible_db_slots,
        allow_database_restart=allow_database_restart,
        live_db=live_db,
        db_config_changed=db_config_changed,
        rotated_secret_slots=rotated_secret_slots,
        target=target,
    )
    restart_database = (
        database_role is not None
        and live_db is not None
        and allow_database_restart
        and (bool(effective_rotated_slots) or db_image_changed or db_config_changed or live_db.state != "running")
    )
    return live_db, effective_rotated_slots, restart_database


def _expand_queue_worker_downtime(normalized, downtime_set: set[str]) -> set[str]:
    """队列服务停机更新时，必须同步停机排空所有依赖或关联的 Worker 服务。"""
    workloads = getattr(normalized, "workloads", None) or {}
    if not workloads:
        return downtime_set
    queue_roles = {role for role, spec in workloads.items() if spec.kind == "queue"}
    updated_queues = downtime_set & queue_roles
    if not updated_queues:
        return downtime_set
    worker_roles = {role for role, spec in workloads.items() if spec.kind == "worker"}
    dependent_all = _dependent_services(normalized, updated_queues)
    expanded = set(downtime_set)
    for worker in worker_roles:
        explicit_queues = set(normalized.services[worker].depends_on or ()) & queue_roles
        if worker in dependent_all or not explicit_queues or (explicit_queues & updated_queues):
            expanded.add(worker)
    return expanded


def _compute_downtime_services(
    manifest,
    config,
    normalized,
    state,
    order: list[str],
    artifacts: dict,
    expected_loaded_image_ids: dict[str, str],
    service_config_digests: dict[str, str],
    *,
    init_set: set[str],
    database_role: str | None,
    restart_database: bool,
    effective_rotated_slots: list[str],
    recovery_of=None,
) -> list[str]:
    downtime_set: set[str] = set()
    for role in order:
        live = state.services.get(role)
        if role == database_role:
            if (live is None and (recovery_of or not manifest.definition.has_migrations)) or (live is not None and restart_database):
                downtime_set.add(role)
            continue
        expected_live_state = "completed" if role in init_set else "running"
        config_changed = (
            live.service_config_digest != service_config_digests[role]
            if (live is not None and live.service_config_digest is not None)
            else (live is not None and live.config_revision_id != config.configuration.config_revision_id)
        )
        recovery_mismatch = bool(
            recovery_of and live is not None and live.operation_id == recovery_of and live.release_id != manifest.release_id
        )
        if (
            live is None
            or live.state != expected_live_state
            or live.manifest_digest != artifacts[role].manifest_digest
            or live.config_digest != artifacts[role].config_digest
            or live.loaded_image_id != expected_loaded_image_ids[role]
            or recovery_mismatch
            or config_changed
        ):
            downtime_set.add(role)

    if restart_database and database_role is not None:
        affected = _dependent_services(normalized, {database_role})
        for slot_name in effective_rotated_slots:
            if (slot := manifest.runtime.secret_reference_contract.get(slot_name)) is not None:
                affected.update(slot.services)
        downtime_set.update(affected)

    downtime_set = _expand_queue_worker_downtime(normalized, downtime_set)
    return [role for role in order if role in downtime_set]


def _check_worker_drain_budget(normalized, downtime_services: list[str], *, recovery_of) -> None:
    """核对全部待排空 Worker 的 drain_timeout_seconds 总和不超过单步骤最大运行时长上限。"""
    workloads = getattr(normalized, "workloads", None) or {}
    if not workloads:
        return
    limit, _ = STEP_LIMITS["approved_compensation" if recovery_of else "service_update"]
    total_drain = sum(
        workloads[role].drain_timeout_seconds
        for role in downtime_services
        if role in workloads and workloads[role].kind == "worker"
    )
    if total_drain > limit:
        raise TaskBoundaryError("deployment_worker_drain_exceeds_step_limit", status_code=422)


def _validate_recovery_state(state, target_revision, database_role, live_db, allow_database_restart, expected_loaded_image_ids) -> None:
    if state.unregistered_resources or (target_revision is not None and state.database_revision != target_revision):
        raise TaskBoundaryError("deployment_recovery_incompatible")
    if database_role is not None and live_db is not None and not allow_database_restart:
        if live_db.state != "running" or live_db.loaded_image_id != expected_loaded_image_ids[database_role]:
            raise TaskBoundaryError("deployment_recovery_incompatible")


def plan_steps(
    manifest,
    binding,
    config,
    normalized,
    state,
    target,
    *,
    applied_migrations=(),
    recovery_of=None,
    registry_sources: tuple[RegistryImageSource, ...] = (),
    allow_database_restart: bool = False,
    rollback_skip_migrations: bool = False,
    rotated_secret_slots: Sequence[str] | None = None,
):
    effective_skip_migrations = bool(rollback_skip_migrations or getattr(target, "rollback_skip_migrations", False))
    artifacts, order, chain = _validate_plan_inputs(
        manifest, normalized, state, target, registry_sources,
        applied_migrations=applied_migrations, recovery_of=recovery_of,
        effective_skip_migrations=effective_skip_migrations,
    )
    init_services = _init_services(normalized, order)
    database_role = database_service_role(manifest.definition, normalized.services)
    migration_service = _migration_service_role(manifest.definition, normalized.services, order, database_role)
    target_revision = state.database_revision if effective_skip_migrations else (chain[-1].revision if chain else None)
    local_tags = {role: f"cloudhelm/{binding.namespace}/{role}:{item.config_digest[7:]}" for role, item in artifacts.items()}
    expected_loaded_image_ids = {
        role: item.manifest_digest if target.docker_identity_kind == "oci_manifest" else item.config_digest
        for role, item in artifacts.items()
    }
    service_config_digests = {role: service_config_digest(manifest, config, normalized, role) for role in order}
    health = _health_checks(
        manifest.definition, normalized, order,
        init_services=init_services, target_revision=target_revision,
        migration_service=migration_service, database_service=database_role,
    )
    live_db, effective_rotated_slots, restart_database = _resolve_database_restart(
        manifest, config, normalized, state, target, artifacts, expected_loaded_image_ids,
        service_config_digests, database_role,
        allow_database_restart=allow_database_restart, rotated_secret_slots=rotated_secret_slots,
    )
    if recovery_of:
        _validate_recovery_state(state, target_revision, database_role, live_db, allow_database_restart, expected_loaded_image_ids)
    downtime_services = _compute_downtime_services(
        manifest, config, normalized, state, order, artifacts, expected_loaded_image_ids,
        service_config_digests, init_set=set(init_services), database_role=database_role,
        restart_database=restart_database, effective_rotated_slots=effective_rotated_slots, recovery_of=recovery_of,
    )
    _check_worker_drain_budget(normalized, downtime_services, recovery_of=recovery_of)

    artifact_prepare = build_artifact_prepare_input(manifest, config, local_tags, registry_sources)
    runtime_input_check = build_runtime_input_check(binding, config, normalized, local_tags)
    service_update = build_service_update_input(
        binding, normalized, target, artifacts, local_tags, expected_loaded_image_ids,
        service_config_digests, order=order, downtime_services=downtime_services,
        init_services=init_services, allow_database_restart=allow_database_restart,
        effective_rotated_slots=effective_rotated_slots,
        effective_skip_migrations=effective_skip_migrations, recovery_of=recovery_of,
    )
    if recovery_of:
        inputs = {"artifact_prepare": artifact_prepare} if registry_sources else {}
        inputs.update({"runtime_input_check": runtime_input_check, "service_update": service_update, "health_verify": health})
        return make_steps(inputs, state, recovery_of=recovery_of)

    db_inputs = build_database_inputs(
        manifest, binding, state, local_tags, expected_loaded_image_ids, service_config_digests,
        database_role=database_role, migration_service=migration_service, target_revision=target_revision,
        live_db=live_db, allow_database_restart=allow_database_restart,
        effective_rotated_slots=effective_rotated_slots,
        effective_skip_migrations=effective_skip_migrations, recovery_of=None,
    )
    inputs = {
        "artifact_prepare": artifact_prepare,
        "runtime_input_check": runtime_input_check,
        **db_inputs,
        "service_update": service_update,
        "health_verify": health,
    }
    return make_steps(inputs, state, recovery_of=None)
