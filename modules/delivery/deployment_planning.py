"""用已验收的制品和最新节点状态生成通用部署计划。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta

from sqlalchemy import select

from modules.artifacts.locations import (
    resolve_artifact_delivery_routes,
    verify_registry_artifacts_registered,
)
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config, service_start_order
from modules.delivery.deployment_store import lock_binding, read_object, write_object
from modules.delivery.deployment_tables import deployment_closeouts, environment_revisions
from modules.delivery.environment_commands import check_resources
from modules.delivery.environment_secrets import get_active_registry_credential, validate_binding_references
from modules.maintenance.conflicts import environment_operation_conflict
from modules.releases.validation_recipe import delivery_digest, parameter_contract_digest
from modules.delivery.remote_capacity import remaining_target_capacity
from modules.delivery.target_facts import fresh_target, target_reconciliation_pending
from modules.releases.validity import require_release_valid
from packages.contracts.deployments.permits import PlanStep, STEP_LIMITS
from packages.contracts.deployments.records import DeploymentPlan
from packages.contracts.execution.resources import ResourceVector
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


def _release_migrations(manifest):
    try:
        return manifest.definition.deployment_migrations()
    except ValueError:
        raise TaskBoundaryError("deployment_migration_chain_required", status_code=422) from None


def _database_service_role(definition, services) -> str | None:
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
    return [role for role in order if role in init_set]


def _duration_seconds(duration: str | None, default: int = 5) -> int:
    if not duration:
        return default
    unit = duration.lstrip("0123456789")
    digits = duration.removesuffix(unit)
    if not digits.isdigit():
        return default
    value = int(digits)
    if unit == "h":
        return max(1, value * 3600)
    if unit == "m":
        return max(1, value * 60)
    if unit == "s":
        return max(1, value)
    if unit == "ms":
        return max(1, value // 1000)
    if unit == "us":
        return max(1, value // 1_000_000)
    if unit == "ns":
        return max(1, value // 1_000_000_000)
    return default


def _default_service_port(definition, normalized, role: str) -> int | None:
    service = normalized.services[role]
    if service.ports:
        return service.ports[0].target
    if service.expose:
        return service.expose[0]
    spec = definition.services.get(role)
    if spec is not None and spec.ports:
        return spec.ports[0]
    if definition.preview.mode != "none":
        for entry in definition.preview.all_entries():
            if entry.service == role:
                return entry.container_port
    return None


def _make_probe(
    *,
    service: str,
    kind: str,
    port: int | None = None,
    path: str | None = None,
    status_min: int | None = None,
    status_max: int | None = None,
    command: list[str] | None = None,
    timeout_seconds: int = 5,
) -> dict:
    return {
        "service": service,
        "kind": kind,
        "port": port,
        "path": path,
        "status_min": status_min,
        "status_max": status_max,
        "command": command,
        "timeout_seconds": timeout_seconds,
    }


def _collect_entry_endpoints(definition, normalized, order) -> list[dict]:
    primary_entry = definition.entry_service or (
        definition.preview.entry_service if definition.preview.mode != "none" else None
    )
    entry_order = list(order)
    if primary_entry in entry_order:
        entry_order.remove(primary_entry)
        entry_order.insert(0, primary_entry)
    return [
        {
            "service": role,
            "target_port": port.target,
            "published_port": port.published,
            "host_ip": port.host_ip,
        }
        for role in entry_order
        for port in normalized.services[role].ports
    ]


def _health_checks(
    definition,
    normalized,
    order,
    *,
    init_services: list[str],
    target_revision: str | None,
    migration_service: str | None,
    database_service: str | None,
) -> dict:
    init_set = set(init_services)
    required_services = [role for role in order if role not in init_set]
    entry_endpoints = _collect_entry_endpoints(definition, normalized, order)
    primary_entry = (
        entry_endpoints[0]["service"]
        if entry_endpoints
        else (
            definition.entry_service
            or (definition.preview.entry_service if definition.preview.mode != "none" else None)
        )
    )
    preview_entries = definition.preview.all_entries() if definition.preview.mode != "none" else ()
    acceptance_checks = (
        definition.acceptance.http_checks
        if definition.acceptance.mode == "http_checks" or definition.acceptance.http_checks
        else ()
    )

    probes: list[dict] = []
    seen_keys: set[tuple] = set()

    def _add_probe(item: dict) -> None:
        key = (
            item["service"],
            item["kind"],
            item["port"],
            item["path"],
            tuple(item["command"]) if item["command"] is not None else None,
        )
        if key not in seen_keys:
            seen_keys.add(key)
            probes.append(item)

    for role in required_services:
        before_count = len(probes)
        service_spec = definition.services.get(role)
        declared_hc = service_spec.healthcheck if service_spec is not None else None

        # 1. 优先采用项目描述符中声明的服务健康检查
        if declared_hc is not None and declared_hc.kind != "none":
            if declared_hc.kind == "http":
                port = declared_hc.port or _default_service_port(definition, normalized, role)
                if port is not None:
                    _add_probe(_make_probe(
                        service=role,
                        kind="http",
                        port=port,
                        path=declared_hc.path or "/",
                        status_min=declared_hc.status_min,
                        status_max=declared_hc.status_max,
                        timeout_seconds=declared_hc.timeout_seconds,
                    ))
            elif declared_hc.kind == "tcp":
                _add_probe(_make_probe(
                    service=role,
                    kind="tcp",
                    port=declared_hc.port,
                    timeout_seconds=declared_hc.timeout_seconds,
                ))
            elif declared_hc.kind == "exec":
                _add_probe(_make_probe(
                    service=role,
                    kind="exec",
                    command=list(declared_hc.command),
                    timeout_seconds=declared_hc.timeout_seconds,
                ))
            if len(probes) > before_count:
                continue

        # 2. 其次采用 Compose 中声明的 healthcheck
        compose_hc = normalized.services[role].healthcheck
        if compose_hc is not None and not compose_hc.disable and compose_hc.test != ("NONE",):
            if compose_hc.test[0] == "CMD":
                cmd = list(compose_hc.test[1:])
            elif compose_hc.test[0] == "CMD-SHELL":
                cmd = ["sh", "-c", " ".join(compose_hc.test[1:])]
            else:
                cmd = list(compose_hc.test)
            if cmd:
                _add_probe(_make_probe(
                    service=role,
                    kind="exec",
                    command=cmd,
                    timeout_seconds=_duration_seconds(compose_hc.timeout, 5),
                ))

        # 3. 结合 acceptance.http_checks 与 preview 入口补充 HTTP 探针
        http_added = False
        for check in acceptance_checks:
            target_role = check.service or primary_entry
            if target_role != role:
                continue
            port = _default_service_port(definition, normalized, role)
            if port is not None:
                _add_probe(_make_probe(
                    service=role,
                    kind="http",
                    port=port,
                    path=check.path,
                    status_min=min(check.expected_statuses),
                    status_max=max(check.expected_statuses),
                    timeout_seconds=5,
                ))
                http_added = True

        if not http_added and preview_entries:
            for entry in preview_entries:
                if entry.service != role:
                    continue
                _add_probe(_make_probe(
                    service=role,
                    kind="http",
                    port=entry.container_port,
                    path=entry.health_path,
                    status_min=200,
                    status_max=399,
                    timeout_seconds=5,
                ))
                http_added = True

        # 4. 无显式健康检查时：有端口按 TCP 探测，0 端口常驻服务按进程存活探测
        if len(probes) == before_count:
            default_port = _default_service_port(definition, normalized, role)
            if default_port is not None:
                _add_probe(_make_probe(
                    service=role,
                    kind="tcp",
                    port=default_port,
                    timeout_seconds=5,
                ))
            else:
                _add_probe(_make_probe(
                    service=role,
                    kind="process",
                    timeout_seconds=5,
                ))

    checks = {
        "window_seconds": 30,
        "required_services": required_services,
        "init_services": init_services,
        "database_revision": target_revision,
        "entry_service": primary_entry,
        "entry_endpoints": entry_endpoints,
        "probes": probes,
        "on_failure": "stop_and_reconcile",
    }
    if migration_service is not None:
        checks["migration_service"] = migration_service
    if database_service is not None:
        checks["database_service"] = database_service
    return checks


def _service_config_digest(manifest, config, normalized, role: str) -> str:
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
    effective_pids = (
        min(spec.pids_limit, limits.pids)
        if spec.pids_limit is not None
        else limits.pids
    )
    secrets = {
        name: {
            "ref": config.configuration.secret_refs.get(name),
            "digest": config.secret_digests.get(name),
        }
        for name, slot in sorted(manifest.runtime.secret_reference_contract.items())
        if role in slot.services
    }
    config_files = [
        item.model_dump(mode="json")
        for item in normalized.config_file_mounts.get(role, ())
    ]
    secret_files = [
        {
            **item.model_dump(mode="json"),
            "digest": config.secret_digests.get(item.slot),
        }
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
    return delivery_digest({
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
    })


service_config_digest = _service_config_digest


def _slot_binds_database_url(manifest, role: str, slot_name: str, slot) -> bool:
    if slot.kind != "env":
        return False
    if slot.target == "environment.DATABASE_URL":
        return True
    for env_key, _ in manifest.runtime._service_secret_env_bindings(role, slot_name, slot):
        if env_key == "DATABASE_URL":
            return True
    return False


def _service_points_to_database(manifest, normalized, role: str, database_role: str) -> bool:
    spec = normalized.services.get(role)
    if spec is None:
        return False
    if database_role in (spec.depends_on or {}):
        return True
    raw_url = spec.environment.get("DATABASE_URL") or ""
    if f"@{database_role}:" in raw_url or f"@{database_role}/" in raw_url or f"//{database_role}:" in raw_url:
        return True
    order = list(service_start_order(normalized.services))
    migration_role = _migration_service_role(manifest.definition, normalized.services, order, database_role)
    return role == migration_role


def _database_related_secret_slots(manifest, normalized, database_role: str | None) -> tuple[str, ...]:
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


def detect_database_secret_rotation(
    connection,
    project_id: str,
    manifest,
    config,
    state,
    *,
    normalized=None,
) -> tuple[str, ...]:
    """比对现网与目标配置，精确识别数据库服务及其 DATABASE_URL 的真实密钥变更槽位。"""
    norm_obj = normalized if normalized is not None else manifest.runtime
    database_role = _database_service_role(manifest.definition, norm_obj.services)
    if database_role is None:
        return ()
    live_db = state.services.get(database_role)
    if live_db is None:
        return ()
    candidate_slots = _database_related_secret_slots(manifest, norm_obj, database_role)
    if not candidate_slots:
        return ()

    prev_cache: dict[str, object | None] = {}

    def _load_prev(config_id: str | None):
        if not config_id or config_id == config.configuration.config_revision_id:
            return None
        if config_id not in prev_cache:
            try:
                prev_cache[config_id] = read_object(connection, project_id, "configuration", config_id).value
            except TaskBoundaryError:
                prev_cache[config_id] = None
        return prev_cache[config_id]

    rotated: set[str] = set()
    for slot_name in candidate_slots:
        slot = manifest.runtime.secret_reference_contract[slot_name]
        check_roles = (database_role,) if database_role in slot.services else slot.services
        for role in check_roles:
            live_svc = state.services.get(role)
            if live_svc is None or not live_svc.config_revision_id:
                continue
            prev_cfg = _load_prev(live_svc.config_revision_id)
            if prev_cfg is None:
                continue
            if (
                prev_cfg.configuration.secret_refs.get(slot_name) != config.configuration.secret_refs.get(slot_name)
                or prev_cfg.secret_digests.get(slot_name) != config.secret_digests.get(slot_name)
            ):
                rotated.add(slot_name)
                break
    return tuple(sorted(rotated))


def _dependent_services(normalized, seed_roles: set[str]) -> set[str]:
    affected = set(seed_roles)
    changed = True
    while changed:
        changed = False
        for role, spec in normalized.services.items():
            if role in affected:
                continue
            if any(dep in affected for dep in (spec.depends_on or {})):
                affected.add(role)
                changed = True
    return affected


def validate_registry_credentials(
    connection,
    project_id: str,
    registry_sources: tuple[RegistryImageSource, ...],
) -> None:
    """校验计划中引用的项目级镜像仓库凭据存在、未吊销且仓库主机一致。"""
    for source in registry_sources:
        if source.credential_id is None:
            continue
        try:
            credential = get_active_registry_credential(
                connection,
                project_id=project_id,
                credential_id=source.credential_id,
                registry_host=source.registry_host,
            )
        except TaskBoundaryError as error:
            status = 422 if error.status_code in {404, 422} else 409
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=status) from None
        if credential is None:
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=409)
        status = credential["status"] if isinstance(credential, Mapping) else getattr(credential, "status", "active")
        host = (
            credential["registry_host"]
            if isinstance(credential, Mapping)
            else getattr(credential, "registry_host", source.registry_host)
        )
        if status != "active" or host.lower() != source.registry_host.lower():
            raise TaskBoundaryError("deployment_registry_credential_invalid", status_code=409)


def check_database_secret_rotation_allowed(
    connection,
    project_id: str,
    manifest,
    config,
    state,
    *,
    allow_database_restart: bool,
    normalized=None,
) -> tuple[str, ...]:
    """检测数据库关联密钥槽位是否发生真实变更，未授权重启数据库时阻止执行。"""
    rotated = detect_database_secret_rotation(
        connection,
        project_id,
        manifest,
        config,
        state,
        normalized=normalized,
    )
    if rotated and not allow_database_restart:
        raise TaskBoundaryError("deployment_database_restart_required")
    return rotated


def check_baseline(connection, project_id, row, observation):
    state = observation.state
    applied_migrations = ()
    confirmed_release_id = row["confirmed_release_id"]
    confirmed_config_id = row["confirmed_config_revision_id"]
    confirmed_plan_id = row["confirmed_plan_id"]
    confirmed_source = row["confirmed_state_source"] or "none"
    mixed = confirmed_source == "emergency_handback" and confirmed_release_id is None
    if (
        state.environment_revision != row["environment_revision"]
        or state.release_id != confirmed_release_id
        or (not mixed and state.config_revision_id != confirmed_config_id)
        or state.unregistered_resources
    ):
        raise TaskBoundaryError("replan_required")
    if row["environment_revision"] == 0:
        if (
            state.services
            or state.database_revision is not None
            or state.release_id is not None
            or state.config_revision_id is not None
        ):
            raise TaskBoundaryError("first_installation_not_empty")
    elif mixed:
        from modules.delivery.emergency_reconciliation import mixed_release

        applied_migrations = _release_migrations(mixed_release(connection, project_id, row, observation))
    elif confirmed_release_id is None and confirmed_config_id is None and confirmed_source == "none":
        revision = connection.execute(select(environment_revisions.c.operation_id, environment_revisions.c.plan_id).where(
            environment_revisions.c.binding_id == row["binding_id"],
            environment_revisions.c.environment_revision == row["environment_revision"],
        )).one_or_none()
        if revision is None:
            raise TaskBoundaryError("replan_required")
        exists = connection.scalar(select(deployment_closeouts.c.operation_id).where(
            deployment_closeouts.c.operation_id == revision.operation_id,
            deployment_closeouts.c.project_id == project_id,
        ))
        if exists is None:
            raise TaskBoundaryError("replan_required")
        closeout = read_object(connection, project_id, "closeout", exists).value
        if (
            closeout.plan_id != revision.plan_id
            or closeout.binding_id != row["binding_id"]
            or closeout.environment_revision != row["environment_revision"]
            or closeout.target_id != observation.target_id
            or closeout.installation_id != observation.installation_id
            or state.services
            or state.database_revision is not None
        ):
            raise TaskBoundaryError("replan_required")
    else:
        if confirmed_release_id is None or confirmed_config_id is None:
            raise TaskBoundaryError("replan_required")
        current = read_object(connection, project_id, "release", confirmed_release_id).value
        confirmed_plan = (
            read_object(connection, project_id, "plan", confirmed_plan_id).value
            if confirmed_plan_id is not None
            else None
        )
        applied_migrations = _release_migrations(current)
        if set(state.services) != {item.role for item in current.artifacts}:
            raise TaskBoundaryError("replan_required")
        if confirmed_plan is not None and confirmed_plan.rollback_skip_migrations:
            expected_db_rev = (confirmed_plan.step_inputs.get("health_verify") or {}).get("database_revision")
            if state.database_revision != expected_db_rev:
                raise TaskBoundaryError("replan_required")
            if state.database_revision is not None and all(
                item.revision != state.database_revision for item in applied_migrations
            ):
                applied_migrations = ()
        elif applied_migrations:
            if state.database_revision != applied_migrations[-1].revision:
                raise TaskBoundaryError("replan_required")
        elif not current.definition.has_migrations and state.database_revision is not None:
            raise TaskBoundaryError("replan_required")
        for item in current.artifacts:
            service = state.services[item.role]
            expected = item.manifest_digest if service.docker_identity_kind == "oci_manifest" else item.config_digest
            if (
                service.manifest_digest != item.manifest_digest
                or service.config_digest != item.config_digest
                or service.loaded_image_id != expected
            ):
                raise TaskBoundaryError("replan_required")
    if row["active_operation_id"] is not None:
        raise TaskBoundaryError("environment_execution_pending")
    return applied_migrations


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
    if (
        not allow_database_restart
        or live_db is None
        or any(slot not in eligible_slots for slot in normalized_slots)
    ):
        raise TaskBoundaryError("deployment_plan_binding_invalid")
    return normalized_slots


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
    artifacts = {item.role: item for item in manifest.artifacts}
    definition = manifest.definition
    if definition.platform != target.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    if not definition.matches_services(manifest.artifacts) or set(artifacts) != set(normalized.services):
        raise TaskBoundaryError("release_artifact_roles_incomplete")

    effective_skip_migrations = bool(
        rollback_skip_migrations or getattr(target, "rollback_skip_migrations", False)
    )

    registry_map: dict[str, RegistryImageSource] = {}
    for source in registry_sources:
        artifact = artifacts.get(source.role)
        if (
            source.role in registry_map
            or artifact is None
            or source.platform != target.platform
            or source.platform != artifact.platform
            or source.manifest_digest != artifact.manifest_digest
            or source.config_digest != artifact.config_digest
        ):
            raise TaskBoundaryError("deployment_registry_source_invalid", status_code=422)
        registry_map[source.role] = source

    chain = _release_migrations(manifest)
    order = list(service_start_order(normalized.services))
    if not effective_skip_migrations and chain and (
        chain[:len(applied_migrations)] != applied_migrations
        or (state.database_revision is not None and all(item.revision != state.database_revision for item in chain))
    ):
        raise TaskBoundaryError("deployment_migration_baseline_incompatible")
    if state.release_id is not None and not recovery_of and set(state.services) != set(artifacts):
        raise TaskBoundaryError("replan_required")

    init_services = _init_services(normalized, order)
    init_set = set(init_services)
    database_role = _database_service_role(definition, normalized.services)
    migration_service = _migration_service_role(definition, normalized.services, order, database_role)
    target_revision = state.database_revision if effective_skip_migrations else (chain[-1].revision if chain else None)

    local_tags = {
        role: f"cloudhelm/{binding.namespace}/{role}:{item.config_digest[7:]}"
        for role, item in artifacts.items()
    }
    expected_loaded_image_ids = {
        role: item.manifest_digest if target.docker_identity_kind == "oci_manifest" else item.config_digest
        for role, item in artifacts.items()
    }
    service_config_digests = {
        role: _service_config_digest(manifest, config, normalized, role)
        for role in order
    }
    health = _health_checks(
        definition,
        normalized,
        order,
        init_services=init_services,
        target_revision=target_revision,
        migration_service=migration_service,
        database_service=database_role,
    )

    # 逐服务比对现网状态与目标启动输入摘要，精确计算待停机更新的服务与数据库凭据轮换。
    eligible_db_slots = set(_database_related_secret_slots(manifest, normalized, database_role))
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

    downtime_set: set[str] = set()
    for role in order:
        live = state.services.get(role)
        if role == database_role:
            if live is None:
                if not definition.has_migrations:
                    downtime_set.add(role)
            elif restart_database:
                downtime_set.add(role)
            continue
        expected_live_state = "completed" if role in init_set else "running"
        config_changed = (
            live.service_config_digest != service_config_digests[role]
            if (live is not None and live.service_config_digest is not None)
            else (live is not None and live.config_revision_id != config.configuration.config_revision_id)
        )
        if (
            live is None
            or live.state != expected_live_state
            or live.manifest_digest != artifacts[role].manifest_digest
            or live.config_digest != artifacts[role].config_digest
            or live.loaded_image_id != expected_loaded_image_ids[role]
            or config_changed
        ):
            downtime_set.add(role)

    if restart_database and database_role is not None:
        affected = _dependent_services(normalized, {database_role})
        for slot_name in effective_rotated_slots:
            slot = manifest.runtime.secret_reference_contract.get(slot_name)
            if slot is not None:
                affected.update(slot.services)
        downtime_set.update(affected)

    downtime_services = [role for role in order if role in downtime_set]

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

    inputs: dict[str, dict] = {
        "artifact_prepare": artifact_prepare,
        "runtime_input_check": {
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
        },
    }

    # 数据库前置准备步骤：首装迁移前初始化数据库；升级发生真实凭据轮换时在迁移或服务更新前轮换凭据。
    if not recovery_of and database_role is not None:
        if definition.has_migrations and not effective_skip_migrations and live_db is None:
            inputs["database_prepare"] = {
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
            inputs["database_prepare"] = {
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
        inputs["database_migrate"] = {
            "mode": "command",
            "service": migration_service,
            "database_service": database_role,
            "command": migrate_cmd,
            "version_command": version_cmd,
            "expected_database_revision": state.database_revision,
            "target_database_revision": target_revision,
            "allow_existing_database": True,
        }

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
    if effective_skip_migrations:
        service_update["rollback_skip_migrations"] = True
    inputs["service_update"] = service_update
    inputs["health_verify"] = health

    if recovery_of:
        if state.unregistered_resources:
            raise TaskBoundaryError("deployment_recovery_incompatible")
        if target_revision is not None and state.database_revision != target_revision:
            raise TaskBoundaryError("deployment_recovery_incompatible")
        if database_role is not None and live_db is not None and not allow_database_restart:
            if (
                live_db.state != "running"
                or live_db.loaded_image_id != expected_loaded_image_ids[database_role]
            ):
                raise TaskBoundaryError("deployment_recovery_incompatible")
        recovery_downtime: list[str] = []
        for role in order:
            live = state.services.get(role)
            if role == database_role:
                if live is None or restart_database:
                    recovery_downtime.append(role)
                continue
            expected_live_state = "completed" if role in init_set else "running"
            config_changed = (
                live.service_config_digest != service_config_digests[role]
                if (live is not None and live.service_config_digest is not None)
                else (live is not None and live.config_revision_id != config.configuration.config_revision_id)
            )
            if (
                live is None
                or live.state != expected_live_state
                or live.loaded_image_id != expected_loaded_image_ids[role]
                or live.manifest_digest != artifacts[role].manifest_digest
                or live.config_digest != artifacts[role].config_digest
                or (live.operation_id == recovery_of and live.release_id != manifest.release_id)
                or config_changed
            ):
                recovery_downtime.append(role)
        if restart_database and database_role is not None:
            affected = _dependent_services(normalized, {database_role})
            for slot_name in effective_rotated_slots:
                slot = manifest.runtime.secret_reference_contract.get(slot_name)
                if slot is not None:
                    affected.update(slot.services)
            recovery_downtime = [role for role in order if role in (set(recovery_downtime) | affected)]
        service_update["recovery_of"] = recovery_of
        service_update["downtime_services"] = recovery_downtime
        if registry_sources:
            inputs = {
                "artifact_prepare": inputs["artifact_prepare"],
                "runtime_input_check": inputs["runtime_input_check"],
                "service_update": service_update,
                "health_verify": inputs["health_verify"],
            }
        else:
            inputs = {
                "runtime_input_check": inputs["runtime_input_check"],
                "service_update": service_update,
                "health_verify": inputs["health_verify"],
            }
    return make_steps(inputs, state, recovery_of=recovery_of)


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


def create_plan(context, binding_id, request):
    connection = context.uow.connection
    if request.rollback_skip_migrations and request.recovery_of is not None:
        raise TaskBoundaryError("deployment_plan_input_binding_invalid", status_code=422)
    validate_registry_credentials(connection, context.project_id, request.registry_sources)
    release = read_object(connection, context.project_id, "release", request.release_id)
    require_release_valid(connection, context.project_id, request.release_id)
    config = read_object(connection, context.project_id, "configuration", request.config_revision_id).value
    row, binding = lock_binding(connection, context.project_id, binding_id)
    if config.revision != row["config_revision"]:
        raise TaskBoundaryError("replan_required")
    if config.binding_id != binding_id or config.parameter_contract_digest != parameter_contract_digest(release.value.runtime):
        raise TaskBoundaryError("deployment_configuration_mismatch", status_code=422)
    if request.recovery_of and target_reconciliation_pending(connection, binding.installation_id):
        raise TaskBoundaryError("target_executor_reconciliation_pending")
    target, observed, now = fresh_target(connection, binding)
    if environment_operation_conflict(
        connection,
        binding_id,
        active_deployment_operation_id=None if request.recovery_of else row["active_operation_id"],
        now=now,
    ) is not None:
        raise TaskBoundaryError("environment_execution_pending")
    if release.value.definition.platform != target.platform:
        raise TaskBoundaryError("deployment_platform_mismatch", status_code=422)
    applied_migrations = deployment_baseline(
        connection, context.project_id, row, observed, request.recovery_of, release.value, config,
    )
    if (
        request.expected_environment_revision != row["environment_revision"]
        or request.expected_state_digest != delivery_digest(observed.state)
    ):
        raise TaskBoundaryError("replan_required")
    if not now < request.start_before <= now + timedelta(hours=24):
        raise TaskBoundaryError("deployment_start_deadline_invalid", status_code=422)
    check_resources(config.resources, target)
    remaining = remaining_target_capacity(connection, target=target, exclude_binding_id=binding_id)
    if any(getattr(config.resources, key) > getattr(remaining, key) for key in ResourceVector.model_fields):
        raise TaskBoundaryError("deployment_target_capacity_exceeded")
    validate_binding_references(
        connection, context.project_id, binding_id, release.value.runtime, config.configuration,
        expected_secret_digests=config.secret_digests,
    )
    normalized = bind_environment_config(release.value.runtime, config.configuration)
    rotated_secret_slots = check_database_secret_rotation_allowed(
        connection,
        context.project_id,
        release.value,
        config,
        observed.state,
        allow_database_restart=request.allow_database_restart,
        normalized=normalized,
    )
    steps, inputs = plan_steps(
        release.value,
        binding,
        config,
        normalized,
        observed.state,
        target,
        applied_migrations=applied_migrations,
        recovery_of=request.recovery_of,
        registry_sources=request.registry_sources,
        allow_database_restart=request.allow_database_restart,
        rollback_skip_migrations=request.rollback_skip_migrations,
        rotated_secret_slots=rotated_secret_slots,
    )
    if any(step.kind not in target.supported_steps for step in steps):
        raise TaskBoundaryError("deployment_step_unsupported")
    if request.registry_sources:
        ok_registry, unverified = verify_registry_artifacts_registered(
            connection,
            context.project_id,
            request.registry_sources,
            artifacts=release.value.artifacts,
        )
        if not ok_registry:
            raise TaskBoundaryError("registry_artifact_unverified", object_ids=unverified)
    artifact_routes = ()
    if "artifact_prepare" in inputs:
        registry_roles = {item.role for item in request.registry_sources}
        archive_artifacts = tuple(
            item for item in release.value.artifacts if item.role not in registry_roles
        )
        if archive_artifacts:
            resolution = resolve_artifact_delivery_routes(
                connection,
                context.project_id,
                archive_artifacts,
                installation_id=binding.installation_id,
                target_platform=target.platform,
            )
            if not resolution.ok:
                missing_ids = tuple(f"{item.role}:{item.archive_digest}" for item in resolution.missing)
                reasons = {item.reason for item in resolution.missing}
                if "artifact_platform_mismatch" in reasons:
                    raise TaskBoundaryError(
                        "deployment_platform_mismatch", status_code=422, object_ids=missing_ids,
                    )
                if "artifact_not_registered" in reasons:
                    raise TaskBoundaryError("artifact_not_registered", object_ids=missing_ids)
                if "artifact_content_mismatch" in reasons:
                    raise TaskBoundaryError("artifact_content_mismatch", object_ids=missing_ids)
                if "artifact_location_corrupted" in reasons:
                    raise TaskBoundaryError("artifact_location_corrupted", object_ids=missing_ids)
                if "artifact_location_disabled" in reasons:
                    raise TaskBoundaryError("artifact_location_disabled", object_ids=missing_ids)
                raise TaskBoundaryError("artifact_location_unavailable", object_ids=missing_ids)
            artifact_routes = resolution.routes
    if "artifact_prepare" in inputs and inputs["artifact_prepare"]["archive_bytes"] > config.resources.disk_bytes:
        raise TaskBoundaryError("deployment_archive_space_insufficient")
    identity_body = {
        "project": context.project_id,
        "binding": binding_id,
        **request.model_dump(mode="json"),
        "manifest": release.digest,
        "configuration": delivery_digest(config),
        "executor": target.model_dump(mode="json"),
        "policy": context.authorization.envelope.policy_revision,
        "authorization": context.authorization.envelope.permission_revision,
    }
    if artifact_routes:
        identity_body["artifact_routes"] = [route.model_dump(mode="json") for route in artifact_routes]
    identity = delivery_digest(identity_body)
    plan = DeploymentPlan(
        plan_id="plan-" + identity[7:],
        project_id=context.project_id,
        release_id=request.release_id,
        manifest_digest=release.digest,
        variant_digest=release.value.variant_digest,
        binding=binding,
        executor_instance=target.executor_instance,
        generation=target.generation,
        platform=target.platform,
        docker_identity_kind=target.docker_identity_kind,
        registry_sources=request.registry_sources,
        artifact_routes=artifact_routes,
        allow_database_restart=request.allow_database_restart,
        expected_state=observed.state,
        expected_state_digest=delivery_digest(observed.state),
        configuration=config,
        normalized_spec=normalized,
        steps=steps,
        step_inputs=inputs,
        start_before=request.start_before,
        recovery_of=request.recovery_of,
        rollback_skip_migrations=request.rollback_skip_migrations,
        rollback_source_deployment_id=request.rollback_source_deployment_id,
        rollback_risk_summary=request.rollback_risk_summary,
        compensation="approved_compensation" if request.recovery_of else "stop_and_reconcile",
        max_runtime_seconds=sum(step.max_runtime_seconds for step in steps),
        policy_revision=context.authorization.envelope.policy_revision,
        authorization_revision=context.authorization.envelope.permission_revision,
    )
    return write_object(
        context,
        "plan",
        plan.plan_id,
        plan,
        task_id=release.value.task_id,
        delivery_id=request.delivery_id,
    )


def deployment_baseline(connection, project_id, row, observed, recovery_of, manifest, config):
    if not recovery_of:
        return check_baseline(connection, project_id, row, observed)
    from modules.delivery.cancel_application import stop_receipt
    from modules.delivery.remote_store import step_results

    if row["active_operation_id"] != recovery_of or row["environment_revision"] != observed.state.environment_revision:
        raise TaskBoundaryError("replan_required")
    original_id = connection.scalar(select(environment_revisions.c.plan_id).where(
        environment_revisions.c.operation_id == recovery_of,
        environment_revisions.c.binding_id == row["binding_id"],
        environment_revisions.c.environment_revision == row["environment_revision"],
    ))
    plan = read_object(connection, project_id, "plan", original_id)
    original = plan.value
    stopped = stop_receipt(connection, recovery_of, project_id=project_id)
    same_executor = observed.executor_instance == original.executor_instance and observed.generation == original.generation
    replacement = observed.executor_instance != original.executor_instance and observed.generation > original.generation
    if (
        not stopped
        or stopped.operation_id != recovery_of
        or stopped.plan_digest != plan.digest
        or stopped.executor_instance != original.executor_instance
        or stopped.generation != original.generation
        or stopped.control_revision != row["environment_revision"] + 1
        or stopped.state != observed.state
        or (observed.binding_id, observed.target_id, observed.installation_id) != (
            original.binding.binding_id, original.binding.target_id, original.binding.installation_id
        )
        or not (same_executor or replacement)
        or original.configuration != config
        or manifest.release_id not in (original.release_id, original.expected_state.release_id)
    ):
        raise TaskBoundaryError("deployment_recovery_unconfirmed")
    if not original.recovery_of:
        required = "database_migrate" if "database_migrate" in original.step_inputs else "runtime_input_check"
        result = step_results(connection, recovery_of).get(required)
        if result is None or result.status != "succeeded":
            raise TaskBoundaryError(
                "deployment_recovery_migration_unconfirmed"
                if required == "database_migrate"
                else "deployment_recovery_unconfirmed"
            )
    current = read_object(connection, project_id, "release", original.release_id).value
    chain = _release_migrations(current)
    target_chain = _release_migrations(manifest)
    if chain and target_chain and chain != target_chain:
        raise TaskBoundaryError("deployment_recovery_incompatible")
    role = _database_service_role(manifest.definition, manifest.runtime.services)
    if role is not None and role in observed.state.services:
        database = observed.state.services[role]
        db_artifact = next((item for item in manifest.artifacts if item.role == role), None)
        if (
            db_artifact is None
            or database.state != "running"
            or database.config_digest != db_artifact.config_digest
            or database.manifest_digest != db_artifact.manifest_digest
        ):
            raise TaskBoundaryError("deployment_recovery_incompatible")
    if target_chain and observed.state.database_revision != target_chain[-1].revision:
        raise TaskBoundaryError("deployment_recovery_incompatible")
    return target_chain or chain
