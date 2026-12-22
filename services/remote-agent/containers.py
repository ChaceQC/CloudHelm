"""只把已批准的运行规格转成 Docker Engine 请求。"""

import json
import time
from urllib.parse import quote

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
    volume = next((item for item in volumes if item["Name"] == namespace + "-database"), None)
    if volume is None:
        docker.api("POST", "/volumes/create", {"Name": namespace + "-database", "Driver": "local", "Labels": known})
    elif volume.get("Labels", {}).get("cloudhelm.installation") != known["cloudhelm.installation"]:
        raise RemoteError("remote_volume_ownership_conflict")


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


def service_payload(resources, deployment, role, environment, revision):
    plan, namespace = deployment.plan, deployment.plan.binding.namespace
    spec = plan.normalized_spec.services[role]
    ports = port_bindings(spec)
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
        "NetworkingConfig": {"EndpointsConfig": {namespace + "-application": {"Aliases": [role]}}}}
    if plan.step_inputs["health_verify"]["database_revision"] is None:
        payload["Labels"]["cloudhelm.site"] = role
    if spec.command is not None:
        payload["Cmd"] = list(spec.command)
    if spec.healthcheck is not None:
        payload["Healthcheck"] = {"Test": list(spec.healthcheck.test), "Interval": 5_000_000_000,
            "Timeout": 3_000_000_000, "Retries": 3, "StartPeriod": 5_000_000_000}
    return payload


def create_service(docker, resources, deployment, role, environment, revision):
    payload = service_payload(resources, deployment, role, environment, revision)
    name = deployment.plan.binding.namespace + "-" + role
    container = docker.api("POST", "/containers/create?name=" + name, payload)["Id"]
    expected = deployment.plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
    if docker.inspect(container)["Image"] != expected:
        raise RemoteError("remote_loaded_image_identity_mismatch")
    docker.api("POST", "/containers/" + container + "/start")


def wait_postgres(docker, name, *, deadline):
    while time.monotonic() < deadline:
        value = docker.inspect(name)
        if value["State"].get("Health", {}).get("Status") == "healthy":
            return
        time.sleep(1)
    raise RemoteError("remote_database_readiness_unresolved")


def database_revision(docker, name):
    sql = "SELECT version_num FROM public.alembic_version"
    try:
        return docker.command("exec", name, "psql", "-U", "reference_owner", "-d", "reference_notes",
            "-At", "-c", sql).decode("utf-8").strip()
    except RemoteError:
        return None
