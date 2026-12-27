"""服务预检、依赖等待、停机替换与非 HTTP Worker 交接编排。"""

from __future__ import annotations

import time

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from . import archive_receipts, containers, worker_drain
from .ledger import RemoteError
from .loopback import entry_endpoints

_ALLOWED_DB_DRIVERS = frozenset({
    "postgresql", "postgres", "mysql", "mariadb", "sqlite", "mssql", "oracle", "mongodb", "redis", "rediss",
})


def application_url(value: str):
    """校验应用数据库连接串：支持多驱动、任意端口、查询参数与外部托管库主机名。"""
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise RemoteError("remote_database_secret_scope_invalid") from None
    driver_base = (url.drivername or "").split("+", 1)[0].lower()
    if driver_base not in _ALLOWED_DB_DRIVERS:
        raise RemoteError("remote_database_secret_scope_invalid")
    if driver_base != "sqlite":
        if not url.host or (url.port is not None and not (1 <= url.port <= 65535)):
            raise RemoteError("remote_database_secret_scope_invalid")
    return url


def preflight_references_and_mounts(backend, deployment) -> None:
    """无明文预检：核对引用完整、挂载路径/权限合法以及目标容器运行账号 UID/GID 可解析。"""
    plan = deployment.plan
    runtime = deployment.manifest.runtime
    config = plan.configuration.configuration
    secret_digests = plan.configuration.secret_digests

    for slot_name in runtime.secret_reference_contract:
        if not config.secret_refs.get(slot_name) or not secret_digests.get(slot_name):
            raise RemoteError("remote_secret_reference_unavailable")
    for slot_name, slot in runtime.config_file_contract.items():
        file_ref = config.config_files.get(slot_name)
        if slot.required and (file_ref is None or not file_ref.file_version_id or not file_ref.content_sha256):
            raise RemoteError("remote_config_file_unavailable")

    refs = config.secret_refs
    if (
        "POSTGRES_PASSWORD" in refs
        and "DATABASE_URL" in refs
        and refs["POSTGRES_PASSWORD"] == refs["DATABASE_URL"]
    ):
        raise RemoteError("remote_database_secret_scope_invalid")

    for role in plan.normalized_spec.services:
        specs, _ = containers.expected_readonly_mount_specs(
            plan, role, fallback_digests=getattr(backend, "_fallback_digests", None),
        )
        seen_targets: set[str] = set()
        has_secret_mount = False
        for item in specs:
            containers._check_mount_target(item["target"])
            if item["target"] in seen_targets:
                raise RemoteError("remote_mount_target_conflict")
            seen_targets.add(item["target"])
            if item["is_secret"]:
                has_secret_mount = True
                if item["mode"] not in {"0400", "0440"}:
                    raise RemoteError("remote_secret_file_permissions_invalid")
            elif item["mode"] not in {"0400", "0440", "0444"}:
                raise RemoteError("remote_mount_mode_invalid")
        if has_secret_mount:
            uid, _ = containers.resolve_container_uid_gid(backend.docker, plan, role)
            if uid is None:
                raise RemoteError("remote_secret_mount_ownership_unverified")


def check_database_container_only(backend, deployment, *, running: bool = False) -> None:
    plan = deployment.plan
    database = containers.database_service(plan)
    if database is None:
        return
    update = plan.step_inputs["service_update"]
    allow_db_restart = bool(update.get("allow_database_restart") or getattr(plan, "allow_database_restart", False))
    downtime = set(update.get("downtime_services") or ())
    if running or database in plan.expected_state.services:
        actual = backend.docker.inspect(plan.binding.namespace + "-" + database)
        previous = plan.expected_state.services.get(database)
        operation = previous.operation_id if previous else deployment.operation_id
        expected_image = (
            previous.loaded_image_id
            if (previous is not None and allow_db_restart and database in downtime)
            else update["expected_loaded_image_ids"][database]
        )
        if actual["Config"]["Labels"].get("cloudhelm.operation") != operation or actual["Image"] != expected_image:
            raise RemoteError("remote_actual_state_drift")
        containers.check_database_mount(backend.docker, plan, actual)


def wait_dependencies(backend, deployment, role: str, *, replaced: bool) -> None:
    plan = deployment.plan
    update = plan.step_inputs["service_update"]
    downtime = set(update.get("downtime_services") if "downtime_services" in update else plan.normalized_spec.services)
    for name, dependency in (plan.normalized_spec.services[role].depends_on or {}).items():
        if (name in downtime) != replaced:
            continue
        containers.wait_ready(
            backend.docker,
            plan.binding.namespace + "-" + name,
            condition=dependency.condition,
            deadline=time.monotonic() + 120,
        )


