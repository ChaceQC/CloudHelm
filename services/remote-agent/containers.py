"""只把已批准的运行规格转成 Docker Engine 请求。"""

import json
import time
from urllib.parse import quote

from psycopg import sql

from .ledger import RemoteError


def labels(deployment, revision):
    plan = deployment.plan
    return {"cloudhelm.namespace": plan.binding.namespace, "cloudhelm.installation": plan.binding.installation_id,
        "cloudhelm.operation": deployment.operation_id, "cloudhelm.plan": deployment.plan_digest,
        "cloudhelm.release": plan.release_id, "cloudhelm.configuration": plan.configuration.configuration.config_revision_id,
        "cloudhelm.environment_revision": str(revision)}


def port_bindings(spec):
    return {f"{item.target}/tcp": [{"HostIp": item.host_ip, "HostPort": str(item.published)}]
            for item in spec.ports}


def inventory(docker, deployment):
    filters = quote(json.dumps({"label": ["cloudhelm.namespace=" + deployment.plan.binding.namespace]}))
    return docker.api("GET", "/containers/json?all=1&filters=" + filters)


def database_service(plan):
    health = plan.step_inputs["health_verify"]
    return health.get("database_service", "postgres" if health.get("database_revision") is not None else None)


def prepare_storage(docker, deployment, revision, authorize_network):
    namespace = deployment.plan.binding.namespace
    known = labels(deployment, revision)
    networks = docker.api("GET", "/networks")
    network = next((item for item in networks if item["Name"] == namespace + "-application"), None)
    if network is None:
        network = docker.api("POST", "/networks/create", {"Name": namespace + "-application", "Driver": "bridge",
            "Internal": True, "Labels": known, "CheckDuplicate": True})
    elif network.get("Labels", {}).get("cloudhelm.installation") != known["cloudhelm.installation"] or not network["Internal"]:
        raise RemoteError("remote_network_ownership_conflict")
    authorize_network(network["Id"], namespace)
    if not deployment.plan.normalized_spec.volumes:
        return
    volumes = docker.api("GET", "/volumes").get("Volumes") or []
    for source in deployment.plan.normalized_spec.volumes:
        name = namespace + "-" + source
        volume = next((item for item in volumes if item["Name"] == name), None)
        if volume is None:
            docker.api("POST", "/volumes/create", {"Name": name, "Driver": "local", "Labels": known})
        else:
            _check_volume(volume, deployment.plan.binding)


def _check_volume(volume, binding):
    owner = volume.get("Labels") or {}
    if (owner.get("cloudhelm.installation") != binding.installation_id
            or owner.get("cloudhelm.namespace") != binding.namespace):
        raise RemoteError("remote_volume_ownership_conflict")


def check_database_mount(docker, plan, actual):
    mount, = plan.normalized_spec.services[database_service(plan)].volumes
    name = plan.binding.namespace + "-" + mount.source
    volume = docker.api("GET", "/volumes/" + name)
    _check_volume(volume, plan.binding)
    if volume["Name"] != name or not any(item.get("Name") == name and item.get("Source") == volume["Mountpoint"]
               and item.get("Destination") == mount.target and item.get("RW", True) == (not mount.read_only)
               for item in actual["Mounts"]):
        raise RemoteError("remote_volume_ownership_conflict")
    return name


def runtime_image(plan, role):
    update = plan.step_inputs["service_update"]
    approval = getattr(plan, "ghcr_approval", None)
    if (plan.step_inputs["health_verify"]["database_revision"] is None
            or getattr(plan, "recovery_of", None) or (approval and approval.image.role == role)):
        return update["expected_loaded_image_ids"][role]
    return update["local_tags"][role]


def verify_images(docker, update, roles):
    for role in roles:
        reference = quote(update["local_tags"][role], safe="")
        image = docker.api("GET", "/images/" + reference + "/json")
        if image["Id"] != update["expected_loaded_image_ids"][role]:
            raise RemoteError("remote_loaded_image_identity_mismatch")


