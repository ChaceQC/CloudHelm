"""P4 本机演练只操作一个应用容器。外层持有维护锁、绑定锁和已批准的恢复意图。"""

from packages.contracts.p1.delivery_records import EnvironmentState, ObservedService
from packages.contracts.p1.emergency_contracts import RecoveryPlan
from . import archive_receipts, containers, emergency_ledger
from .ledger import RemoteError


def _database(backend, deployment, revision):
    # 补偿部署可能没有自己的迁移步骤，按绑定查最近一次成功提交的迁移。
    binding = deployment.plan.binding
    row = backend.ledger.db.execute(
        "SELECT operation,steps.digest FROM steps JOIN operations ON operations.id=steps.operation "
        "WHERE binding=? AND step='database_migrate' AND steps.status='succeeded' "
        "ORDER BY steps.rowid DESC LIMIT 1", (binding.binding_id,)).fetchone()
    if row is None or (not deployment.plan.recovery_of and row["operation"] != deployment.operation_id):
        raise RemoteError("emergency_migration_unconfirmed")
    name = binding.namespace + "-postgres"
    volume = backend.docker.api("GET", "/volumes/" + binding.namespace + "-database")
    labels = volume.get("Labels") or {}
    if (labels.get("cloudhelm.installation") != binding.installation_id
            or labels.get("cloudhelm.namespace") != binding.namespace
            or not any(mount.get("Name") == volume["Name"] and mount.get("Source") == volume["Mountpoint"]
                and mount.get("Destination") == "/var/lib/postgresql/data"
                for mount in backend.docker.inspect(name)["Mounts"])):
        raise RemoteError("remote_volume_ownership_conflict")
    # 只查目标库，不启动迁移容器。psql 在 SQL 字符串位置引用各标识符。
    result = backend.docker.command("exec", "-i", name, "psql", "-XqAt", "-U", "reference_owner",
        "-d", "reference_notes", "-v", "ON_ERROR_STOP=1", "-v", "operation=" + row["operation"],
        "-v", "digest=" + row["digest"], "-v", "installation=" + binding.installation_id,
        "-v", "revision=" + revision, "-f", "-", input_bytes=b"""
        BEGIN READ ONLY;
        SELECT 1 FROM cloudhelm_delivery.operations
         WHERE operation_id=:'operation' AND input_digest=:'digest' AND target_revision=:'revision'
           AND (SELECT installation_id FROM cloudhelm_delivery.installation)=:'installation'
           AND (SELECT version_num FROM public.alembic_version)=:'revision'
           AND NOT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory'
               AND database=(SELECT oid FROM pg_database WHERE datname=current_database()));
        COMMIT;
    """)
    if result.strip() != b"1":
        raise RemoteError("emergency_migration_unconfirmed")


def _live(backend, deployment, service):
    plan, docker = deployment.plan, backend.docker
    binding = plan.binding
    backend.resources.verify(plan.configuration.resources)
    if not set(plan.configuration.configuration.secret_refs.values()) <= set(backend.available_secret_refs()):
        raise RemoteError("remote_secret_reference_unavailable")
    state = backend.observe(deployment)
    if (state.unregistered_resources or set(state.services) != {"postgres", "backend", "frontend"}
            or state.database_revision != plan.step_inputs["health_verify"]["database_revision"]
            or any(item.state != "running" for role, item in state.services.items() if role != service)
            or any(state.services[role].config_revision_id != plan.configuration.configuration.config_revision_id
                for role in ("backend", "frontend"))):
        raise RemoteError("remote_actual_state_drift")
    namespace = binding.namespace
    network = docker.api("GET", "/networks/" + namespace + "-application")
    owner = network.get("Labels") or {}
    if (not network["Internal"] or network["Driver"] != "bridge"
            or owner.get("cloudhelm.installation") != binding.installation_id
            or owner.get("cloudhelm.namespace") != namespace):
        raise RemoteError("remote_network_ownership_conflict")
    # 迁移容器不带应用标签，单查登记过的服务会漏掉仍在执行的迁移。
    known = {"/" + namespace + "-" + role for role in state.services}
    for item in docker.api("GET", "/containers/json?all=1"):
        if any(name.startswith("/" + namespace + "-") and name not in known for name in item["Names"]):
            raise RemoteError("emergency_execution_unresolved")
    _database(backend, deployment, state.database_revision)
    actual = docker.inspect(namespace + "-" + service)
    host = actual["HostConfig"]
    limits = plan.configuration.resources
    target = state.services[service]
    image = docker.api("GET", "/images/" + target.loaded_image_id + "/json")
    if (actual["Image"] != target.loaded_image_id or actual["State"]["Status"] not in ("running", "exited")
            or actual["Config"]["Labels"].get("cloudhelm.operation") != target.operation_id
            or image["Id"] != actual["Image"]
            or any(actual["Config"].get(key) != image["Config"].get(key) for key in ("Cmd", "Entrypoint"))
            # Docker 29 的镜像可以省略默认用户，容器则返回空字符串。
            or actual["Config"].get("User", "") != image["Config"].get("User", "")
            or host["Memory"] != limits.memory_mib * 1024**2 or host["NanoCpus"] != limits.cpu_millicores * 1_000_000
            or host["PidsLimit"] != limits.pids
            or host["CgroupParent"] != backend.resources.parent or host["Privileged"] or actual["Mounts"]):
        raise RemoteError("remote_actual_state_drift")
    return state, actual


