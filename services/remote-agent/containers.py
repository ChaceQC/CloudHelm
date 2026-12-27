"""只把已批准的运行规格转成 Docker Engine 请求。"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import secrets
import stat
import tarfile
import time
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from packages.contracts.common.primitives import delivery_digest
from .docker_io import _Connection
from .ledger import RemoteError

_LOGGER = logging.getLogger(__name__)
_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|s|m|h)")
_DURATION_FACTORS_NS = {
    "ns": 1,
    "us": 1_000,
    "µs": 1_000,
    "μs": 1_000,
    "ms": 1_000_000,
    "s": 1_000_000_000,
    "m": 60 * 1_000_000_000,
    "h": 3600 * 1_000_000_000,
}
_KNOWN_USERS: dict[str, tuple[int, int]] = {
    "root": (0, 0),
    "www-data": (33, 33),
    "postgres": (999, 999),
    "nginx": (101, 101),
    "redis": (999, 999),
    "mysql": (999, 999),
    "mongodb": (999, 999),
    "node": (1000, 1000),
    "app": (1000, 1000),
    "nonroot": (65532, 65532),
    "nobody": (65534, 65534),
    "nogroup": (65534, 65534),
}


def _parse_duration_ns(duration: str) -> int:
    text = duration.strip()
    if not text:
        raise RemoteError("remote_recipe_unsupported")
    if text.isdecimal():
        return int(text) * _DURATION_FACTORS_NS["s"]
    pos, total_ns = 0, 0
    for match in _DURATION_TOKEN_RE.finditer(text):
        if match.start() != pos:
            raise RemoteError("remote_recipe_unsupported")
        amount = float(match.group(1))
        total_ns += int(round(amount * _DURATION_FACTORS_NS[match.group(2)]))
        pos = match.end()
    if pos != len(text):
        raise RemoteError("remote_recipe_unsupported")
    return total_ns


def parse_duration_seconds(duration: str | None, default: int = 20) -> int:
    """将 Compose 时长字符串（如 10s、1m30s、500ms）转换为 Docker 整数秒。"""
    if duration is None:
        return default
    ns = _parse_duration_ns(duration)
    if ns <= 0:
        return 0
    return (ns + 1_000_000_000 - 1) // 1_000_000_000


def labels(deployment, revision, *, mounted_config_digest=None, service_config_digest=None):
    plan = deployment.plan
    result = {
        "cloudhelm.namespace": plan.binding.namespace,
        "cloudhelm.installation": plan.binding.installation_id,
        "cloudhelm.operation": deployment.operation_id,
        "cloudhelm.plan": deployment.plan_digest,
        "cloudhelm.release": plan.release_id,
        "cloudhelm.configuration": plan.configuration.configuration.config_revision_id,
        "cloudhelm.environment_revision": str(revision),
    }
    if mounted_config_digest is not None:
        result["cloudhelm.mounted_config_digest"] = mounted_config_digest
    if service_config_digest is not None:
        result["cloudhelm.service_config_digest"] = service_config_digest
    return result


def port_bindings(spec):
    return {
        f"{item.target}/tcp": [{"HostIp": item.host_ip, "HostPort": str(item.published)}]
        for item in spec.ports
    }


def tmpfs_options(mount) -> str:
    opts = f"rw,nosuid,nodev,noexec,size={mount.size_bytes}"
    if mount.mode:
        opts += f",mode={mount.mode}"
    return opts


def inventory(docker, deployment):
    filters = quote(json.dumps({"label": ["cloudhelm.namespace=" + deployment.plan.binding.namespace]}))
    return docker.api("GET", "/containers/json?all=1&filters=" + filters)


def database_service(plan) -> str | None:
    health = plan.step_inputs.get("health_verify") or {}
    migrate = plan.step_inputs.get("database_migrate") or {}
    return health.get("database_service") or migrate.get("database_service")


def init_services(plan) -> set[str]:
    result = set((plan.step_inputs.get("service_update") or {}).get("init_services") or ())
    result.update((plan.step_inputs.get("health_verify") or {}).get("init_services") or ())
    for spec in plan.normalized_spec.services.values():
        for dep_name, dep in (spec.depends_on or {}).items():
            if dep.condition == "service_completed_successfully":
                result.add(dep_name)
    for role, workload in (getattr(plan.normalized_spec, "workloads", None) or {}).items():
        if workload.kind == "init":
            result.add(role)
    return result


def queue_services(plan) -> set[str]:
    update = plan.step_inputs.get("service_update") or {}
    result = set(update.get("queue_services") or ())
    for role, workload in (getattr(plan.normalized_spec, "workloads", None) or {}).items():
        if workload.kind == "queue":
            result.add(role)
    return result


def worker_services(plan) -> set[str]:
    update = plan.step_inputs.get("service_update") or {}
    result = set(update.get("worker_services") or ())
    for role, workload in (getattr(plan.normalized_spec, "workloads", None) or {}).items():
        if workload.kind == "worker":
            result.add(role)
    return result


def service_networks(plan, role: str) -> list[str]:
    """返回服务声明挂载的逻辑网络名列表（保持顺序并去重）。"""
    spec = plan.normalized_spec.services[role]
    declared = plan.normalized_spec.networks
    raw = list(spec.networks) if spec.networks else list(declared)
    seen: list[str] = []
    for name in raw:
        if name not in declared:
            raise RemoteError("remote_network_ownership_conflict")
        if name not in seen:
            seen.append(name)
    return seen


def database_credentials(plan) -> tuple[str | None, str | None]:
    database = database_service(plan)
    if database is None or database not in plan.normalized_spec.services:
        return None, None
    migrate = plan.step_inputs.get("database_migrate") or {}
    env = plan.normalized_spec.services[database].environment
    user = migrate.get("database_identity") or env.get("POSTGRES_USER") or env.get("MYSQL_USER")
    db_name = migrate.get("database_name") or env.get("POSTGRES_DB") or env.get("MYSQL_DATABASE")
    return user, db_name


def _read_image_file(docker, image_ref: str, container_path: str, limit: int = 262_144) -> bytes | None:
    """只读提取镜像内单个文件（如 /etc/passwd），不启动进程。"""
    if docker is None or not hasattr(docker, "endpoint"):
        return None
    cid = None
    try:
        created = docker.api("POST", "/containers/create", {"Image": image_ref, "Entrypoint": [""], "Cmd": [""]})
        cid = created["Id"]
        with closing(_Connection(docker.endpoint)) as conn:
            conn.timeout = 5
            conn.request("GET", f"/containers/{cid}/archive?path={quote(container_path, safe='/')}")
            resp = conn.getresponse()
            if resp.status != 200:
                return None
            raw_tar = resp.read(limit + 1)
            if len(raw_tar) > limit:
                return None
        with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as archive:
            for member in archive:
                if member.isfile():
                    extracted = archive.extractfile(member)
                    return extracted.read(limit) if extracted is not None else None
        return None
    except Exception:
        return None
    finally:
        if cid is not None:
            try:
                docker.api("DELETE", f"/containers/{cid}?force=1", expected=(200, 204, 404))
            except Exception:
                pass


def _lookup_passwd_group(docker, image_ref: str, user_part: str, group_part: str) -> tuple[int | None, int | None]:
    uid = int(user_part) if user_part.isdecimal() else None
    gid = int(group_part) if group_part.isdecimal() else None

    if uid is None or (not group_part and gid is None):
        passwd_raw = _read_image_file(docker, image_ref, "/etc/passwd")
        if passwd_raw:
            for line in passwd_raw.decode("utf-8", errors="ignore").splitlines():
                cols = line.split(":")
                if len(cols) < 4 or not cols[2].isdecimal() or not cols[3].isdecimal():
                    continue
                if uid is None and cols[0] == user_part:
                    uid = int(cols[2])
                    if not group_part:
                        gid = int(cols[3])
                    break
                if uid is not None and int(cols[2]) == uid and not group_part:
                    gid = int(cols[3])
                    break

    if group_part and gid is None:
        group_raw = _read_image_file(docker, image_ref, "/etc/group")
        if group_raw:
            for line in group_raw.decode("utf-8", errors="ignore").splitlines():
                cols = line.split(":")
                if len(cols) >= 3 and cols[0] == group_part and cols[2].isdecimal():
                    gid = int(cols[2])
                    break

    if uid is None and user_part in _KNOWN_USERS:
        known_uid, known_gid = _KNOWN_USERS[user_part]
        uid = known_uid
        if not group_part and gid is None:
            gid = known_gid
    if group_part and gid is None and group_part in _KNOWN_USERS:
        gid = _KNOWN_USERS[group_part][1]
    if uid is not None and gid is None:
        gid = uid
    return uid, gid


def resolve_container_uid_gid(docker, plan, role: str) -> tuple[int | None, int | None]:
    """解析容器运行时的数字 (uid, gid)；默认 root 时返回 (0, 0)。"""
    spec = plan.normalized_spec.services[role]
    user_spec = (spec.user or "").strip()
    image_ref = runtime_image(plan, role)
    if not user_spec and docker is not None:
        try:
            image_info = docker.api("GET", "/images/" + quote(image_ref, safe="") + "/json")
            user_spec = ((image_info or {}).get("Config") or {}).get("User") or ""
            user_spec = user_spec.strip()
        except Exception:
            user_spec = ""
    if not user_spec:
        return 0, 0
    user_part, _, group_part = user_spec.partition(":")
    user_part, group_part = user_part.strip(), group_part.strip()
    if user_part.isdecimal() and (not group_part or group_part.isdecimal()):
        uid = int(user_part)
        gid = int(group_part) if group_part else uid
        return uid, gid
    return _lookup_passwd_group(docker, image_ref, user_part, group_part)


def _ensure_safe_dir(root: Path, *parts: str, leaf_uid: int | None = None, leaf_gid: int | None = None) -> Path:
    current = root.resolve()
    if current.is_symlink() or not current.is_dir():
        raise RemoteError("remote_mount_path_invalid")
    my_uid = os.getuid() if hasattr(os, "getuid") else None
    last_index = len(parts) - 1
    for idx, part in enumerate(parts):
        if not part or "/" in part or "\\" in part or part in {".", ".."}:
            raise RemoteError("remote_mount_path_invalid")
        current = current / part
        if current.is_symlink():
            raise RemoteError("remote_mount_path_invalid")
        is_leaf = idx == last_index
        current.mkdir(mode=0o711, exist_ok=True)
        info = current.lstat()
        allowed_uids = {my_uid}
        if is_leaf and leaf_uid is not None:
            allowed_uids.add(leaf_uid)
        if not stat.S_ISDIR(info.st_mode) or (my_uid is not None and info.st_uid not in allowed_uids):
            raise RemoteError("remote_mount_path_invalid")
        if is_leaf and leaf_uid is not None and leaf_uid != 0 and hasattr(os, "chown"):
            try:
                os.chown(current, leaf_uid, leaf_gid if leaf_gid is not None else -1)
                os.chmod(current, 0o750)
            except PermissionError:
                os.chmod(current, 0o711)
        elif is_leaf:
            os.chmod(current, 0o750 if leaf_uid == 0 else 0o711)
        else:
            # 父级遍历目录使用 0o711：允许非 root 容器进程穿透，但不可列出目录项。
            os.chmod(current, 0o711)
    return current


def _atomic_write_readonly(
    path: Path,
    data: bytes,
    mode: int,
    *,
    uid: int | None = None,
    gid: int | None = None,
    is_secret: bool = False,
    role: str = "",
    target: str = "",
) -> None:
    if path.is_symlink():
        raise RemoteError("remote_mount_path_invalid")
    if is_secret:
        if mode not in (0o400, 0o440):
            raise RemoteError("remote_secret_file_permissions_invalid")
        if uid is None:
            raise RemoteError("remote_secret_mount_ownership_unverified")
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            final_mode = mode
            my_uid = os.getuid() if hasattr(os, "getuid") else None
            if uid is not None and uid != 0 and uid != my_uid:
                if not hasattr(os, "fchown"):
                    if is_secret:
                        raise RemoteError("remote_secret_file_permissions_invalid")
                    final_mode = 0o444
                else:
                    try:
                        os.fchown(handle.fileno(), uid, gid if gid is not None else -1)
                    except PermissionError:
                        if not is_secret:
                            final_mode = 0o444
                        else:
                            groups = set(os.getgroups()) if hasattr(os, "getgroups") else set()
                            if hasattr(os, "getgid"):
                                groups.add(os.getgid())
                            if mode == 0o440 and gid is not None and gid in groups:
                                try:
                                    os.fchown(handle.fileno(), -1, gid)
                                    final_mode = 0o440
                                except PermissionError:
                                    _LOGGER.error(
                                        "机密文件无法设置目标属组，拒绝放宽权限: service=%s target=%s",
                                        role,
                                        target,
                                    )
                                    raise RemoteError("remote_secret_file_permissions_invalid") from None
                            else:
                                _LOGGER.error(
                                    "机密文件无法设置为目标运行账号可读且不允许放宽其他用户权限: service=%s target=%s",
                                    role,
                                    target,
                                )
                                raise RemoteError("remote_secret_file_permissions_invalid") from None
            elif uid is None and not is_secret:
                final_mode = 0o444
            os.fchmod(handle.fileno(), final_mode)
            if is_secret:
                info = os.fstat(handle.fileno())
                actual_mode = stat.S_IMODE(info.st_mode)
                if (info.st_mode & 0o007) != 0 or actual_mode != final_mode:
                    raise RemoteError("remote_secret_file_permissions_invalid")
                if uid != 0:
                    owner_ok = info.st_uid == uid and bool(actual_mode & 0o400)
                    group_ok = final_mode == 0o440 and gid is not None and info.st_gid == gid and bool(actual_mode & 0o040)
                    if not (owner_ok or group_ok):
                        raise RemoteError("remote_secret_file_permissions_invalid")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _check_mount_target(target: str) -> None:
    parsed = PurePosixPath(target)
    if not target.startswith("/") or target == "/" or ".." in parsed.parts:
        raise RemoteError("remote_mount_path_invalid")


def expected_readonly_mount_specs(
    plan,
    role: str,
    *,
    fallback_digests: dict[str, str] | None = None,
) -> tuple[list[dict], str | None]:
    """返回指定服务全部只读挂载文件明细（含文件名、目标路径、权限模式、SHA-256 与是否机密）及其摘要。"""
    spec = plan.normalized_spec.services[role]
    specs: list[dict] = []
    inline_configs = plan.normalized_spec.configs or {}
    for idx, mount in enumerate(spec.configs or ()):
        obj = inline_configs.get(mount.source)
        if obj is None:
            raise RemoteError("remote_mount_source_missing")
        specs.append({
            "filename": f"inline-{idx}.cfg",
            "target": mount.target,
            "mode": mount.mode,
            "sha256": obj.content_digest,
            "is_secret": False,
        })
    for idx, mount in enumerate(plan.normalized_spec.config_file_mounts.get(role, ())):
        sha = (fallback_digests or {}).get(f"config:{mount.slot}") or mount.content_sha256
        specs.append({
            "filename": f"envcfg-{idx}.cfg",
            "target": mount.target,
            "mode": mount.mode,
            "sha256": sha,
            "is_secret": False,
        })
    for idx, mount in enumerate(plan.normalized_spec.secret_file_mounts.get(role, ())):
        digest = (fallback_digests or {}).get(f"secret:{mount.slot}") or plan.configuration.secret_digests.get(mount.slot)
        if not digest:
            raise RemoteError("remote_secret_reference_unavailable")
        specs.append({
            "filename": f"secret-{idx}.sec",
            "target": mount.target,
            "mode": mount.mode,
            "sha256": digest,
            "is_secret": True,
        })
    if not specs:
        return [], None
    specs.sort(key=lambda item: item["target"])
    summary = [{"target": item["target"], "mode": item["mode"], "sha256": item["sha256"]} for item in specs]
    return specs, delivery_digest(summary)


def expected_readonly_mounts(
    plan,
    role: str,
    *,
    fallback_digests: dict[str, str] | None = None,
) -> tuple[list[dict], str | None]:
    """根据已批准的部署计划计算指定服务应挂载的所有只读文件摘要。"""
    specs, digest = expected_readonly_mount_specs(plan, role, fallback_digests=fallback_digests)
    if not specs:
        return [], None
    entries = [{"target": item["target"], "mode": item["mode"], "sha256": item["sha256"]} for item in specs]
    return entries, digest


def _materialize_readonly_files(
    base_dir: Path,
    deployment,
    role: str,
    config_files: dict[str, bytes],
    secret_files: dict[str, bytes],
    revision: int,
    *,
    docker=None,
    fallback_digests: dict[str, str] | None = None,
) -> tuple[list[dict], str | None]:
    """将内联配置、环境配置文件和机密文件原子落盘，并返回 Docker 只读 bind 挂载项与配置摘要。"""
    plan = deployment.plan
    spec = plan.normalized_spec.services[role]
    inline_mounts = list(spec.configs or ())
    env_cfg_mounts = list(plan.normalized_spec.config_file_mounts.get(role, ()))
    secret_mounts = list(plan.normalized_spec.secret_file_mounts.get(role, ()))
    if not inline_mounts and not env_cfg_mounts and not secret_mounts:
        return [], None

    uid, gid = resolve_container_uid_gid(docker, plan, role)
    mount_dir = _ensure_safe_dir(
        base_dir, plan.binding.namespace, "mounted-configs", str(revision), role,
        leaf_uid=uid, leaf_gid=gid,
    )
    inline_configs = plan.normalized_spec.configs or {}
    docker_mounts: list[dict] = []
    seen_targets: set[str] = set()
    summary: list[dict] = []

    def _add(
        filename: str,
        target: str,
        mode_str: str,
        data: bytes,
        expected_sha: str,
        allowed_modes: set[str],
        *,
        is_secret: bool,
    ):
        _check_mount_target(target)
        if target in seen_targets:
            raise RemoteError("remote_mount_target_conflict")
        if mode_str not in allowed_modes:
            raise RemoteError("remote_mount_mode_invalid")
        actual_sha = "sha256:" + hashlib.sha256(data).hexdigest()
        if actual_sha != expected_sha:
            raise RemoteError("remote_mount_digest_mismatch")
        host_path = mount_dir / filename
        _atomic_write_readonly(
            host_path, data, int(mode_str, 8),
            uid=uid, gid=gid, is_secret=is_secret, role=role, target=target,
        )
        seen_targets.add(target)
        docker_mounts.append({
            "Type": "bind",
            "Source": str(host_path),
            "Target": target,
            "ReadOnly": True,
        })
        summary.append({"target": target, "mode": mode_str, "sha256": expected_sha})

    for idx, mount in enumerate(inline_mounts):
        obj = inline_configs.get(mount.source)
        if obj is None:
            raise RemoteError("remote_mount_source_missing")
        _add(
            f"inline-{idx}.cfg", mount.target, mount.mode, obj.content_utf8.encode("utf-8"),
            obj.content_digest, {"0400", "0440", "0444"}, is_secret=False,
        )

    for idx, mount in enumerate(env_cfg_mounts):
        data = config_files.get(mount.slot)
        if data is None:
            raise RemoteError("remote_config_file_unavailable")
        expected_sha = (fallback_digests or {}).get(f"config:{mount.slot}") or mount.content_sha256
        _add(
            f"envcfg-{idx}.cfg", mount.target, mount.mode, data,
            expected_sha, {"0400", "0440", "0444"}, is_secret=False,
        )

    for idx, mount in enumerate(secret_mounts):
        data = secret_files.get(mount.slot)
        expected_sha = (
            (fallback_digests or {}).get(f"secret:{mount.slot}")
            or plan.configuration.secret_digests.get(mount.slot)
        )
        if data is None or not expected_sha:
            raise RemoteError("remote_secret_reference_unavailable")
        _add(
            f"secret-{idx}.sec", mount.target, mount.mode, data,
            expected_sha, {"0400", "0440"}, is_secret=True,
        )

    summary.sort(key=lambda item: item["target"])
    return docker_mounts, delivery_digest(summary)


materialize_readonly_files = _materialize_readonly_files


def prepare_storage(docker, deployment, revision, authorize_network):
    namespace = deployment.plan.binding.namespace
    known = labels(deployment, revision)
    existing_networks = {item["Name"]: item for item in docker.api("GET", "/networks")}
    for net_name, net_spec in deployment.plan.normalized_spec.networks.items():
        docker_net_name = f"{namespace}-{net_name}"
        is_internal = net_spec.egress == "restricted"
        driver = net_spec.driver
        network = existing_networks.get(docker_net_name)
        if network is None:
            network = docker.api("POST", "/networks/create", {
                "Name": docker_net_name,
                "Driver": driver,
                "Internal": is_internal,
                "Labels": known,
                "CheckDuplicate": True,
            })
        else:
            owner = network.get("Labels") or {}
            if (
                owner.get("cloudhelm.installation") != known["cloudhelm.installation"]
                or owner.get("cloudhelm.namespace") != namespace
                or network.get("Driver") != driver
                or bool(network.get("Internal")) != is_internal
            ):
                raise RemoteError("remote_network_ownership_conflict")
        if is_internal and authorize_network is not None:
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
    if (
        owner.get("cloudhelm.installation") != binding.installation_id
        or owner.get("cloudhelm.namespace") != binding.namespace
    ):
        raise RemoteError("remote_volume_ownership_conflict")


def check_database_mount(docker, plan, actual):
    database = database_service(plan)
    if database is None or database not in plan.normalized_spec.services:
        raise RemoteError("remote_volume_ownership_conflict")
    writable_mounts = [item for item in plan.normalized_spec.services[database].volumes if not item.read_only]
    if not writable_mounts:
        return None
    primary = next(
        (item for item in writable_mounts if item.target == "/var/lib/postgresql/data"),
        writable_mounts[0],
    )
    for mount in writable_mounts:
        name = plan.binding.namespace + "-" + mount.source
        volume = docker.api("GET", "/volumes/" + name)
        _check_volume(volume, plan.binding)
        if volume["Name"] != name or not any(
            item.get("Name") == name
            and item.get("Source") == volume["Mountpoint"]
            and item.get("Destination") == mount.target
            and item.get("RW", True) == (not mount.read_only)
            for item in (actual.get("Mounts") or ())
        ):
            raise RemoteError("remote_volume_ownership_conflict")
    return plan.binding.namespace + "-" + primary.source


def runtime_image(plan, role: str) -> str:
    return plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]


def verify_images(docker, update, roles, *, local_tags=None):
    tags = local_tags or update.get("local_tags") or {}
    expected_ids = update["expected_loaded_image_ids"]
    for role in roles:
        ref = tags.get(role) or expected_ids[role]
        image = docker.api("GET", "/images/" + quote(ref, safe="") + "/json")
        if image["Id"] != expected_ids[role]:
            raise RemoteError("remote_loaded_image_identity_mismatch")


def healthcheck(check):
    return {
        "Test": ["NONE"] if check.disable else list(check.test),
        "Interval": _parse_duration_ns(check.interval or "5s"),
        "Timeout": _parse_duration_ns(check.timeout or "3s"),
        "Retries": check.retries if check.retries is not None else 3,
        "StartPeriod": _parse_duration_ns(check.start_period or "5s"),
    }


def service_payload(
    resources,
    deployment,
    role: str,
    environment: dict[str, str],
    revision: int,
    *,
    readonly_mounts=(),
    mounted_config_digest=None,
):
    plan, namespace = deployment.plan, deployment.plan.binding.namespace
    spec = plan.normalized_spec.services[role]
    ports = port_bindings(spec)
    exposed_ports = {key: {} for key in ports}
    for expose_port in (spec.expose or ()):
        exposed_ports[f"{expose_port}/tcp"] = {}
    mounts = [
        {"Type": "volume", "Source": namespace + "-" + mount.source, "Target": mount.target, "ReadOnly": mount.read_only}
        for mount in spec.volumes
    ]
    mounts.extend(readonly_mounts)
    log_cfg = (
        {"Type": spec.logging.driver, "Config": {"max-size": spec.logging.max_size, "max-file": str(spec.logging.max_file)}}
        if spec.logging is not None
        else {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "2"}}
    )
    docker_nets = [f"{namespace}-{net}" for net in service_networks(plan, role)]
    primary_net = docker_nets[0] if docker_nets else None
    host_config = {
        "NetworkMode": primary_net or "none",
        "CgroupParent": resources.parent,
        "RestartPolicy": {"Name": spec.restart},
        "Memory": min(spec.mem_limit_bytes, plan.configuration.resources.memory_mib * 1024**2)
        if spec.mem_limit_bytes else plan.configuration.resources.memory_mib * 1024**2,
        "NanoCpus": min(spec.cpus_millicores, plan.configuration.resources.cpu_millicores) * 1_000_000
        if spec.cpus_millicores else plan.configuration.resources.cpu_millicores * 1_000_000,
        "PidsLimit": min(spec.pids_limit, plan.configuration.resources.pids)
        if spec.pids_limit else plan.configuration.resources.pids,
        "PortBindings": ports,
        "LogConfig": log_cfg,
        "Mounts": mounts,
    }
    if spec.read_only is not None:
        host_config["ReadonlyRootfs"] = spec.read_only
    if spec.tmpfs:
        host_config["Tmpfs"] = {item.target: tmpfs_options(item) for item in spec.tmpfs}
    if spec.shm_size_bytes is not None:
        host_config["ShmSize"] = spec.shm_size_bytes
    if spec.dns_opt:
        host_config["DnsOptions"] = list(spec.dns_opt)
    if spec.extra_hosts:
        host_config["ExtraHosts"] = list(spec.extra_hosts)
    if spec.init is not None:
        host_config["Init"] = spec.init
    if spec.ulimits:
        host_config["Ulimits"] = [
            {"Name": name, "Soft": limit.soft, "Hard": limit.hard}
            for name, limit in sorted(spec.ulimits.items())
        ]

    merged_labels = dict(spec.labels or {})
    service_config_digest = (
        (plan.step_inputs.get("service_update") or {}).get("service_config_digests") or {}
    ).get(role)
    merged_labels.update(
        labels(
            deployment,
            revision,
            mounted_config_digest=mounted_config_digest,
            service_config_digest=service_config_digest,
        )
    )
    merged_labels["cloudhelm.service"] = role
    if role == database_service(plan):
        merged_labels["cloudhelm.database"] = role

    payload = {
        "Image": runtime_image(plan, role),
        "Env": [key + "=" + value for key, value in environment.items()],
        "Labels": merged_labels,
        "ExposedPorts": exposed_ports,
        "HostConfig": host_config,
    }
    if primary_net is not None:
        payload["NetworkingConfig"] = {"EndpointsConfig": {primary_net: {"Aliases": [role]}}}
    if spec.command is not None:
        payload["Cmd"] = list(spec.command)
    if spec.entrypoint is not None:
        payload["Entrypoint"] = list(spec.entrypoint)
    if spec.user is not None:
        payload["User"] = spec.user
    if spec.working_dir is not None:
        payload["WorkingDir"] = spec.working_dir
    if spec.stop_signal is not None:
        payload["StopSignal"] = spec.stop_signal
    if spec.stop_grace_period is not None:
        payload["StopTimeout"] = parse_duration_seconds(spec.stop_grace_period)
    if check := spec.healthcheck:
        payload["Healthcheck"] = healthcheck(check)
    return payload


def connect_extra_networks(docker, plan, role: str, container_id: str) -> None:
    """将容器接入主网络之外的其余声明网络并绑定服务 DNS 别名。"""
    namespace = plan.binding.namespace
    extra = [f"{namespace}-{net}" for net in service_networks(plan, role)[1:]]
    for net_name in extra:
        docker.api(
            "POST",
            f"/networks/{quote(net_name, safe='')}/connect",
            {"Container": container_id, "EndpointConfig": {"Aliases": [role]}},
        )


def create_service(
    docker,
    resources,
    deployment,
    role: str,
    environment: dict[str, str],
    revision: int,
    *,
    mount_base_dir: Path | None = None,
    config_files: dict[str, bytes] | None = None,
    secret_files: dict[str, bytes] | None = None,
    fallback_digests: dict[str, str] | None = None,
    precomputed_readonly: tuple[list[dict], str | None] | None = None,
):
    if precomputed_readonly is not None:
        readonly_mounts, mounted_digest = precomputed_readonly
    elif mount_base_dir is not None:
        readonly_mounts, mounted_digest = _materialize_readonly_files(
            mount_base_dir, deployment, role, config_files or {}, secret_files or {}, revision,
            docker=docker, fallback_digests=fallback_digests,
        )
    else:
        readonly_mounts, mounted_digest = ([], None)
    payload = service_payload(
        resources, deployment, role, environment, revision,
        readonly_mounts=readonly_mounts, mounted_config_digest=mounted_digest,
    )
    name = deployment.plan.binding.namespace + "-" + role
    container = docker.api("POST", "/containers/create?name=" + name, payload)["Id"]
    expected = deployment.plan.step_inputs["service_update"]["expected_loaded_image_ids"][role]
    if docker.inspect(container)["Image"] != expected:
        raise RemoteError("remote_loaded_image_identity_mismatch")
    connect_extra_networks(docker, deployment.plan, role, container)
    docker.api("POST", "/containers/" + container + "/start")
    return container


def wait_ready(docker, name, *, condition, deadline, failure="remote_health_failed"):
    while time.monotonic() < deadline:
        actual = docker.inspect(name)
        state = actual["State"]
        if condition == "service_completed_successfully":
            status = state.get("Status")
            if status == "exited":
                if state.get("ExitCode") == 0:
                    return actual
                raise RemoteError(failure)
            if status in {"dead", "removing"} or state.get("OOMKilled"):
                raise RemoteError(failure)
        elif state["Running"]:
            if condition == "service_started" or state.get("Health", {}).get("Status") == "healthy":
                return actual
        time.sleep(1)
    raise RemoteError(failure)


def database_revision(docker, name, *, user, database):
    """PostgreSQL alembic_version 只读兜底查询，供未声明 version_command 时使用。"""
    if not user or not database:
        return None
    try:
        output = docker.command(
            "exec", name, "psql", "-X", "-U", user, "-d", database, "-At",
            "-c", "SELECT version_num FROM public.alembic_version LIMIT 1",
        ).decode("utf-8", errors="ignore").strip()
        return output.splitlines()[-1].strip() if output else None
    except RemoteError:
        return None
