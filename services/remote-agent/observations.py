"""按容器所属操作核对每个服务，混合版本不归入某个完整 Release。"""

import re

from packages.contracts.p1.delivery_records import EnvironmentState, ObservedService
from packages.contracts.p1.remote_delivery import RemotePlan
from . import containers


def _origin(ledger, deployment, labels, role, database):
    operation = labels.get("cloudhelm.operation")
    step = "database_migrate" if database else "service_update"
    if ledger.step(operation, step) is None:
        return None
    origin = deployment
    if operation != deployment.operation_id:
        row = ledger.db.execute("SELECT digest,payload FROM operations WHERE id=?", (operation,)).fetchone()
        if row is None:
            return None
        origin = RemotePlan.model_validate_json(row["payload"])
        if (origin.operation_id != operation or origin.plan_digest != row["digest"]
                or origin.plan.binding != deployment.plan.binding):
            return None
    expected = containers.labels(origin, origin.plan.expected_state.environment_revision + 1)
    if role in origin.plan.normalized_spec.services and all(labels.get(key) == value for key, value in expected.items()):
        return origin
    return None


def _service(ledger, deployment, role, actual, environment, unknown, published_ports):
    plan = deployment.plan
    identity = dict(loaded_image_id=actual["Image"], docker_identity_kind=plan.docker_identity_kind,
        state="running" if actual["State"]["Running"] else "stopped")
    database = role == containers.database_service(plan)
    origin = _origin(ledger, deployment, actual["Config"].get("Labels") or {}, role, database)
    if origin is None:
        unknown.append("unregistered-" + role)
        return ObservedService(**identity, manifest_digest=None, config_digest=None), False

    artifact = next(value for value in origin.manifest.artifacts if value.role == role)
    expected_image = origin.plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
    if actual["Image"] != expected_image:
        unknown.append("drift-" + role)
        return ObservedService(**identity, manifest_digest=None, config_digest=None), False

    spec = origin.plan.normalized_spec.services[role]
    values = dict(value.split("=", 1) for value in actual["Config"].get("Env", ()) if "=" in value)
    config = origin.plan.configuration.configuration.config_revision_id
    ports = containers.port_bindings(spec)
    published = {key: value for key, value in (actual["NetworkSettings"].get("Ports") or {}).items() if value}
    health = actual["Config"].get("Healthcheck") or {}
    if ((actual["HostConfig"].get("PortBindings") or {}) != ports or (published and published != ports)
            or set(actual["NetworkSettings"]["Networks"]) != {plan.binding.namespace + "-application"}
            or actual["HostConfig"]["RestartPolicy"]["Name"] != spec.restart
            or (getattr(spec, "command", None) and actual["Config"].get("Cmd") != list(spec.command))
            or (getattr(spec, "healthcheck", None)
                and not containers.healthcheck(spec.healthcheck).items() <= health.items())
            or any(values.get(key) != value for key, value in environment(origin, role).items())):
        unknown.append("configuration-drift-" + role)
        config = None
    elif published and actual["State"]["Running"]:
        published_ports.update(port.published for port in spec.ports)
    service = ObservedService(**identity, operation_id=origin.operation_id, release_id=origin.plan.release_id,
        config_revision_id=config, manifest_digest=artifact.manifest_digest, config_digest=artifact.config_digest)

    update = plan.step_inputs["service_update"]
    # 保留服务沿用原操作，归属、镜像和运行规格均须与审批时一致。
    if role not in update["downtime_services"] and role in plan.expected_state.services:
        updated = (service == plan.expected_state.services[role] and spec == plan.normalized_spec.services[role])
        if not updated:
            unknown.append("retained-service-drift-" + role)
    else:
        updated = origin is deployment
    matches = (updated and actual["Image"] == update["expected_loaded_image_ids"][role]
        and all(values.get(key) == value for key, value in environment(deployment, role).items()))
    return service, matches


def observe(docker, ledger, deployment, environment, registered, published_ports):
    plan, services, unknown, matches = deployment.plan, {}, [], []
    baseline = plan.expected_state
    known = {plan.binding.namespace + "-" + role: role for role in plan.normalized_spec.services}
    for item in containers.inventory(docker, deployment):
        names = [name.removeprefix("/") for name in item["Names"]]
        if len(names) != 1 or names[0] not in known:
            unknown.append("unregistered-" + item["Id"][:32])
            continue
        role = known[names[0]]
        actual = docker.inspect(names[0])
        services[role], desired = _service(ledger, deployment, role, actual, environment, unknown, published_ports)
        if services[role].operation_id:
            registered[role] = actual["Id"]
        matches.append(desired)

    target = plan.step_inputs["health_verify"]["database_revision"]
    revision = None
    database = containers.database_service(plan)
    if database and database in services:
        revision = containers.database_revision(docker, plan.binding.namespace + "-" + database,
            installation_id=plan.binding.installation_id)
    if revision is not None and not re.fullmatch(r"[A-Za-z0-9_]{1,32}", revision):
        revision = None
        unknown.append("database-revision-invalid")
    elif revision is None and baseline.database_revision is not None:
        unknown.append("database-revision-unavailable")

    migrated = target is not None and revision == target and ledger.step(deployment.operation_id, "database_migrate") is not None
    updating = ledger.step(deployment.operation_id, "service_update") is not None
    changed = services != baseline.services or revision != baseline.database_revision
    complete = (updating and revision == target and set(services) == set(plan.normalized_spec.services)
        and not unknown and all(matches) and all(service.state == "running" for service in services.values()))
    release, config = baseline.release_id, baseline.config_revision_id
    if complete:
        release, config = plan.release_id, plan.configuration.configuration.config_revision_id
    elif changed or unknown:
        release, config = None, None
    return EnvironmentState(environment_revision=baseline.environment_revision + int(migrated or updating),
        release_id=release, config_revision_id=config, services=services, database_revision=revision,
        unregistered_resources=tuple(unknown))
