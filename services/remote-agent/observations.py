"""按容器所属操作核对每个服务，与 containers.py 1:1 校验配置漂移与 Init 容器状态。"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from urllib.parse import quote

from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.nodes.remote_channel import RemotePlan, RemoteStepResult
from . import containers
from .ledger import RemoteError

DB_REVISION_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,128}$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def parse_version_output(raw: bytes | str) -> str | None:
    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else raw
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    candidate = lines[-1]
    if DB_REVISION_RE.fullmatch(candidate):
        return candidate
    first_token = candidate.split()[0]
    if DB_REVISION_RE.fullmatch(first_token):
        return first_token
    return candidate


def _origin(ledger, deployment, labels, role, database):
    operation = labels.get("cloudhelm.operation")
    if database:
        if (
            ledger.step(operation, "database_prepare") is None
            and ledger.step(operation, "database_migrate") is None
            and ledger.step(operation, "service_update") is None
        ):
            return None
    elif ledger.step(operation, "service_update") is None:
        return None
    origin = deployment
    if operation != deployment.operation_id:
        if not hasattr(ledger, "db"):
            return None
        row = ledger.db.execute("SELECT digest,payload FROM operations WHERE id=?", (operation,)).fetchone()
        if row is None:
            return None
        origin = RemotePlan.model_validate_json(row["payload"])
        if (
            origin.operation_id != operation
            or origin.plan_digest != row["digest"]
            or origin.plan.binding != deployment.plan.binding
        ):
            return None
    expected = containers.labels(origin, origin.plan.expected_state.environment_revision + 1)
    if role in origin.plan.normalized_spec.services and all(labels.get(key) == value for key, value in expected.items()):
        return origin
    return None


def _verify_readonly_file(
    source_path: str,
    spec: dict,
    *,
    expected_dir: Path | None,
    container_uid: int | None,
    container_gid: int | None,
) -> bool:
    if not source_path:
        return False
    path = Path(source_path)
    if path.name != spec["filename"]:
        return False
    if expected_dir is not None:
        try:
            expected_path = (expected_dir / spec["filename"]).resolve(strict=False)
            if path.resolve(strict=False) != expected_path:
                return False
        except OSError:
            return False

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return False
        actual_mode = stat.S_IMODE(info.st_mode)
        expected_mode = int(spec["mode"], 8)
        if spec["is_secret"]:
            if (info.st_mode & 0o007) != 0 or actual_mode != expected_mode:
                return False
            if container_uid is None:
                return False
            if container_uid != 0:
                owner_ok = info.st_uid == container_uid and bool(actual_mode & 0o400)
                group_ok = (
                    actual_mode == 0o440
                    and container_gid is not None
                    and info.st_gid == container_gid
                    and bool(actual_mode & 0o040)
                )
                if not (owner_ok or group_ok):
                    return False
        else:
            if actual_mode not in (expected_mode, 0o444):
                return False
        hasher = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while chunk := stream.read(65_536):
                hasher.update(chunk)
        return "sha256:" + hasher.hexdigest() == spec["sha256"]
    except OSError:
        return False
    finally:
        os.close(fd)


def _mounts_match(
    docker,
    origin,
    role,
    actual,
    *,
    mount_base_dir: Path | None = None,
    fallback_digests=None,
) -> bool:
    plan = origin.plan
    spec = plan.normalized_spec.services[role]
    namespace = plan.binding.namespace
    expected_specs, expected_digest = containers.expected_readonly_mount_specs(
        plan, role, fallback_digests=fallback_digests,
    )
    actual_labels = actual["Config"].get("Labels") or {}
    actual_digest = actual_labels.get("cloudhelm.mounted_config_digest")
    if expected_digest != actual_digest:
        return False
    expected_volumes = {
        (namespace + "-" + mount.source, mount.target, not mount.read_only)
        for mount in spec.volumes
    }
    expected_binds = {entry["target"]: entry for entry in expected_specs}
    actual_mounts = actual.get("Mounts") or ()
    if len(actual_mounts) != len(expected_volumes) + len(expected_binds):
        return False
    actual_volumes: set[tuple[str | None, str | None, bool]] = set()
    actual_binds: dict[str, str] = {}
    for item in actual_mounts:
        kind = item.get("Type")
        if kind == "volume":
            actual_volumes.add((item.get("Name"), item.get("Destination"), bool(item.get("RW", True))))
        elif kind == "bind" and item.get("RW") is False:
            dest = item.get("Destination")
            source = item.get("Source")
            if not isinstance(dest, str) or not isinstance(source, str) or dest in actual_binds:
                return False
            actual_binds[dest] = source
        else:
            return False
    if actual_volumes != expected_volumes or set(actual_binds) != set(expected_binds):
        return False
    if not expected_binds:
        return True

    expected_dir: Path | None = None
    if mount_base_dir is not None:
        env_rev = actual_labels.get("cloudhelm.environment_revision")
        if not env_rev or not env_rev.isdecimal():
            return False
        expected_dir = Path(mount_base_dir).resolve() / namespace / "mounted-configs" / env_rev / role

    uid, gid = containers.resolve_container_uid_gid(docker, plan, role)
    for target, mount_spec in expected_binds.items():
        if not _verify_readonly_file(
            actual_binds[target],
            mount_spec,
            expected_dir=expected_dir,
            container_uid=uid,
            container_gid=gid,
        ):
            return False
    return True


def _image_config(docker, image_id: str, cache: dict[str, dict]) -> dict:
    if image_id in cache:
        return cache[image_id]
    try:
        info = docker.api("GET", "/images/" + quote(image_id, safe="") + "/json")
        cfg = (info or {}).get("Config") or {}
    except RemoteError:
        cfg = {}
    cache[image_id] = cfg
    return cfg


def container_matches_spec(
    docker,
    origin,
    role: str,
    actual: dict,
    expected_env: dict[str, str],
    *,
    image_cache: dict[str, dict] | None = None,
    mount_base_dir: Path | None = None,
    fallback_digests: dict[str, str] | None = None,
) -> bool:
    """与 containers.service_payload 1:1 核对全部容器运行字段、网络集合和精确挂载集合。"""
    plan = origin.plan
    spec = plan.normalized_spec.services[role]
    cfg = actual.get("Config") or {}
    host = actual.get("HostConfig") or {}
    limits = plan.configuration.resources
    image_cfg = _image_config(docker, actual["Image"], image_cache if image_cache is not None else {})

    values = dict(value.split("=", 1) for value in (cfg.get("Env") or ()) if "=" in value)
    if any(values.get(key) != value for key, value in expected_env.items()):
        return False

    if not _mounts_match(
        docker, origin, role, actual, mount_base_dir=mount_base_dir, fallback_digests=fallback_digests,
    ):
        return False

    ports = containers.port_bindings(spec)
    published = {key: value for key, value in ((actual.get("NetworkSettings") or {}).get("Ports") or {}).items() if value}
    if (host.get("PortBindings") or {}) != ports or (published and published != ports):
        return False

    expected_nets = {plan.binding.namespace + "-" + name for name in containers.service_networks(plan, role)}
    actual_nets = set(((actual.get("NetworkSettings") or {}).get("Networks") or {}))
    if expected_nets:
        if actual_nets != expected_nets:
            return False
    elif actual_nets not in (set(), {"none"}):
        return False

    if (host.get("RestartPolicy") or {}).get("Name") != spec.restart:
        return False
    if host.get("Privileged"):
        return False

    expected_entrypoint = list(spec.entrypoint) if spec.entrypoint is not None else (image_cfg.get("Entrypoint") or None)
    if (cfg.get("Entrypoint") or None) != expected_entrypoint:
        return False
    expected_cmd = (
        list(spec.command)
        if spec.command is not None
        else (None if spec.entrypoint is not None else (image_cfg.get("Cmd") or None))
    )
    if (cfg.get("Cmd") or None) != expected_cmd:
        return False

    expected_user = spec.user if spec.user is not None else (image_cfg.get("User") or "")
    if (cfg.get("User") or "") != expected_user:
        return False
    expected_wd = spec.working_dir if spec.working_dir is not None else (image_cfg.get("WorkingDir") or "")
    if (cfg.get("WorkingDir") or "") != expected_wd:
        return False

    if bool(host.get("ReadonlyRootfs", False)) != bool(spec.read_only):
        return False
    expected_tmpfs = {item.target: containers.tmpfs_options(item) for item in spec.tmpfs} if spec.tmpfs else {}
    if (host.get("Tmpfs") or {}) != expected_tmpfs:
        return False

    expected_memory = (
        min(spec.mem_limit_bytes, limits.memory_mib * 1024**2)
        if spec.mem_limit_bytes else limits.memory_mib * 1024**2
    )
    expected_nano_cpus = (
        min(spec.cpus_millicores, limits.cpu_millicores) * 1_000_000
        if spec.cpus_millicores else limits.cpu_millicores * 1_000_000
    )
    expected_pids = min(spec.pids_limit, limits.pids) if spec.pids_limit else limits.pids
    if (
        host.get("Memory") != expected_memory
        or host.get("NanoCpus") != expected_nano_cpus
        or host.get("PidsLimit") != expected_pids
    ):
        return False
    if spec.shm_size_bytes is not None and host.get("ShmSize") != spec.shm_size_bytes:
        return False

    expected_stop_signal = spec.stop_signal if spec.stop_signal is not None else (image_cfg.get("StopSignal") or "")
    if (cfg.get("StopSignal") or "") != expected_stop_signal:
        return False
    if spec.stop_grace_period is not None:
        if cfg.get("StopTimeout") != containers.parse_duration_seconds(spec.stop_grace_period):
            return False
    elif cfg.get("StopTimeout") != image_cfg.get("StopTimeout"):
        return False

    expected_dns_opt = list(spec.dns_opt) if spec.dns_opt else []
    if (host.get("DnsOptions") or []) != expected_dns_opt:
        return False
    expected_extra_hosts = list(spec.extra_hosts) if spec.extra_hosts else []
    if (host.get("ExtraHosts") or []) != expected_extra_hosts:
        return False
    if bool(host.get("Init")) != bool(spec.init):
        return False

    expected_ulimits = (
        [{"Name": name, "Soft": limit.soft, "Hard": limit.hard} for name, limit in sorted(spec.ulimits.items())]
        if spec.ulimits else []
    )
    actual_ulimits = [
        {"Name": item.get("Name"), "Soft": item.get("Soft"), "Hard": item.get("Hard")}
        for item in sorted(host.get("Ulimits") or (), key=lambda item: item.get("Name") or "")
    ]
    if actual_ulimits != expected_ulimits:
        return False

    expected_log = (
        {"Type": spec.logging.driver, "Config": {"max-size": spec.logging.max_size, "max-file": str(spec.logging.max_file)}}
        if spec.logging is not None
        else {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}}
    )
    actual_log = host.get("LogConfig") or {}
    if actual_log.get("Type") != expected_log["Type"] or (actual_log.get("Config") or {}) != expected_log["Config"]:
        return False

    if spec.healthcheck is not None:
        health = cfg.get("Healthcheck") or {}
        if not containers.healthcheck(spec.healthcheck).items() <= health.items():
            return False

    if spec.labels:
        actual_labels = cfg.get("Labels") or {}
        if any(actual_labels.get(k) != v for k, v in spec.labels.items()):
            return False

    return True


def _service_state(role: str, actual: dict, init_roles: set[str]) -> str:
    state = actual.get("State") or {}
    if role in init_roles and state.get("Status") == "exited" and state.get("ExitCode") == 0:
        return "completed"
    if state.get("Running"):
        return "running"
    return "stopped"


def _service(
    docker,
    ledger,
    deployment,
    role,
    actual,
    environment,
    unknown,
    published_ports,
    *,
    init_roles,
    image_cache,
    mount_base_dir: Path | None = None,
    fallback_digests=None,
):
    plan = deployment.plan
    svc_state = _service_state(role, actual, init_roles)
    actual_labels = actual["Config"].get("Labels") or {}
    raw_svc_cfg_digest = actual_labels.get("cloudhelm.service_config_digest")
    observed_svc_cfg_digest = (
        raw_svc_cfg_digest
        if isinstance(raw_svc_cfg_digest, str) and _SHA256_RE.fullmatch(raw_svc_cfg_digest)
        else None
    )
    identity = dict(
        loaded_image_id=actual["Image"],
        docker_identity_kind=plan.docker_identity_kind,
        state=svc_state,
    )
    database = role == containers.database_service(plan)
    origin = _origin(ledger, deployment, actual_labels, role, database)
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
    published = {key: value for key, value in (actual["NetworkSettings"].get("Ports") or {}).items() if value}
    expected_origin_svc_digest = (
        (origin.plan.step_inputs.get("service_update") or {}).get("service_config_digests") or {}
    ).get(role)
    try:
        origin_env = environment(origin, role)
        spec_ok = container_matches_spec(
            docker, origin, role, actual, origin_env,
            image_cache=image_cache,
            mount_base_dir=mount_base_dir,
            fallback_digests=fallback_digests if origin is deployment else None,
        )
    except RemoteError:
        spec_ok = False
    if expected_origin_svc_digest is not None and observed_svc_cfg_digest != expected_origin_svc_digest:
        spec_ok = False
    if not spec_ok:
        unknown.append("configuration-drift-" + role)
        config = None
    elif published and svc_state == "running":
        published_ports.update(port.published for port in spec.ports)

    service = ObservedService(
        **identity,
        operation_id=origin.operation_id,
        release_id=origin.plan.release_id,
        config_revision_id=config,
        manifest_digest=artifact.manifest_digest,
        config_digest=artifact.config_digest,
        service_config_digest=observed_svc_cfg_digest,
    )

    update = plan.step_inputs["service_update"]
    downtime = set(update.get("downtime_services") or ())
    if role not in downtime and role in plan.expected_state.services:
        expected_service = plan.expected_state.services[role]
        # 保留服务仅检查镜像、配置、来源与规格是否漂移；容器意外停止交由运行态与探针故障流程处理。
        updated = (
            service.model_copy(update={"state": expected_service.state}) == expected_service
            and spec == plan.normalized_spec.services[role]
        )
        if not updated:
            unknown.append("retained-service-drift-" + role)
    else:
        updated = origin is deployment

    desired_svc_cfg_digest = (update.get("service_config_digests") or {}).get(role)
    svc_cfg_digest_ok = desired_svc_cfg_digest is None or observed_svc_cfg_digest == desired_svc_cfg_digest
    try:
        desired_env = environment(deployment, role)
        _, desired_mount_digest = containers.expected_readonly_mounts(
            plan, role, fallback_digests=fallback_digests,
        )
        desired_mounts_ok = actual_labels.get("cloudhelm.mounted_config_digest") == desired_mount_digest
    except RemoteError:
        desired_env = None
        desired_mounts_ok = False

    matches = (
        updated
        and svc_cfg_digest_ok
        and desired_env is not None
        and desired_mounts_ok
        and actual["Image"] == update["expected_loaded_image_ids"][role]
        and all(values.get(key) == value for key, value in desired_env.items())
    )
    return service, matches


def _recorded_database_revision(ledger, deployment) -> str | None:
    if not hasattr(ledger, "db"):
        return None
    binding_id = deployment.plan.binding.binding_id
    row = ledger.db.execute(
        "SELECT steps.result FROM steps JOIN operations ON operations.id=steps.operation "
        "WHERE operations.binding=? AND steps.step='database_migrate' AND steps.status='succeeded' "
        "AND steps.result IS NOT NULL ORDER BY steps.rowid DESC LIMIT 1",
        (binding_id,),
    ).fetchone()
    if row is not None:
        try:
            saved = RemoteStepResult.model_validate_json(row["result"])
            if saved.state.database_revision is not None:
                return saved.state.database_revision
        except ValueError:
            pass
    env_row = ledger.db.execute("SELECT value FROM environments WHERE binding=?", (binding_id,)).fetchone()
    if env_row is not None:
        try:
            saved_state = EnvironmentState.model_validate_json(env_row["value"])
            return saved_state.database_revision
        except ValueError:
            pass
    return None


def _observe_database_revision(docker, ledger, deployment, services, *, database_revision_resolver=None):
    """实时查数据库优先，只有在无法实时查询时才回退本地回执与账本记录。"""
    plan = deployment.plan
    baseline = plan.expected_state
    health = plan.step_inputs.get("health_verify") or {}
    migrate = plan.step_inputs.get("database_migrate") or {}
    target = health.get("database_revision")

    if target is None and baseline.database_revision is None and not migrate:
        return None

    database = containers.database_service(plan)
    if database is not None:
        if database not in services or services[database].state != "running":
            return None

    version_command = migrate.get("version_command")
    migration_service = migrate.get("service") or migrate.get("migration_service") or health.get("migration_service")

    # 1. 实时查询优先：有 version_command 先在运行中容器内执行，否则尝试数据库或运行中迁移容器实测。
    if version_command:
        if migration_service and migration_service in services and services[migration_service].state == "running":
            try:
                raw = docker.command(
                    "exec", plan.binding.namespace + "-" + migration_service, *version_command, timeout=30,
                )
                parsed = parse_version_output(raw)
                if parsed is not None:
                    return parsed
            except RemoteError:
                pass
        if database_revision_resolver is not None:
            resolved = database_revision_resolver(deployment, live_only=True)
            if resolved is not None:
                return resolved
    else:
        if database is not None and database in services:
            db_user, db_name = containers.database_credentials(plan)
            if db_user and db_name and "POSTGRES_USER" in plan.normalized_spec.services[database].environment:
                pg_rev = containers.database_revision(
                    docker, plan.binding.namespace + "-" + database, user=db_user, database=db_name,
                )
                if pg_rev is not None:
                    return pg_rev
        if migration_service and migration_service in services and services[migration_service].state == "running":
            try:
                raw = docker.command(
                    "exec", plan.binding.namespace + "-" + migration_service, "alembic", "current", timeout=30,
                )
                parsed = parse_version_output(raw)
                if parsed is not None:
                    return parsed
            except RemoteError:
                pass
        if database_revision_resolver is not None:
            resolved = database_revision_resolver(deployment, live_only=True)
            if resolved is not None:
                return resolved

    # 2. 实时查询均无法获取时，再回退到本地回执与账本记录。
    if database_revision_resolver is not None:
        resolved = database_revision_resolver(deployment, live_only=False)
        if resolved is not None:
            return resolved

    recorded = _recorded_database_revision(ledger, deployment)
    if recorded is not None:
        return recorded

    return None


def observe(
    docker,
    ledger,
    deployment,
    environment,
    registered,
    published_ports,
    *,
    database_revision_resolver=None,
    mount_base_dir: Path | None = None,
    fallback_digests=None,
):
    plan, services, unknown, matches = deployment.plan, {}, [], []
    baseline = plan.expected_state
    init_roles = containers.init_services(plan)
    image_cache: dict[str, dict] = {}
    known = {plan.binding.namespace + "-" + role: role for role in plan.normalized_spec.services}
    for item in containers.inventory(docker, deployment):
        names = [name.removeprefix("/") for name in item["Names"]]
        if len(names) != 1 or names[0] not in known:
            unknown.append("unregistered-" + item["Id"][:32])
            continue
        role = known[names[0]]
        actual = docker.inspect(names[0])
        services[role], desired = _service(
            docker, ledger, deployment, role, actual, environment, unknown, published_ports,
            init_roles=init_roles, image_cache=image_cache,
            mount_base_dir=mount_base_dir, fallback_digests=fallback_digests,
        )
        if services[role].operation_id:
            registered[role] = actual["Id"]
        matches.append(desired)

    target = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
    revision = _observe_database_revision(
        docker, ledger, deployment, services, database_revision_resolver=database_revision_resolver,
    )
    if revision is not None and not DB_REVISION_RE.fullmatch(revision):
        revision = None
        unknown.append("database-revision-invalid")
    elif revision is None and baseline.database_revision is not None:
        unknown.append("database-revision-unavailable")

    prep_input = plan.step_inputs.get("database_prepare") or {}
    db_role = containers.database_service(plan)
    prepared_init = (
        prep_input.get("mode") == "init"
        and db_role is not None
        and db_role in services
        and db_role not in baseline.services
        and ledger.step(deployment.operation_id, "database_prepare") is not None
    )
    migrated = (
        target is not None
        and revision == target
        and ledger.step(deployment.operation_id, "database_migrate") is not None
    )
    updating = ledger.step(deployment.operation_id, "service_update") is not None
    changed = services != baseline.services or revision != baseline.database_revision
    expected_states_ok = all(
        service.state == ("completed" if role in init_roles else "running")
        for role, service in services.items()
    )
    complete = (
        updating
        and revision == target
        and set(services) == set(plan.normalized_spec.services)
        and not unknown
        and all(matches)
        and expected_states_ok
    )
    release, config = baseline.release_id, baseline.config_revision_id
    if complete:
        release, config = plan.release_id, plan.configuration.configuration.config_revision_id
    elif changed or unknown:
        release, config = None, None
    return EnvironmentState(
        environment_revision=baseline.environment_revision + int(prepared_init or migrated or updating),
        release_id=release,
        config_revision_id=config,
        services=services,
        database_revision=revision,
        unregistered_resources=tuple(unknown),
    )
