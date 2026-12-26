"""本机应急服务恢复执行器：动态适配环境内任意已部署服务，兼容无库项目与通用版本查询。"""

from __future__ import annotations

from urllib.parse import quote

from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.maintenance.emergency import RecoveryPlan
from . import archive_receipts, containers, emergency_ledger, observations
from .ledger import RemoteError
from .loopback import entry_endpoints


def _database(backend, deployment, revision, *, target_service: str | None = None, require_db_running: bool = False):
    plan = deployment.plan
    db_role = containers.database_service(plan)
    has_migration_step = any(step.step_id == "database_migrate" for step in plan.steps)
    if db_role is None and not has_migration_step and revision is None:
        return
    binding = plan.binding
    if revision is not None:
        # 补偿部署或无迁移升级可能复用早期迁移记录，按绑定查最近一次成功提交的迁移。
        row = backend.ledger.db.execute(
            "SELECT operation,steps.digest FROM steps JOIN operations ON operations.id=steps.operation "
            "WHERE binding=? AND step='database_migrate' AND steps.status='succeeded' "
            "ORDER BY steps.rowid DESC LIMIT 1",
            (binding.binding_id,),
        ).fetchone()
        if row is None or (has_migration_step and not plan.recovery_of and row["operation"] != deployment.operation_id):
            raise RemoteError("emergency_migration_unconfirmed")
    db_running = True
    if db_role is not None:
        name = binding.namespace + "-" + db_role
        actual = backend.docker.inspect(name)
        db_running = bool(actual.get("State", {}).get("Running"))
        if (require_db_running or db_role != target_service) and not db_running:
            raise RemoteError("emergency_migration_unconfirmed")
        containers.check_database_mount(backend.docker, plan, actual)
    migrate = plan.step_inputs.get("database_migrate") or {}
    if revision is not None and migrate.get("version_command") and db_running:
        live_rev = backend._resolve_database_revision(deployment)
        if live_rev != revision:
            raise RemoteError("emergency_migration_unconfirmed")


def _live(backend, deployment, service: str, *, require_db_running: bool = False):
    plan, docker = deployment.plan, backend.docker
    binding = plan.binding
    backend.resources.verify(plan.configuration.resources)
    if not backend.has_managed_inputs(deployment):
        raise RemoteError("remote_secret_reference_unavailable")
    state = backend.observe(deployment)
    init_roles = containers.init_services(plan)
    expected_db_rev = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    expected_services = set(plan.normalized_spec.services)
    db_role = containers.database_service(plan)
    db_stopped_target = (service == db_role and not require_db_running and state.services.get(service) is not None
                         and state.services[service].state != "running")
    if (
        state.unregistered_resources
        or set(state.services) != expected_services
        or (expected_db_rev is not None and not db_stopped_target and state.database_revision != expected_db_rev)
        or any(
            item.state != ("completed" if role in init_roles else "running")
            for role, item in state.services.items()
            if role != service
        )
        or any(
            state.services[role].config_revision_id != plan.configuration.configuration.config_revision_id
            for role in expected_services
            if role != db_role
        )
    ):
        raise RemoteError("remote_actual_state_drift")

    namespace = binding.namespace
    for net_name, net_spec in plan.normalized_spec.networks.items():
        docker_net_name = f"{namespace}-{net_name}"
        network = docker.api("GET", "/networks/" + quote(docker_net_name, safe=""))
        owner = network.get("Labels") or {}
        expected_internal = net_spec.egress == "restricted"
        if (
            bool(network.get("Internal")) != expected_internal
            or network.get("Driver") != net_spec.driver
            or owner.get("cloudhelm.installation") != binding.installation_id
            or owner.get("cloudhelm.namespace") != namespace
        ):
            raise RemoteError("remote_network_ownership_conflict")

    # 迁移容器不带应用标签，单查登记过的服务会漏掉仍在执行的迁移。
    known = {"/" + namespace + "-" + role for role in state.services}
    for item in docker.api("GET", "/containers/json?all=1"):
        if any(name.startswith("/" + namespace + "-") and name not in known for name in item["Names"]):
            raise RemoteError("emergency_execution_unresolved")

    _database(
        backend,
        deployment,
        state.database_revision,
        target_service=service,
        require_db_running=require_db_running,
    )

    actual = docker.inspect(namespace + "-" + service)
    host = actual["HostConfig"]
    target = state.services[service]
    origin = deployment
    if target.operation_id and target.operation_id != deployment.operation_id:
        origin, _ = emergency_ledger.original(backend.ledger, target.operation_id)
    if (
        actual["Image"] != target.loaded_image_id
        or actual["State"]["Status"] not in ("running", "exited")
        or actual["Config"]["Labels"].get("cloudhelm.operation") != target.operation_id
        or host["CgroupParent"] != backend.resources.parent
        or host.get("Privileged")
        or not observations.container_matches_spec(
            docker, origin, service, actual, backend._environment(origin, service),
            mount_base_dir=backend.directory,
        )
    ):
        raise RemoteError("remote_actual_state_drift")
    return state, actual