def _nanoseconds(duration):
    unit = duration.lstrip("0123456789")
    factor = {"ns": 1, "us": 1000, "ms": 10**6, "s": 10**9, "m": 60 * 10**9, "h": 3600 * 10**9}
    return int(duration.removesuffix(unit)) * factor[unit]


def healthcheck(check):
    return {"Test": ["NONE"] if check.disable else list(check.test),
        "Interval": _nanoseconds(check.interval or "5s"), "Timeout": _nanoseconds(check.timeout or "3s"),
        "Retries": check.retries if check.retries is not None else 3, "StartPeriod": _nanoseconds(check.start_period or "5s")}


def service_payload(resources, deployment, role, environment, revision):
    plan, namespace = deployment.plan, deployment.plan.binding.namespace
    spec = plan.normalized_spec.services[role]
    ports = port_bindings(spec)
    aliases = [role]
    # 便签前端镜像仍用 backend 作为反向代理的上游地址。
    if role == plan.step_inputs["health_verify"].get("migration_service") and role != "backend":
        aliases.append("backend")
    payload = {"Image": runtime_image(plan, role),
        "Env": [key + "=" + value for key, value in environment.items()],
        "Labels": labels(deployment, revision), "ExposedPorts": {key: {} for key in ports},
        "HostConfig": {"NetworkMode": namespace + "-application", "CgroupParent": resources.parent,
            "RestartPolicy": {"Name": spec.restart}, "Memory": plan.configuration.resources.memory_mib * 1024**2,
            "NanoCpus": plan.configuration.resources.cpu_millicores * 1_000_000,
            "PidsLimit": plan.configuration.resources.pids, "PortBindings": ports,
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}},
            "Mounts": [{"Type": "volume", "Source": namespace + "-" + mount.source,
                "Target": mount.target, "ReadOnly": mount.read_only} for mount in spec.volumes]},
        "NetworkingConfig": {"EndpointsConfig": {namespace + "-application": {"Aliases": aliases}}}}
    if getattr(deployment.manifest.definition, "delivery", None):
        payload["Labels"]["cloudhelm.service"] = role
        if role == database_service(plan):
            payload["Labels"]["cloudhelm.database"] = role
    elif ports and database_service(plan) is None:
        payload["Labels"]["cloudhelm.site"] = role
    if spec.command is not None:
        payload["Cmd"] = list(spec.command)
    if check := spec.healthcheck:
        payload["Healthcheck"] = healthcheck(check)
    return payload


def create_service(docker, resources, deployment, role, environment, revision):
    payload = service_payload(resources, deployment, role, environment, revision)
    name = deployment.plan.binding.namespace + "-" + role
    container = docker.api("POST", "/containers/create?name=" + name, payload)["Id"]
    expected = deployment.plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
    if docker.inspect(container)["Image"] != expected:
        raise RemoteError("remote_loaded_image_identity_mismatch")
    docker.api("POST", "/containers/" + container + "/start")


def wait_ready(docker, name, *, condition, deadline, failure="remote_health_failed"):
    while time.monotonic() < deadline:
        actual = docker.inspect(name)
        state = actual["State"]
        if state["Running"] and (condition == "service_started" or state.get("Health", {}).get("Status") == "healthy"):
            return actual
        time.sleep(1)
    raise RemoteError(failure)


def database_revision(docker, name, *, installation_id=None):
    query = "SELECT version_num FROM public.alembic_version"
    if installation_id is not None:
        query += sql.SQL(" WHERE EXISTS (SELECT FROM cloudhelm_delivery.installation "
            "WHERE installation_id={} AND database_instance_id={} AND database_name=current_database())").format(
                sql.Literal(installation_id), sql.Literal(name)).as_string()
    try:
        return docker.command("exec", name, "psql", "-X", "-U", "reference_owner", "-d", "reference_notes",
            "-At", "-c", query).decode("utf-8").strip() or None
    except RemoteError:
        return None