def _prepare_service_materials(backend, deployment, restart: list[str], grant_id: str | None) -> dict:
    prepared: dict[str, tuple[dict[str, str], tuple[list[dict], str | None]]] = {}
    for role in restart:
        backend.check_local_gate()
        backend._ensure_bundle_inputs(deployment, grant_id, services=(role,))
        env = backend._environment(deployment, role)
        if "DATABASE_URL" in env:
            application_url(env["DATABASE_URL"])
        cfg_files, sec_files = backend._service_file_inputs(deployment, role)
        precomputed = containers.materialize_readonly_files(
            backend.directory, deployment, role, cfg_files, sec_files, backend.revision,
            docker=backend.docker, fallback_digests=getattr(backend, "_fallback_digests", None),
        )
        prepared[role] = (env, precomputed)
    return prepared


def _stop_replaced_services(backend, deployment, restart: list[str]) -> tuple[dict[str, dict], bool]:
    plan = deployment.plan
    drain_results: dict[str, dict] = {}
    for role in reversed(restart):
        backend.check_local_gate()
        name = plan.binding.namespace + "-" + role
        if not any("/" + name in item["Names"] for item in containers.inventory(backend.docker, deployment)):
            continue
        if worker_drain.is_worker(plan, role):
            workload = worker_drain.workload_spec(plan, role) or {}
            record, should_fail = worker_drain.stop_and_drain(
                backend.docker,
                name,
                role,
                workload,
                stop_signal=plan.normalized_spec.services[role].stop_signal,
            )
            drain_results[role] = record
            if should_fail:
                return drain_results, True
        else:
            timeout = containers.parse_duration_seconds(
                plan.normalized_spec.services[role].stop_grace_period, default=20,
            )
            backend.docker.api("POST", f"/containers/{name}/stop?t={timeout}", expected=(204, 304))
            backend.docker.api("DELETE", "/containers/" + name)
    return drain_results, False


def _start_replaced_services(
    backend,
    deployment,
    restart: list[str],
    prepared: dict,
    *,
    init_roles: set[str],
    database: str | None,
) -> None:
    plan = deployment.plan
    for role in restart:
        wait_dependencies(backend, deployment, role, replaced=True)
        if worker_drain.is_worker(plan, role):
            worker_drain.wait_queues_healthy(backend.docker, plan, role)
        backend.check_local_gate()
        env, precomputed = prepared[role]
        containers.create_service(
            backend.docker, backend.resources, deployment, role,
            env, backend.revision, precomputed_readonly=precomputed,
        )
        if role in init_roles:
            containers.wait_ready(
                backend.docker, plan.binding.namespace + "-" + role,
                condition="service_completed_successfully", deadline=time.monotonic() + 120,
            )
        elif role == database:
            db_spec = plan.normalized_spec.services[database]
            db_cond = "service_healthy" if (db_spec.healthcheck and not db_spec.healthcheck.disable) else "service_started"
            containers.wait_ready(
                backend.docker, plan.binding.namespace + "-" + database,
                condition=db_cond, deadline=time.monotonic() + 120,
                failure="remote_database_readiness_unresolved",
            )
        elif worker_drain.is_queue(plan, role):
            containers.wait_ready(
                backend.docker, plan.binding.namespace + "-" + role,
                condition="service_healthy", deadline=time.monotonic() + 120,
            )


def execute_service_update(backend, deployment, step, *, grant_id: str | None = None) -> dict:
    plan = deployment.plan
    update = plan.step_inputs["service_update"]
    order = list(update.get("order") or plan.normalized_spec.services)
    downtime = set(update.get("downtime_services") if "downtime_services" in update else order)
    restart = [name for name in order if name in downtime]
    init_roles = containers.init_services(plan)
    if backend.loopback:
        backend.loopback.require_available(plan)
    if containers.database_service(plan) is None or step.kind == "approved_compensation":
        containers.verify_images(backend.docker, update, restart, local_tags=archive_receipts.local_tags(deployment))
    backend.check_local_gate()
    containers.prepare_storage(backend.docker, deployment, backend.revision, backend.resources.authorize_network)

    prepared = _prepare_service_materials(backend, deployment, restart, grant_id)
    database = containers.database_service(plan)
    for role in restart:
        wait_dependencies(backend, deployment, role, replaced=False)
    entry_roles = {role for role, _ in entry_endpoints(plan)}
    if backend.loopback and entry_roles.intersection(restart):
        backend.loopback.close(plan.binding.binding_id)

    drain_results, drain_failed = _stop_replaced_services(backend, deployment, restart)
    if drain_failed:
        return {
            "status": "failed_known",
            "reason_code": "remote_worker_drain_timeout",
            "worker_drain_results": drain_results,
        }
    _start_replaced_services(
        backend, deployment, restart, prepared, init_roles=init_roles, database=database,
    )
    if drain_results:
        return {"status": "succeeded", "worker_drain_results": drain_results}
    return {"status": "succeeded"}