def inspect(backend, deployment, action, service, source_operation_id) -> EnvironmentState:
    """拟定计划和确认执行时各查一次。归档或已装镜像不完整时禁止下载、补装。"""
    plan = deployment.plan
    init_roles = containers.init_services(plan)
    if service not in plan.normalized_spec.services or service in init_roles:
        raise RemoteError("emergency_action_denied")
    if action == "restore_compatible_artifact":
        source, status = emergency_ledger.original(backend.ledger, source_operation_id)
        current, old = deployment.plan, source.plan
        if (
            status != "succeeded"
            or old.binding != current.binding
            or old.expected_state.environment_revision >= current.expected_state.environment_revision
            or old.docker_identity_kind != current.docker_identity_kind
            or current.configuration != old.configuration
            or service not in old.normalized_spec.services
            or deployment.manifest.definition.deployment_migrations() != source.manifest.definition.deployment_migrations()
            or current.normalized_spec.services[service].model_dump(exclude={"image"})
            != old.normalized_spec.services[service].model_dump(exclude={"image"})
        ):
            raise RemoteError("emergency_source_incompatible")
        for step in old.steps:
            saved = backend.ledger.step(source.operation_id, step.step_id)
            if saved is None or saved["status"] != "succeeded" or saved["digest"] != step.input_digest:
                raise RemoteError("emergency_source_operation_invalid")
        receipt = archive_receipts.query_completed(backend.docker, source, backend.directory / source.operation_id)
        if receipt["status"] != "succeeded":
            raise RemoteError("emergency_archive_unconfirmed")
    elif action != "controlled_restart" or source_operation_id is not None:
        raise RemoteError("emergency_action_denied")
    state, _ = _live(backend, deployment, service)
    if action == "restore_compatible_artifact" and (
        state.services[service].loaded_image_id == old.step_inputs["service_update"]["expected_loaded_image_ids"][service]
    ):
        raise RemoteError("emergency_source_unchanged")
    return state


def execute(backend, deployment, plan: RecoveryPlan, check_start) -> EnvironmentState:
    """执行前已在同一把锁下调用 inspect，按创建响应里的容器 ID 启动，不重新解析镜像标签。"""
    role, docker = plan.service, backend.docker
    spec = deployment.plan.normalized_spec.services[role]
    stop_timeout = containers.parse_duration_seconds(spec.stop_grace_period, default=20)

    def write(method, path, payload=None):
        backend.resources.verify(deployment.plan.configuration.resources)
        check_start()
        return docker.api(method, path, payload)

    before, actual = _live(backend, deployment, role)
    if before != plan.before:
        raise RemoteError("remote_actual_state_drift")
    expected = dict(before.services)
    container_id = actual["Id"]
    path = "/containers/" + container_id
    source = deployment
    if plan.action == "controlled_restart":
        write("POST", f"{path}/restart?t={stop_timeout}")
        expected[role] = before.services[role].model_copy(update={"state": "running"})
    else:
        source, status = emergency_ledger.original(backend.ledger, plan.source_operation_id)
        if status != "succeeded" or source.plan_digest != plan.source_plan_digest:
            raise RemoteError("emergency_source_operation_invalid")
        old = source.plan
        artifact = next(item for item in source.manifest.artifacts if item.role == role)
        image = artifact.manifest_digest if old.docker_identity_kind == "oci_manifest" else artifact.config_digest
        expected[role] = ObservedService(
            state="running",
            operation_id=source.operation_id,
            release_id=old.release_id,
            config_revision_id=old.configuration.configuration.config_revision_id,
            loaded_image_id=image,
            docker_identity_kind=old.docker_identity_kind,
            manifest_digest=artifact.manifest_digest,
            config_digest=artifact.config_digest,
        )
        cfg_files, sec_files = backend._service_file_inputs(source, role)
        ro_mounts, ro_digest = containers._materialize_readonly_files(
            backend.directory, source, role, cfg_files, sec_files,
            old.expected_state.environment_revision + 1, docker=docker,
        )
        payload = containers.service_payload(
            backend.resources, source, role,
            backend._environment(source, role), old.expected_state.environment_revision + 1,
            readonly_mounts=ro_mounts, mounted_config_digest=ro_digest,
        )
        payload["Image"] = image
        payload["Labels"].update({
            "cloudhelm.recovery_operation": plan.recovery_operation_id,
            "cloudhelm.maintenance": plan.maintenance_id,
        })
        if (
            image != old.step_inputs["service_update"]["expected_loaded_image_ids"][role]
            or docker.api("GET", "/images/" + quote(image, safe="") + "/json")["Id"] != image
        ):
            raise RemoteError("remote_loaded_image_identity_mismatch")
        if actual["State"]["Running"]:
            write("POST", f"{path}/stop?t={stop_timeout}")
        if docker.inspect(container_id)["State"]["Status"] != "exited":
            raise RemoteError("emergency_execution_unresolved")
        write("DELETE", path)
        name = old.binding.namespace + "-" + role
        container_id = write("POST", "/containers/create?name=" + name, payload)["Id"]
        for net_name in containers.service_networks(old, role)[1:]:
            docker_net = f"{old.binding.namespace}-{net_name}"
            write(
                "POST",
                f"/networks/{quote(docker_net, safe='')}/connect",
                {"Container": container_id, "EndpointConfig": {"Aliases": [role]}},
            )
        write("POST", "/containers/" + container_id + "/start")

    # 切回旧入口服务后，回环代理按实际来源的容器标签确认转发目标。
    entry_roles = {r for r, _ in entry_endpoints(deployment.plan)}
    probe = source if plan.action == "restore_compatible_artifact" and role in entry_roles else deployment
    backend._health(probe, None)
    after, running = _live(backend, deployment, role, require_db_running=True)
    expected_db_rev = (deployment.plan.step_inputs.get("health_verify") or {}).get("database_revision")
    if (
        after.services != expected
        or (before.database_revision is not None and after.database_revision != before.database_revision)
        or (expected_db_rev is not None and after.database_revision != expected_db_rev)
        or running["Id"] != container_id
        or running["State"]["StartedAt"] == actual["State"]["StartedAt"]
    ):
        raise RemoteError("remote_actual_state_drift")
    return after