def inspect(backend, deployment, action, service, source_operation_id) -> EnvironmentState:
    """拟定计划和确认执行时各查一次。归档或已装镜像不完整时禁止下载、补装。"""
    if service not in ("backend", "frontend"):
        raise RemoteError("emergency_action_denied")
    if action == "restore_compatible_artifact":
        source, status = emergency_ledger.original(backend.ledger, source_operation_id)
        current, old = deployment.plan, source.plan
        if (status != "succeeded" or old.binding != current.binding
                or old.expected_state.environment_revision >= current.expected_state.environment_revision
                or old.docker_identity_kind != current.docker_identity_kind or current.configuration != old.configuration
                or deployment.manifest.definition.deployment_migrations() != source.manifest.definition.deployment_migrations()
                or current.normalized_spec.services[service].model_dump(exclude={"image"})
                != old.normalized_spec.services[service].model_dump(exclude={"image"})):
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
            state.services[service].loaded_image_id == old.step_inputs["service_update"]["expected_loaded_image_ids"][service]):
        raise RemoteError("emergency_source_unchanged")
    return state


def execute(backend, deployment, plan: RecoveryPlan, check_start) -> EnvironmentState:
    """执行前已在同一把锁下调用 inspect，按创建响应里的容器 ID 启动，不重新解析镜像标签。"""
    role, docker = plan.service, backend.docker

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
    if plan.action == "controlled_restart":
        write("POST", path + "/restart?t=20")
        expected[role] = before.services[role].model_copy(update={"state": "running"})
    else:
        source, status = emergency_ledger.original(backend.ledger, plan.source_operation_id)
        if status != "succeeded" or source.plan_digest != plan.source_plan_digest:
            raise RemoteError("emergency_source_operation_invalid")
        old = source.plan
        artifact = next(item for item in source.manifest.artifacts if item.role == role)
        image = artifact.manifest_digest if old.docker_identity_kind == "oci_manifest" else artifact.config_digest
        expected[role] = ObservedService(state="running", operation_id=source.operation_id,
            release_id=old.release_id, config_revision_id=old.configuration.configuration.config_revision_id,
            loaded_image_id=image, docker_identity_kind=old.docker_identity_kind,
            manifest_digest=artifact.manifest_digest, config_digest=artifact.config_digest)
        payload = containers.service_payload(backend.resources, source, role,
            backend._environment(deployment, role), old.expected_state.environment_revision + 1)
        payload["Image"] = image
        payload["Labels"].update({"cloudhelm.recovery_operation": plan.recovery_operation_id,
            "cloudhelm.maintenance": plan.maintenance_id})
        if (image != old.step_inputs["service_update"]["expected_loaded_image_ids"][role]
                or docker.api("GET", "/images/" + image + "/json")["Id"] != image):
            raise RemoteError("remote_loaded_image_identity_mismatch")
        if actual["State"]["Running"]:
            write("POST", path + "/stop?t=20")
        if docker.inspect(container_id)["State"]["Status"] != "exited":
            raise RemoteError("emergency_execution_unresolved")
        write("DELETE", path)
        name = old.binding.namespace + "-" + role
        container_id = write("POST", "/containers/create?name=" + name, payload)["Id"]
        write("POST", "/containers/" + container_id + "/start")
    # 切回旧前端后，回环代理按实际来源的容器标签确认转发目标。
    probe = source if plan.action == "restore_compatible_artifact" and role == "frontend" else deployment
    backend._health(probe, None)
    after, running = _live(backend, deployment, role)
    if (after.services != expected or after.database_revision != before.database_revision
            or running["Id"] != container_id or running["State"]["StartedAt"] == actual["State"]["StartedAt"]):
        raise RemoteError("remote_actual_state_drift")
    return after
