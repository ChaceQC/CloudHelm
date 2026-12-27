"""托管密钥、环境配置文件与 Registry 凭据的节点本地落盘、校验与过期回收。"""

from __future__ import annotations

import base64
from collections.abc import Iterable
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import stat

from packages.contracts.nodes.remote_channel import RemotePlan
from .ledger import RemoteError

MAX_MANAGED_BYTES = 262_144


def managed_key(identity: str, digest: str) -> str:
    return hashlib.sha256(f"{identity}\0{digest}".encode("utf-8")).hexdigest()


def atomic_write_0400(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), 0o400)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def read_verified(path: Path, expected_sha256: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise RemoteError("remote_secret_reference_unavailable") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > MAX_MANAGED_BYTES
        ):
            raise RemoteError("remote_secret_file_permissions_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_MANAGED_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_MANAGED_BYTES or "sha256:" + hashlib.sha256(data).hexdigest() != expected_sha256:
        raise RemoteError("remote_secret_reference_unavailable")
    return data


def fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def required_slots_for_services(
    deployment,
    services: Iterable[str] | None,
) -> tuple[set[str], set[str]]:
    plan = deployment.plan
    runtime = deployment.manifest.runtime
    config = plan.configuration.configuration
    if services is None:
        return set(config.secret_refs), set(config.config_files)
    roles = set(services)
    if not roles:
        return set(), set()
    secret_slots: set[str] = set()
    for slot_name, slot in runtime.secret_reference_contract.items():
        if roles.intersection(slot.services):
            secret_slots.add(slot_name)
    for role in roles:
        for mount in plan.normalized_spec.secret_file_mounts.get(role, ()):
            secret_slots.add(mount.slot)
    config_slots: set[str] = set()
    for role in roles:
        for mount in plan.normalized_spec.config_file_mounts.get(role, ()):
            config_slots.add(mount.slot)
    return secret_slots, config_slots


def has_managed_inputs(backend, deployment, *, services: Iterable[str] | None = None) -> bool:
    config = deployment.plan.configuration.configuration
    secret_digests = deployment.plan.configuration.secret_digests
    secret_slots, config_slots = required_slots_for_services(deployment, services)
    for slot in secret_slots:
        ref = config.secret_refs.get(slot)
        digest = secret_digests.get(slot)
        if not ref or not digest:
            return False
        try:
            read_verified(backend._secret_path(ref, digest), digest)
        except RemoteError:
            return False
    for slot in config_slots:
        file_ref = config.config_files.get(slot)
        if file_ref is None:
            return False
        try:
            read_verified(
                backend._config_file_path(file_ref.file_version_id, file_ref.content_sha256),
                file_ref.content_sha256,
            )
        except RemoteError:
            return False
    return True


def ensure_bundle_inputs(
    backend,
    deployment,
    grant_id: str | None,
    *,
    services: tuple[str, ...] | None = None,
    require_registry: bool = False,
) -> None:
    plan = deployment.plan
    config = plan.configuration.configuration
    secret_slots, config_slots = required_slots_for_services(deployment, services)
    need_secrets_or_configs = bool(secret_slots or config_slots) and not backend.has_managed_inputs(
        deployment, services=services,
    )
    required_creds = backend._needed_registry_credential_ids(deployment) if require_registry else set()
    cached_creds = backend._registry_credentials.get(deployment.operation_id, {})
    need_creds = bool(required_creds - set(cached_creds))
    if not need_secrets_or_configs and not need_creds:
        return
    if backend.channel is None or not hasattr(backend.channel, "bundle_inputs") or not grant_id:
        if need_creds and not need_secrets_or_configs:
            raise RemoteError("remote_registry_access_denied")
        raise RemoteError("remote_secret_reference_unavailable")
    bundle = backend.channel.bundle_inputs(
        deployment.operation_id,
        grant_id,
        plan.executor_instance,
        plan.generation,
        services=services,
    )
    if bundle.operation_id != deployment.operation_id or bundle.plan_digest != deployment.plan_digest:
        raise RemoteError("remote_secret_reference_unavailable")
    secret_digests = plan.configuration.secret_digests
    for item in bundle.secrets:
        if services is not None and item.slot not in secret_slots:
            raise RemoteError("remote_bundle_scope_invalid")
        expected_ref = config.secret_refs.get(item.slot)
        expected_sha = secret_digests.get(item.slot)
        if expected_ref != item.secret_ref or not expected_sha or item.content_sha256 != expected_sha:
            raise RemoteError("remote_secret_reference_unavailable")
        try:
            raw = base64.b64decode(item.content_base64, validate=True)
        except (ValueError, TypeError):
            raise RemoteError("remote_secret_reference_unavailable") from None
        backend.store_managed_secret(item.secret_ref, expected_sha, raw)
    for item in bundle.config_files:
        if services is not None and item.slot not in config_slots:
            raise RemoteError("remote_bundle_scope_invalid")
        expected = config.config_files.get(item.slot)
        if expected is None or expected.file_version_id != item.file_version_id or expected.content_sha256 != item.content_sha256:
            raise RemoteError("remote_config_file_unavailable")
        backend.store_managed_config_file(
            item.file_version_id,
            expected.content_sha256,
            item.content_utf8.encode("utf-8"),
        )
    if bundle.registry_credentials:
        op_creds = backend._registry_credentials.setdefault(deployment.operation_id, {})
        for cred in bundle.registry_credentials:
            try:
                raw_secret = base64.b64decode(cred.secret_base64, validate=True)
                secret_text = raw_secret.decode("utf-8")
            except (ValueError, TypeError, UnicodeDecodeError):
                raise RemoteError("remote_registry_access_denied") from None
            if "sha256:" + hashlib.sha256(raw_secret).hexdigest() != cred.secret_sha256:
                raise RemoteError("remote_registry_access_denied")
            op_creds[cred.credential_id] = {
                "credential_id": cred.credential_id,
                "registry_host": cred.registry_host,
                "auth_kind": cred.auth_kind,
                "username": cred.username,
                "secret": secret_text,
            }
    if (secret_slots or config_slots) and not backend.has_managed_inputs(deployment, services=services):
        raise RemoteError("remote_secret_reference_unavailable")
    if require_registry:
        op_creds = backend._registry_credentials.get(deployment.operation_id, {})
        for src in getattr(plan, "registry_sources", ()):
            if src.credential_id is not None:
                matched = op_creds.get(src.credential_id)
                if matched is None or matched["registry_host"] != src.registry_host:
                    raise RemoteError("remote_registry_access_denied")


def service_file_inputs(backend, deployment, role: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
    config_files: dict[str, bytes] = {}
    for mount in deployment.plan.normalized_spec.config_file_mounts.get(role, ()):
        config_files[mount.slot] = read_verified(
            backend._config_file_path(mount.file_version_id, mount.content_sha256),
            mount.content_sha256,
        )
    secret_files: dict[str, bytes] = {}
    for mount in deployment.plan.normalized_spec.secret_file_mounts.get(role, ()):
        secret_files[mount.slot] = backend._read_secret_bytes(deployment, mount.slot, mount.secret_ref)
    return config_files, secret_files


def cleanup_unused_config_copies(backend) -> dict[str, int]:
    """在无未结束操作且无未交还应急会话时，安全回收过期的只读挂载与托管密钥/配置副本。"""
    cleaned = {"mounted_dirs": 0, "secrets": 0, "configs": 0}
    if not hasattr(backend.ledger, "db"):
        return cleaned
    db = backend.ledger.db
    if (
        db.execute("SELECT 1 FROM operations WHERE status IN ('active', 'stopping') LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM closeouts WHERE receipt IS NULL LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM restart_operations WHERE status='unknown' LIMIT 1").fetchone()
        or db.execute("SELECT 1 FROM backup_operations WHERE status IN ('running', 'unknown') LIMIT 1").fetchone()
    ):
        return cleaned
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emergency_sessions'"
    ).fetchone():
        if db.execute("SELECT 1 FROM emergency_sessions WHERE receipt IS NULL LIMIT 1").fetchone():
            return cleaned

    kept_mount_dirs: set[Path] = set()
    kept_op_ids: set[str] = set()
    try:
        all_containers = backend.docker.api("GET", "/containers/json?all=1") or []
    except RemoteError:
        return cleaned

    for item in all_containers:
        lbls = item.get("Labels") or {}
        if "cloudhelm.namespace" not in lbls:
            continue
        if op_id := lbls.get("cloudhelm.operation"):
            kept_op_ids.add(op_id)
        try:
            detail = backend.docker.inspect(item["Id"])
        except RemoteError:
            return cleaned
        for mount in (detail.get("Mounts") or ()):
            if mount.get("Type") == "bind" and isinstance(mount.get("Source"), str):
                src = Path(mount["Source"]).resolve(strict=False)
                kept_mount_dirs.add(src.parent)

    for row in db.execute(
        "SELECT id FROM operations WHERE status='stopped' "
        "OR rowid IN (SELECT MAX(rowid) FROM operations WHERE status='succeeded' GROUP BY binding)"
    ).fetchall():
        kept_op_ids.add(row["id"])

    kept_secret_keys: set[str] = set()
    kept_config_keys: set[str] = set()
    for op_id in kept_op_ids:
        row = db.execute("SELECT payload FROM operations WHERE id=?", (op_id,)).fetchone()
        if row is None:
            continue
        try:
            dep = RemotePlan.model_validate_json(row["payload"])
        except ValueError:
            continue
        plan = dep.plan
        cfg = plan.configuration.configuration
        for slot, ref in cfg.secret_refs.items():
            digest = plan.configuration.secret_digests.get(slot)
            if ref and digest:
                kept_secret_keys.add(managed_key(ref, digest))
        for file_ref in cfg.config_files.values():
            kept_config_keys.add(managed_key(file_ref.file_version_id, file_ref.content_sha256))
        rev_dir = (
            backend.directory.resolve()
            / plan.binding.namespace
            / "mounted-configs"
            / str(plan.expected_state.environment_revision + 1)
        )
        for role in plan.normalized_spec.services:
            kept_mount_dirs.add(rev_dir / role)

    root_resolved = backend.directory.resolve()
    for ns_dir in root_resolved.iterdir():
        if not ns_dir.name.startswith("ch-") or ns_dir.is_symlink() or not ns_dir.is_dir():
            continue
        mounted_root = ns_dir / "mounted-configs"
        if mounted_root.is_symlink() or not mounted_root.is_dir():
            continue
        for rev_dir in list(mounted_root.iterdir()):
            if rev_dir.is_symlink() or not rev_dir.is_dir():
                continue
            for role_dir in list(rev_dir.iterdir()):
                if role_dir.is_symlink() or not role_dir.is_dir():
                    continue
                if role_dir.resolve(strict=False) in kept_mount_dirs:
                    continue
                try:
                    shutil.rmtree(role_dir)
                    cleaned["mounted_dirs"] += 1
                except OSError:
                    pass
            fsync_dir(rev_dir)
            try:
                if not any(rev_dir.iterdir()):
                    rev_dir.rmdir()
            except OSError:
                pass
        fsync_dir(mounted_root)

    for directory, kept, key in (
        (backend.managed_secrets_dir, kept_secret_keys, "secrets"),
        (backend.managed_configs_dir, kept_config_keys, "configs"),
    ):
        touched = False
        for entry in list(directory.iterdir()):
            if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
                continue
            if entry.name in kept:
                continue
            try:
                entry.unlink()
                cleaned[key] += 1
                touched = True
            except OSError:
                pass
        if touched:
            fsync_dir(directory)
    return cleaned
