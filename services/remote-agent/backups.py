"""节点侧带在线许可的加密备份与部分覆盖保护恢复执行器。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from uuid import uuid4

from modules.common.errors import TaskBoundaryError
from modules.secret_box import open_envelope, seal_envelope
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.permits import accept_grant, check_start
from packages.contracts.deployments.records import EnvironmentState, TargetObservation
from packages.contracts.maintenance.backups import (
    BackupArtifactEntry,
    BackupPermitRequest,
    MaintenanceServiceSource,
    RemoteBackupJob,
    RemoteBackupResult,
    RemoteRestoreJob,
    RemoteRestoreResult,
    RestorePermitRequest,
)
from . import containers, emergency_ledger
from .ledger import RemoteError, private_directory

_BACKUP_MAGIC = b"CHBK1"
_TAG_PREFIX = b"cloudhelm-backup-v1|"
_KEK_DOMAIN = b"cloudhelm-node-backup-kek-v1"
_CHUNK_BYTES = 1024 * 1024
_MAX_BACKUP_BYTES = 4 * 1024**3
_MIN_FREE_BYTES = 64 * 1024 * 1024
_EXEC_TIMEOUT_SECONDS = 600
_RESTORE_READY_TIMEOUT_SECONDS = 30.0
_RESTORE_READY_POLL_INTERVAL_SECONDS = 0.5
_RESTORE_FALLBACK_READY_TIMEOUT_SECONDS = 5.0


class _BackupFailure(RuntimeError):
    def __init__(self, reason_code: str, *, status: str = "failed", verified_sha256: str | None = None):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.status = status
        self.verified_sha256 = verified_sha256


def _safe_segment(value: str, *, code: str = "backup_path_invalid") -> str:
    if not value or "/" in value or "\\" in value or "\x00" in value or value in {".", ".."}:
        raise _BackupFailure(code)
    return value


def _sha256_file(path: Path) -> tuple[int, str]:
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(65_536):
            total += len(chunk)
            hasher.update(chunk)
    return total, "sha256:" + hasher.hexdigest()


def _resolve_resources_vector(ledger, service_sources: dict[str, MaintenanceServiceSource]):
    for source in service_sources.values():
        try:
            dep, _ = emergency_ledger.original(ledger, source.operation_id)
            return dep.plan.configuration.resources
        except RemoteError:
            continue
    return None


def _check_free_space(target_dir: Path, resources, resources_vector) -> int:
    available = shutil.disk_usage(target_dir).free
    if resources is not None and resources_vector is not None and hasattr(resources, "verify"):
        try:
            verified = resources.verify(resources_vector)
        except RemoteError as error:
            raise _BackupFailure(str(error)) from None
        if isinstance(verified, dict) and isinstance(verified.get("available_bytes"), int):
            available = min(available, verified["available_bytes"])
    if available < _MIN_FREE_BYTES:
        raise _BackupFailure("backup_space_insufficient")
    return available


def _load_or_create_backup_key(state_dir: Path) -> bytes:
    env_path = os.environ.get("CLOUDHELM_BACKUP_KEY_FILE")
    key_path = Path(env_path) if env_path else (state_dir / "backup.key")
    if not key_path.exists():
        if env_path:
            raise _BackupFailure("backup_key_unavailable")
        material = secrets.token_hex(32).encode("ascii")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(key_path, flags, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(material)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            pass
        except OSError:
            raise _BackupFailure("backup_key_unavailable") from None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(key_path, flags)
    except OSError:
        raise _BackupFailure("backup_key_unavailable") from None
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size < 32 or info.st_size > 4096:
                raise _BackupFailure("backup_key_invalid")
            if hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise _BackupFailure("backup_key_permissions_invalid")
            material = handle.read(4097).strip()
    except _BackupFailure:
        raise
    except OSError:
        raise _BackupFailure("backup_key_unavailable") from None
    if len(material) < 32:
        raise _BackupFailure("backup_key_invalid")
    return hmac.new(_KEK_DOMAIN, material, hashlib.sha256).digest()


def _encrypt_file(src: Path, dst: Path, *, kek: bytes, binding_id: str, backup_id: str) -> None:
    tmp = dst.with_name(f".{dst.name}.tmp-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out_handle, src.open("rb") as in_handle:
            out_handle.write(_BACKUP_MAGIC)
            index = 0
            pending = in_handle.read(_CHUNK_BYTES)
            if not pending:
                raise _BackupFailure("backup_archive_empty")
            while pending:
                nxt = in_handle.read(_CHUNK_BYTES)
                is_final = 1 if not nxt else 0
                aad = f"backup|{binding_id}|{backup_id}|{index}|{is_final}".encode("utf-8")
                try:
                    sealed = seal_envelope(
                        pending,
                        kek=kek,
                        aad=aad,
                        tag_prefix=_TAG_PREFIX,
                        max_bytes=_CHUNK_BYTES,
                        invalid_code="backup_encryption_failed",
                    )
                except TaskBoundaryError as error:
                    raise _BackupFailure(error.code) from None
                out_handle.write(len(sealed).to_bytes(4, "big"))
                out_handle.write(sealed)
                index += 1
                pending = nxt
            out_handle.write((0).to_bytes(4, "big"))
            out_handle.flush()
            os.fsync(out_handle.fileno())
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def _decrypt_file(src: Path, dst: Path, *, kek: bytes, binding_id: str, backup_id: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(dst, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out_handle, src.open("rb") as in_handle:
            magic = in_handle.read(len(_BACKUP_MAGIC))
            if magic != _BACKUP_MAGIC:
                raise _BackupFailure("backup_decryption_failed")
            index = 0
            total_written = 0
            saw_final = False
            while True:
                header = in_handle.read(4)
                if len(header) != 4:
                    raise _BackupFailure("backup_decryption_failed")
                length = int.from_bytes(header, "big")
                if length == 0:
                    if not saw_final or in_handle.read(1):
                        raise _BackupFailure("backup_decryption_failed")
                    break
                if length > _CHUNK_BYTES + 1024:
                    raise _BackupFailure("backup_decryption_failed")
                blob = in_handle.read(length)
                if len(blob) != length:
                    raise _BackupFailure("backup_decryption_failed")
                peek = in_handle.read(4)
                if len(peek) != 4:
                    raise _BackupFailure("backup_decryption_failed")
                next_len = int.from_bytes(peek, "big")
                in_handle.seek(-4, os.SEEK_CUR)
                is_final = 1 if next_len == 0 else 0
                aad = f"backup|{binding_id}|{backup_id}|{index}|{is_final}".encode("utf-8")
                try:
                    plain = open_envelope(
                        blob,
                        kek=kek,
                        aad=aad,
                        tag_prefix=_TAG_PREFIX,
                        failed_code="backup_decryption_failed",
                    )
                except TaskBoundaryError as error:
                    raise _BackupFailure(error.code) from None
                total_written += len(plain)
                if total_written > _MAX_BACKUP_BYTES:
                    raise _BackupFailure("backup_archive_too_large")
                out_handle.write(plain)
                index += 1
                if is_final:
                    saw_final = True
            out_handle.flush()
    except BaseException:
        dst.unlink(missing_ok=True)
        raise


def _container_env(inspect_data: dict) -> dict[str, str]:
    raw = (inspect_data.get("Config") or {}).get("Env") or ()
    return dict(item.split("=", 1) for item in raw if isinstance(item, str) and "=" in item)


def _locate_database_container(
    docker,
    binding,
    database_service: str | None,
    service_sources: dict[str, MaintenanceServiceSource],
) -> tuple[str | None, str | None, dict | None]:
    """根据计划锁定的 database_service 与 service_sources 精准定位数据库容器并核验归属。"""
    if not database_service:
        return None, None, None
    namespace = binding.namespace
    source = service_sources.get(database_service)
    expected_name = f"{namespace}-{database_service}"
    cname = source.container_name if (source is not None and source.container_name) else expected_name
    if not cname.startswith(namespace + "-"):
        raise _BackupFailure("backup_database_unavailable")
    try:
        info = docker.inspect(cname)
    except RemoteError:
        raise _BackupFailure("backup_database_unavailable") from None
    lbls = (info.get("Config") or {}).get("Labels") or {}
    if (
        lbls.get("cloudhelm.namespace") != namespace
        or lbls.get("cloudhelm.installation") != binding.installation_id
    ):
        raise _BackupFailure("backup_database_unavailable")
    if source is not None and lbls.get("cloudhelm.operation") != source.operation_id:
        raise _BackupFailure("remote_actual_state_drift")
    if source is not None and source.loaded_image_id and info.get("Image") != source.loaded_image_id:
        raise _BackupFailure("remote_actual_state_drift")
    return database_service, cname, info


def _default_dump_command(env: dict[str, str]) -> tuple[str, ...] | None:
    if any(k in env for k in ("POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD")):
        pg_user = env.get("POSTGRES_USER") or "postgres"
        pg_db = env.get("POSTGRES_DB") or pg_user
        return (
            "sh",
            "-c",
            'export PGPASSWORD="${POSTGRES_PASSWORD:-}"; exec pg_dump -U "$1" -d "$2"',
            "sh",
            pg_user,
            pg_db,
        )
    if any(k in env for k in ("MYSQL_DATABASE", "MARIADB_DATABASE", "MYSQL_ROOT_PASSWORD", "MARIADB_ROOT_PASSWORD")):
        db_name = env.get("MYSQL_DATABASE") or env.get("MARIADB_DATABASE") or ""
        return (
            "sh",
            "-c",
            'export MYSQL_PWD="${MYSQL_ROOT_PASSWORD:-${MARIADB_ROOT_PASSWORD:-${MYSQL_PASSWORD:-${MARIADB_PASSWORD:-}}}}"; '
            'bin=$(command -v mariadb-dump || command -v mysqldump); '
            'if [ -n "$1" ]; then exec "$bin" -u root --single-transaction "$1"; '
            'else exec "$bin" -u root --single-transaction --all-databases; fi',
            "sh",
            db_name,
        )
    return None


def _exec_dump_to_file(docker, container_name: str, command: tuple[str, ...], output_path: Path, max_bytes: int) -> None:
    if type(docker).__name__ == "Docker" and hasattr(docker, "endpoint") and Path(docker.endpoint).exists():
        args = [
            "/usr/bin/docker",
            "--config",
            str(docker.directory),
            "--host",
            "unix://" + str(docker.endpoint),
            "exec",
            container_name,
            *command,
        ]
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
            )
            written = 0
            assert proc.stdout is not None
            with output_path.open("wb") as handle:
                while chunk := proc.stdout.read(65_536):
                    written += len(chunk)
                    if written > max_bytes:
                        proc.kill()
                        proc.wait(timeout=5)
                        raise _BackupFailure("backup_space_insufficient")
                    handle.write(chunk)
            _, _ = proc.communicate(timeout=_EXEC_TIMEOUT_SECONDS)
            if proc.returncode != 0:
                raise _BackupFailure("backup_dump_failed")
            return
        except _BackupFailure:
            raise
        except (OSError, subprocess.TimeoutExpired):
            raise _BackupFailure("backup_dump_failed") from None
    try:
        raw = docker.command("exec", container_name, *command, timeout=_EXEC_TIMEOUT_SECONDS)
    except RemoteError:
        raise _BackupFailure("backup_dump_failed") from None
    if len(raw) > max_bytes:
        raise _BackupFailure("backup_space_insufficient")
    output_path.write_bytes(raw)


def _exec_restore_from_file(docker, container_name: str, command: tuple[str, ...], input_path: Path) -> None:
    if type(docker).__name__ == "Docker" and hasattr(docker, "endpoint") and Path(docker.endpoint).exists():
        args = [
            "/usr/bin/docker",
            "--config",
            str(docker.directory),
            "--host",
            "unix://" + str(docker.endpoint),
            "exec",
            "-i",
            container_name,
            *command,
        ]
        try:
            with input_path.open("rb") as handle:
                proc = subprocess.run(
                    args,
                    stdin=handle,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=_EXEC_TIMEOUT_SECONDS,
                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
                )
            if proc.returncode != 0:
                raise _BackupFailure("restore_command_failed", status="unknown")
            return
        except _BackupFailure:
            raise
        except (OSError, subprocess.TimeoutExpired):
            raise _BackupFailure("restore_execution_unconfirmed", status="unknown") from None
    try:
        docker.command("exec", "-i", container_name, *command, input_bytes=input_path.read_bytes(), timeout=_EXEC_TIMEOUT_SECONDS)
    except RemoteError:
        raise _BackupFailure("restore_command_failed", status="unknown") from None


def _resolve_volume_mountpoint(docker, binding, volume_name: str) -> Path:
    _safe_segment(volume_name, code="backup_volume_invalid")
    namespace = binding.namespace
    full_name = volume_name if volume_name.startswith(namespace + "-") else f"{namespace}-{volume_name}"
    try:
        detail = docker.api("GET", "/volumes/" + quote(full_name, safe=""))
    except RemoteError:
        raise _BackupFailure("backup_volume_unavailable") from None
    owner = (detail or {}).get("Labels") or {}
    if (
        owner.get("cloudhelm.namespace") != namespace
        or owner.get("cloudhelm.installation") != binding.installation_id
    ):
        raise _BackupFailure("remote_volume_ownership_conflict")
    mountpoint = (detail or {}).get("Mountpoint")
    if not isinstance(mountpoint, str) or not mountpoint:
        raise _BackupFailure("backup_volume_unavailable")
    path = Path(mountpoint).resolve(strict=True)
    if not path.is_dir():
        raise _BackupFailure("backup_volume_unavailable")
    return path


def _archive_directory(source_dir: Path, archive_path: Path) -> None:
    root = source_dir.resolve(strict=True)
    with tarfile.open(archive_path, mode="w:gz") as archive:
        for current, _, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            rel_dir = current_path.relative_to(root)
            if rel_dir != Path("."):
                archive.add(current_path, arcname=rel_dir.as_posix(), recursive=False)
            for name in sorted(files):
                entry = current_path / name
                rel_entry = (rel_dir / name).as_posix()
                if entry.is_symlink():
                    target = os.readlink(entry)
                    if Path(target).is_absolute():
                        raise _BackupFailure("backup_volume_symlink_unsafe")
                    resolved = (entry.parent / target).resolve(strict=False)
                    if not resolved.is_relative_to(root):
                        raise _BackupFailure("backup_volume_symlink_unsafe")
                archive.add(entry, arcname=rel_entry, recursive=False)


def _safe_extract_tar(archive_path: Path, destination: Path) -> None:
    root = destination.resolve(strict=True)
    with tarfile.open(archive_path, mode="r:*") as archive:
        members = archive.getmembers()
        for member in members:
            name = member.name.strip()
            parsed = PurePosixPath(name)
            if not name or parsed.is_absolute() or ".." in parsed.parts:
                raise _BackupFailure("backup_archive_unsafe")
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo() or member.islnk():
                raise _BackupFailure("backup_archive_unsafe")
            target_path = (root / parsed).resolve(strict=False)
            if not target_path.is_relative_to(root):
                raise _BackupFailure("backup_archive_unsafe")
            if member.issym():
                link_target = member.linkname
                if Path(link_target).is_absolute():
                    raise _BackupFailure("backup_archive_unsafe")
                resolved_link = (target_path.parent / link_target).resolve(strict=False)
                if not resolved_link.is_relative_to(root):
                    raise _BackupFailure("backup_archive_unsafe")
        for member in members:
            target_path = root / PurePosixPath(member.name)
            if member.isdir():
                target_path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise _BackupFailure("backup_archive_unsafe")
                with extracted, target_path.open("wb") as handle:
                    shutil.copyfileobj(extracted, handle, length=65_536)
            elif member.issym():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                if target_path.exists() or target_path.is_symlink():
                    target_path.unlink()
                os.symlink(member.linkname, target_path)


def _clear_directory_contents(directory: Path) -> None:
    for entry in directory.iterdir():
        if entry.is_symlink() or entry.is_file():
            entry.unlink()
        elif entry.is_dir():
            shutil.rmtree(entry)


def _parse_progress(raw: str | None) -> dict:
    if not raw:
        return {"touched_volumes": [], "database_started": False, "database_finished": False}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {
                "touched_volumes": list(data.get("touched_volumes") or ()),
                "database_started": bool(data.get("database_started", False)),
                "database_finished": bool(data.get("database_finished", False)),
            }
    except ValueError:
        pass
    return {"touched_volumes": [], "database_started": False, "database_finished": False}


def _update_progress(ledger, operation_id: str, progress: dict) -> None:
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
        ledger.db.execute(
            "UPDATE backup_operations SET progress_json=?, updated_at=? WHERE id=?",
            (json.dumps(progress, sort_keys=True, separators=(",", ":")), now, operation_id),
        )


def _save_backup_result(
    ledger,
    operation_id: str,
    result: RemoteBackupResult,
    *,
    artifact_path: Path | None = None,
) -> RemoteBackupResult:
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
        ledger.db.execute(
            "UPDATE backup_operations SET status=?, artifact_path=?, size_bytes=?, sha256_digest=?, "
            "result=?, updated_at=? WHERE id=?",
            (
                result.status,
                str(artifact_path) if artifact_path is not None else None,
                result.size_bytes,
                result.sha256_digest,
                result.model_dump_json(),
                now,
                operation_id,
            ),
        )
    return result


def _save_restore_result(
    ledger,
    operation_id: str,
    result: RemoteRestoreResult,
    *,
    progress: dict | None = None,
) -> RemoteRestoreResult:
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
        if progress is not None:
            ledger.db.execute(
                "UPDATE backup_operations SET status=?, sha256_digest=?, progress_json=?, result=?, updated_at=? WHERE id=?",
                (
                    result.status,
                    result.verified_sha256,
                    json.dumps(progress, sort_keys=True, separators=(",", ":")),
                    result.model_dump_json(),
                    now,
                    operation_id,
                ),
            )
        else:
            ledger.db.execute(
                "UPDATE backup_operations SET status=?, sha256_digest=?, result=?, updated_at=? WHERE id=?",
                (
                    result.status,
                    result.verified_sha256,
                    result.model_dump_json(),
                    now,
                    operation_id,
                ),
            )
    return result


def _observe_and_report(agent, binding) -> EnvironmentState:
    state = agent.backend.observe_binding(binding)
    target = agent.registration
    observation = TargetObservation(
        observation_id="remote-observation-" + uuid4().hex,
        binding_id=binding.binding_id,
        target_id=target.target_id,
        installation_id=target.installation_id,
        executor_instance=target.executor_instance,
        generation=target.generation,
        reconciled=not bool(state.unregistered_resources),
        state=state,
        conflicting_loopback_ports=agent.backend.loopback.conflicting_ports(
            exclude_binding_id=binding.binding_id,
        ) if agent.backend.loopback else (),
        active_loopback_ports=agent.backend.loopback.active_ports(
            binding.binding_id,
        ) if agent.backend.loopback else (),
        observed_at=agent.backend.utc_now(),
    )
    agent.channel.observe(observation)
    return state


def _has_conflicting_activity(ledger, binding_id: str, *, exclude_backup_id: str | None = None) -> bool:
    if ledger.db.execute(
        "SELECT 1 FROM operations WHERE binding=? AND status NOT IN ('succeeded', 'closed_retained')",
        (binding_id,),
    ).fetchone():
        return True
    if ledger.db.execute(
        "SELECT 1 FROM restart_operations WHERE binding=? AND status='unknown'",
        (binding_id,),
    ).fetchone():
        return True
    if exclude_backup_id is None:
        return bool(ledger.db.execute(
            "SELECT 1 FROM backup_operations WHERE binding=? AND status IN ('running', 'unknown')",
            (binding_id,),
        ).fetchone())
    return bool(ledger.db.execute(
        "SELECT 1 FROM backup_operations WHERE binding=? AND id!=? AND status IN ('running', 'unknown')",
        (binding_id, exclude_backup_id),
    ).fetchone())


def _safe_post_state(agent, binding) -> EnvironmentState | None:
    try:
        return agent.backend.observe_binding(binding)
    except Exception:
        return None


def _inspect_restarted_containers(docker, container_ids: list[str]) -> tuple[bool, bool]:
    """检查重启后容器是否已崩溃退出或仍处于健康检查初始化中。"""
    health_pending = False
    for cid in container_ids:
        try:
            info = docker.inspect(cid)
        except RemoteError:
            return True, False
        state = info.get("State") or {}
        status = str(state.get("Status") or "").lower()
        running = bool(state.get("Running"))
        if (
            state.get("OOMKilled")
            or status in {"exited", "dead", "removing"}
            or (not running and status not in {"created", "restarting"})
        ):
            return True, False
        if not running:
            health_pending = True
            continue
        health = state.get("Health")
        if isinstance(health, dict):
            health_status = str(health.get("Status") or "").lower()
            if health_status == "unhealthy":
                return True, False
            if health_status and health_status != "healthy":
                health_pending = True
    return False, health_pending


def _wait_post_restore_ready(
    agent,
    binding,
    container_ids: list[str],
    *,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
) -> EnvironmentState | None:
    """在拉起停机容器后等待容器健康与入口监听就绪，再采集恢复后真实状态。"""
    if not container_ids:
        return _safe_post_state(agent, binding)
    timeout = _RESTORE_READY_TIMEOUT_SECONDS if timeout_seconds is None else max(0.0, float(timeout_seconds))
    interval = (
        _RESTORE_READY_POLL_INTERVAL_SECONDS
        if poll_interval_seconds is None
        else max(0.01, float(poll_interval_seconds))
    )
    deadline = time.monotonic() + timeout
    post_state: EnvironmentState | None = None
    while True:
        terminated, health_pending = _inspect_restarted_containers(agent.backend.docker, container_ids)
        if terminated:
            return _safe_post_state(agent, binding)
        if not health_pending:
            post_state = _safe_post_state(agent, binding)
            if post_state is not None and "entry-unreachable" not in post_state.unregistered_resources:
                return post_state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if post_state is None or health_pending:
                post_state = _safe_post_state(agent, binding)
            return post_state
        time.sleep(min(interval, remaining))


def _post_state_ready_for_success(plan, post_state: EnvironmentState | None) -> tuple[bool, str | None]:
    if post_state is None:
        return True, None
    if post_state.unregistered_resources:
        if "entry-unreachable" in post_state.unregistered_resources:
            return False, "restore_entry_unreachable"
        return False, "restore_post_state_unreconciled"
    for svc_name in plan.downtime_services:
        observed_svc = post_state.services.get(svc_name)
        if observed_svc is not None and observed_svc.state != "running":
            return False, "restore_service_not_running"
    return True, None


def _reconcile_existing_backup(agent, job: RemoteBackupJob, existing) -> RemoteBackupResult:
    plan = job.plan
    if (
        existing["kind"] != "backup"
        or existing["binding"] != job.binding.binding_id
        or existing["backup_id"] != job.backup_id
        or (existing["plan_digest"] is not None and existing["plan_digest"] != job.plan_digest)
    ):
        raise RemoteError("remote_original_operation_binding_invalid")
    if existing["result"]:
        return RemoteBackupResult.model_validate_json(existing["result"])
    result = RemoteBackupResult(
        backup_id=job.backup_id,
        operation_id=job.operation_id,
        plan_digest=job.plan_digest,
        grant_id=existing["grant_id"] or job.grant_id,
        executor_instance=plan.executor_instance,
        generation=plan.generation,
        status="unknown",
        observed_at=agent.backend.utc_now(),
        reason_code="backup_execution_unconfirmed",
    )
    return _save_backup_result(agent.ledger, job.operation_id, result)


def _reconcile_existing_restore(agent, job: RemoteRestoreJob, existing) -> RemoteRestoreResult:
    plan = job.plan
    if (
        existing["kind"] != "restore"
        or existing["binding"] != job.binding.binding_id
        or existing["backup_id"] != job.backup_id
        or (existing["plan_digest"] is not None and existing["plan_digest"] != job.plan_digest)
    ):
        raise RemoteError("remote_original_operation_binding_invalid")
    if existing["result"]:
        saved = RemoteRestoreResult.model_validate_json(existing["result"])
        if (
            saved.status == "succeeded"
            and saved.post_state is not None
            and saved.post_state.unregistered_resources == ("entry-unreachable",)
        ):
            refreshed_state = _safe_post_state(agent, job.binding)
            ready, _ = _post_state_ready_for_success(plan, refreshed_state)
            if refreshed_state is not None and ready:
                refreshed = saved.model_copy(
                    update={
                        "observed_at": agent.backend.utc_now(),
                        "post_database_revision": refreshed_state.database_revision,
                        "post_state": refreshed_state,
                    }
                )
                return _save_restore_result(agent.ledger, job.operation_id, refreshed)
        return saved

    progress = _parse_progress(existing["progress_json"])
    touched_volumes = tuple(progress["touched_volumes"])
    db_touched = bool(progress["database_started"] or progress["database_finished"])
    if not touched_volumes and not db_touched:
        result = RemoteRestoreResult(
            restore_id=job.restore_id,
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            plan_digest=job.plan_digest,
            grant_id=existing["grant_id"] or job.grant_id,
            executor_instance=plan.executor_instance,
            generation=plan.generation,
            status="not_started",
            observed_at=agent.backend.utc_now(),
            verified_sha256=existing["sha256_digest"],
            partial_overwrite=False,
            touched_volumes=(),
            database_touched=False,
            reason_code="restore_interrupted_before_overwrite",
        )
        return _save_restore_result(agent.ledger, job.operation_id, result, progress=progress)

    post_state = _safe_post_state(agent, job.binding)
    result = RemoteRestoreResult(
        restore_id=job.restore_id,
        backup_id=job.backup_id,
        operation_id=job.operation_id,
        plan_digest=job.plan_digest,
        grant_id=existing["grant_id"] or job.grant_id,
        executor_instance=plan.executor_instance,
        generation=plan.generation,
        status="unknown",
        observed_at=agent.backend.utc_now(),
        verified_sha256=existing["sha256_digest"] or plan.expected_sha256,
        partial_overwrite=True,
        touched_volumes=touched_volumes,
        database_touched=db_touched,
        post_database_revision=post_state.database_revision if post_state is not None else None,
        post_state=post_state,
        reason_code="restore_partial_overwrite_detected",
    )
    return _save_restore_result(agent.ledger, job.operation_id, result, progress=progress)


def run_backup(agent, job: RemoteBackupJob) -> str:
    """按在线许可流程执行环境加密备份，并落盘记录许可与摘要。"""
    target, binding, plan = agent.registration, job.binding, job.plan
    if binding.installation_id != target.installation_id or binding.target_id != target.target_id:
        raise RemoteError("remote_original_target_mismatch")
    binding_id = _safe_segment(binding.binding_id)
    backup_id = _safe_segment(job.backup_id)

    def make_result(status: str, *, grant_id: str | None = None, **kwargs) -> RemoteBackupResult:
        return RemoteBackupResult(
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            plan_digest=job.plan_digest,
            grant_id=grant_id if grant_id is not None else job.grant_id,
            executor_instance=plan.executor_instance,
            generation=plan.generation,
            status=status,
            observed_at=agent.backend.utc_now(),
            **kwargs,
        )

    with agent.ledger.locked(binding_id):
        existing = agent.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
        if existing is not None:
            result = _reconcile_existing_backup(agent, job, existing)
            agent.channel.report_backup(result)
            return result.status

        if job.grant_id:
            result = make_result("not_started", grant_id=job.grant_id)
            agent.channel.report_backup(result)
            return result.status

        if (
            plan.executor_instance != target.executor_instance
            or plan.generation != target.generation
            or agent.backend.utc_now() >= plan.start_before
        ):
            result = make_result("not_started", reason_code="backup_job_expired")
            agent.channel.report_backup(result)
            return result.status

        if _has_conflicting_activity(agent.ledger, binding_id):
            result = make_result("not_started", reason_code="maintenance_conflict")
            agent.channel.report_backup(result)
            return result.status

        # 步前同步采集并上报实时观测，绝不拿后台缓存样本申请许可。
        state = _observe_and_report(agent, binding)
        if (
            state.unregistered_resources
            or state.environment_revision != plan.environment_revision
            or delivery_digest(state) != plan.expected_state_digest
        ):
            result = make_result("not_started", reason_code="remote_actual_state_drift")
            agent.channel.report_backup(result)
            return result.status

        mapping = agent.clock.sample(agent.channel, plan.executor_instance, plan.generation)
        request = BackupPermitRequest(
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            plan_digest=job.plan_digest,
            mapping=mapping,
            actual_state_digest=delivery_digest(state),
        )
        permit = agent.channel.backup_permit(request)
        if permit.grant is None:
            return "invalidated"
        grant = permit.grant
        expected_binding = request.binding(plan)
        if (
            permit.plan_digest != job.plan_digest
            or (permit.grant_id is not None and permit.grant_id != grant.grant_id)
            or grant.grant_id != "grant-" + expected_binding.input_digest[7:]
            or grant.binding != expected_binding
        ):
            raise RemoteError("remote_grant_binding_invalid")

        resources_vector = _resolve_resources_vector(agent.ledger, plan.service_sources)
        mapping = agent.clock.sample(agent.channel, plan.executor_instance, plan.generation)
        gate = agent.maintenance_gate(
            grant,
            mapping,
            binding_id=binding_id,
            generation=plan.generation,
            environment_revision=plan.environment_revision,
            resources_vector=resources_vector,
        )
        acceptance = accept_grant(grant, mapping, gate)

        live_state = agent.backend.observe_binding(binding)
        if live_state != state or delivery_digest(live_state) != plan.expected_state_digest:
            result = make_result("not_started", grant_id=grant.grant_id, reason_code="remote_actual_state_drift")
            agent.channel.report_backup(result)
            return result.status

        bound_job = job.model_copy(update={"grant_id": grant.grant_id})
        progress = {"stage": "started", "database_done": False, "volumes_done": []}
        now_iso = datetime.now(UTC).isoformat()
        try:
            with agent.ledger.transaction():
                agent.ledger.db.execute(
                    "INSERT INTO backup_operations("
                    "id, kind, backup_id, binding, plan_digest, request_digest, grant_id, acceptance, "
                    "progress_json, status, payload, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        job.operation_id,
                        "backup",
                        job.backup_id,
                        binding_id,
                        job.plan_digest,
                        delivery_digest(request),
                        grant.grant_id,
                        acceptance.model_dump_json(),
                        json.dumps(progress, sort_keys=True, separators=(",", ":")),
                        "running",
                        bound_job.model_dump_json(),
                        now_iso,
                        now_iso,
                    ),
                )
        except sqlite3.IntegrityError as error:
            msg = str(error)
            code = (
                "remote_maintenance_active"
                if "remote_maintenance_active" in msg
                else ("remote_control_identity_stale" if "remote_control_identity_stale" in msg else "backup_ledger_conflict")
            )
            result = make_result("not_started", grant_id=grant.grant_id, reason_code=code)
            agent.channel.report_backup(result)
            return result.status

        try:
            gate = agent.maintenance_gate(
                grant,
                mapping,
                binding_id=binding_id,
                generation=plan.generation,
                environment_revision=plan.environment_revision,
                resources_vector=resources_vector,
            )
            check_start(acceptance, mapping, gate)
        except (RemoteError, ValueError):
            result = _save_backup_result(
                agent.ledger,
                job.operation_id,
                make_result("not_started", grant_id=grant.grant_id, reason_code="remote_step_start_check_failed"),
            )
            agent.channel.report_backup(result)
            return result.status

        staging_dir: Path | None = None
        try:
            backups_root = private_directory(agent.ledger.directory / "backups")
            binding_dir = private_directory(backups_root / binding_id)
            backup_dir = private_directory(binding_dir / backup_id)
            available = _check_free_space(backup_dir, agent.backend.resources, resources_vector)
            kek = _load_or_create_backup_key(agent.ledger.directory)

            staging_dir = private_directory(backup_dir / f".stage-{secrets.token_hex(6)}")
            entries: list[BackupArtifactEntry] = []
            manifest: dict[str, object] = {
                "backup_id": job.backup_id,
                "operation_id": job.operation_id,
                "plan_digest": job.plan_digest,
                "binding_id": binding_id,
                "namespace": binding.namespace,
                "release_id": plan.release_id,
                "config_revision_id": plan.config_revision_id,
                "database_revision": job.database_revision or live_state.database_revision,
                "database_file": None,
                "volumes": {},
            }

            if job.include_database and plan.database_service:
                role, cname, info = _locate_database_container(
                    agent.backend.docker, binding, plan.database_service, plan.service_sources,
                )
                dump_cmd: tuple[str, ...] | None = plan.database_command or None
                if dump_cmd is None and info is not None:
                    dump_cmd = _default_dump_command(_container_env(info))
                if dump_cmd is None or cname is None:
                    raise _BackupFailure("backup_database_unavailable")
                db_dir = private_directory(staging_dir / "db")
                dump_path = db_dir / "database.sql"
                _exec_dump_to_file(
                    agent.backend.docker,
                    cname,
                    dump_cmd,
                    dump_path,
                    min(available // 2, _MAX_BACKUP_BYTES),
                )
                size, digest = _sha256_file(dump_path)
                entries.append(
                    BackupArtifactEntry(
                        kind="database_dump",
                        name=f"{role or 'database'}.sql",
                        size_bytes=size,
                        sha256=digest,
                    )
                )
                manifest["database_file"] = {"path": "db/database.sql", "sha256": digest, "size_bytes": size}
                progress["database_done"] = True
                _update_progress(agent.ledger, job.operation_id, progress)

            if job.include_volumes and plan.volumes:
                vol_dir = private_directory(staging_dir / "volumes")
                vol_map: dict[str, dict[str, object]] = {}
                for vol in plan.volumes:
                    mountpoint = _resolve_volume_mountpoint(agent.backend.docker, binding, vol)
                    archive_path = vol_dir / f"{vol}.tar.gz"
                    _archive_directory(mountpoint, archive_path)
                    size, digest = _sha256_file(archive_path)
                    entries.append(
                        BackupArtifactEntry(
                            kind="volume_archive",
                            name=vol,
                            size_bytes=size,
                            sha256=digest,
                        )
                    )
                    vol_map[vol] = {"path": f"volumes/{vol}.tar.gz", "sha256": digest, "size_bytes": size}
                    progress["volumes_done"].append(vol)
                    _update_progress(agent.ledger, job.operation_id, progress)
                manifest["volumes"] = vol_map

            manifest["entries"] = [item.model_dump(mode="json") for item in entries]
            manifest_path = staging_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                encoding="utf-8",
            )

            bundle_path = staging_dir / "bundle.tar.gz"
            with tarfile.open(bundle_path, mode="w:gz") as bundle:
                bundle.add(manifest_path, arcname="manifest.json")
                if (staging_dir / "db" / "database.sql").is_file():
                    bundle.add(staging_dir / "db" / "database.sql", arcname="db/database.sql")
                if (staging_dir / "volumes").is_dir():
                    for item in sorted((staging_dir / "volumes").iterdir()):
                        bundle.add(item, arcname=f"volumes/{item.name}")

            encrypted_path = backup_dir / "backup.enc"
            _encrypt_file(bundle_path, encrypted_path, kek=kek, binding_id=binding_id, backup_id=backup_id)
            final_size, final_sha256 = _sha256_file(encrypted_path)
            result = _save_backup_result(
                agent.ledger,
                job.operation_id,
                make_result(
                    "succeeded",
                    grant_id=grant.grant_id,
                    size_bytes=final_size,
                    sha256_digest=final_sha256,
                    encrypted=True,
                    entries=tuple(entries),
                ),
                artifact_path=encrypted_path,
            )
        except _BackupFailure as failure:
            result = _save_backup_result(
                agent.ledger,
                job.operation_id,
                make_result(failure.status, grant_id=grant.grant_id, reason_code=failure.reason_code),
            )
        except (RemoteError, OSError, tarfile.TarError) as error:
            reason = str(error) if isinstance(error, RemoteError) else "backup_io_error"
            result = _save_backup_result(
                agent.ledger,
                job.operation_id,
                make_result("failed", grant_id=grant.grant_id, reason_code=reason),
            )
        finally:
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)

        agent.channel.report_backup(result)
        return result.status


def _stop_downtime_services(docker, binding, plan) -> list[str]:
    stopped: list[str] = []
    namespace = binding.namespace
    db_svc = plan.overwrite_database_service if plan.restore_command else None
    for role in plan.downtime_services:
        if role == db_svc:
            continue
        source = plan.service_sources.get(role)
        cname = source.container_name if (source is not None and source.container_name) else f"{namespace}-{role}"
        if not cname.startswith(namespace + "-"):
            continue
        try:
            info = docker.inspect(cname)
        except RemoteError:
            continue
        if (info.get("State") or {}).get("Running"):
            try:
                docker.api("POST", f"/containers/{info['Id']}/stop?t=20", expected=(204, 304))
                stopped.append(info["Id"])
            except RemoteError:
                pass
    return stopped


def _start_stopped_services(docker, container_ids: list[str]) -> None:
    for cid in container_ids:
        try:
            docker.api("POST", f"/containers/{cid}/start", expected=(204, 304))
        except RemoteError:
            pass


def run_restore(agent, job: RemoteRestoreJob) -> str:
    """按在线许可流程执行备份核验与恢复，严格提供断线部分覆盖保护。"""
    target, binding, plan = agent.registration, job.binding, job.plan
    if binding.installation_id != target.installation_id or binding.target_id != target.target_id:
        raise RemoteError("remote_original_target_mismatch")
    binding_id = _safe_segment(binding.binding_id)
    backup_id = _safe_segment(job.backup_id)

    def make_result(status: str, *, grant_id: str | None = None, **kwargs) -> RemoteRestoreResult:
        return RemoteRestoreResult(
            restore_id=job.restore_id,
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            plan_digest=job.plan_digest,
            grant_id=grant_id if grant_id is not None else job.grant_id,
            executor_instance=plan.executor_instance,
            generation=plan.generation,
            status=status,
            observed_at=agent.backend.utc_now(),
            **kwargs,
        )

    with agent.ledger.locked(binding_id):
        existing = agent.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
        if existing is not None:
            result = _reconcile_existing_restore(agent, job, existing)
            agent.channel.report_restore(result)
            return result.status

        if job.grant_id:
            result = make_result("not_started", grant_id=job.grant_id)
            agent.channel.report_restore(result)
            return result.status

        if (
            plan.executor_instance != target.executor_instance
            or plan.generation != target.generation
            or agent.backend.utc_now() >= plan.start_before
        ):
            result = make_result("not_started", reason_code="restore_job_expired")
            agent.channel.report_restore(result)
            return result.status

        if _has_conflicting_activity(agent.ledger, binding_id):
            result = make_result("not_started", reason_code="maintenance_conflict")
            agent.channel.report_restore(result)
            return result.status

        # 1. 只读核验本地 backup.enc 归属与 SHA-256，不匹配立刻回报 not_started，绝不写盘、绝不改容器。
        backups_root = (agent.ledger.directory / "backups").resolve(strict=False)
        backup_dir = backups_root / binding_id / backup_id
        encrypted_path = backup_dir / "backup.enc"
        if encrypted_path.is_symlink() or not encrypted_path.is_file():
            result = make_result("not_started", reason_code="backup_artifact_missing")
            agent.channel.report_restore(result)
            return result.status
        try:
            resolved_path = encrypted_path.resolve(strict=True)
        except OSError:
            result = make_result("not_started", reason_code="backup_artifact_missing")
            agent.channel.report_restore(result)
            return result.status
        if not resolved_path.is_relative_to(backups_root):
            result = make_result("not_started", reason_code="backup_path_invalid")
            agent.channel.report_restore(result)
            return result.status

        _, actual_sha256 = _sha256_file(encrypted_path)
        if not hmac.compare_digest(actual_sha256, plan.expected_sha256):
            result = make_result(
                "not_started",
                verified_sha256=actual_sha256,
                reason_code="backup_digest_mismatch",
            )
            agent.channel.report_restore(result)
            return result.status

        # 2. 步前同步采集并上报实时观测。
        state = _observe_and_report(agent, binding)
        if (
            state.unregistered_resources
            or state.environment_revision != plan.environment_revision
            or delivery_digest(state) != plan.expected_state_digest
        ):
            result = make_result(
                "not_started",
                verified_sha256=actual_sha256,
                reason_code="remote_actual_state_drift",
            )
            agent.channel.report_restore(result)
            return result.status

        # 3. 向 Hub 申请恢复在线许可并绑定时间窗口。
        mapping = agent.clock.sample(agent.channel, plan.executor_instance, plan.generation)
        request = RestorePermitRequest(
            restore_id=job.restore_id,
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            plan_digest=job.plan_digest,
            verified_backup_sha256=actual_sha256,
            mapping=mapping,
            actual_state_digest=delivery_digest(state),
        )
        permit = agent.channel.restore_permit(request)
        if permit.grant is None:
            return "invalidated"
        grant = permit.grant
        expected_binding = request.binding(plan)
        if (
            permit.plan_digest != job.plan_digest
            or (permit.grant_id is not None and permit.grant_id != grant.grant_id)
            or grant.grant_id != "grant-" + expected_binding.input_digest[7:]
            or grant.binding != expected_binding
        ):
            raise RemoteError("remote_grant_binding_invalid")

        resources_vector = _resolve_resources_vector(agent.ledger, plan.service_sources)
        mapping = agent.clock.sample(agent.channel, plan.executor_instance, plan.generation)
        gate = agent.maintenance_gate(
            grant,
            mapping,
            binding_id=binding_id,
            generation=plan.generation,
            environment_revision=plan.environment_revision,
            resources_vector=resources_vector,
        )
        acceptance = accept_grant(grant, mapping, gate)

        live_state = agent.backend.observe_binding(binding)
        if live_state != state or delivery_digest(live_state) != plan.expected_state_digest:
            result = make_result(
                "not_started",
                grant_id=grant.grant_id,
                verified_sha256=actual_sha256,
                reason_code="remote_actual_state_drift",
            )
            agent.channel.report_restore(result)
            return result.status

        # 4. 落盘意图、grant_id 与初始 progress_json。
        bound_job = job.model_copy(update={"grant_id": grant.grant_id})
        progress = {"touched_volumes": [], "database_started": False, "database_finished": False}
        now_iso = datetime.now(UTC).isoformat()
        try:
            with agent.ledger.transaction():
                agent.ledger.db.execute(
                    "INSERT INTO backup_operations("
                    "id, kind, backup_id, binding, plan_digest, request_digest, grant_id, acceptance, "
                    "progress_json, status, sha256_digest, payload, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        job.operation_id,
                        "restore",
                        job.backup_id,
                        binding_id,
                        job.plan_digest,
                        delivery_digest(request),
                        grant.grant_id,
                        acceptance.model_dump_json(),
                        json.dumps(progress, sort_keys=True, separators=(",", ":")),
                        "running",
                        actual_sha256,
                        bound_job.model_dump_json(),
                        now_iso,
                        now_iso,
                    ),
                )
        except sqlite3.IntegrityError as error:
            msg = str(error)
            code = (
                "remote_maintenance_active"
                if "remote_maintenance_active" in msg
                else ("remote_control_identity_stale" if "remote_control_identity_stale" in msg else "restore_ledger_conflict")
            )
            result = make_result("not_started", grant_id=grant.grant_id, verified_sha256=actual_sha256, reason_code=code)
            agent.channel.report_restore(result)
            return result.status

        try:
            gate = agent.maintenance_gate(
                grant,
                mapping,
                binding_id=binding_id,
                generation=plan.generation,
                environment_revision=plan.environment_revision,
                resources_vector=resources_vector,
            )
            check_start(acceptance, mapping, gate)
        except (RemoteError, ValueError):
            result = _save_restore_result(
                agent.ledger,
                job.operation_id,
                make_result(
                    "not_started",
                    grant_id=grant.grant_id,
                    verified_sha256=actual_sha256,
                    reason_code="remote_step_start_check_failed",
                ),
                progress=progress,
            )
            agent.channel.report_restore(result)
            return result.status

        staging_dir: Path | None = None
        stopped_containers: list[str] = []
        try:
            _check_free_space(backup_dir, agent.backend.resources, resources_vector)
            kek = _load_or_create_backup_key(agent.ledger.directory)
            staging_dir = private_directory(backup_dir / f".restore-{secrets.token_hex(6)}")
            decrypted_bundle = staging_dir / "bundle.tar.gz"
            _decrypt_file(encrypted_path, decrypted_bundle, kek=kek, binding_id=binding_id, backup_id=backup_id)

            unpacked_dir = private_directory(staging_dir / "unpacked")
            _safe_extract_tar(decrypted_bundle, unpacked_dir)

            manifest_path = unpacked_dir / "manifest.json"
            if not manifest_path.is_file():
                raise _BackupFailure("backup_manifest_missing", verified_sha256=actual_sha256)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except ValueError:
                raise _BackupFailure("backup_manifest_invalid", verified_sha256=actual_sha256) from None
            if (
                not isinstance(manifest, dict)
                or manifest.get("backup_id") != job.backup_id
                or manifest.get("binding_id") != binding_id
            ):
                raise _BackupFailure("backup_manifest_mismatch", verified_sha256=actual_sha256)

            # 5. 覆写任何宿主机卷或数据库之前，先核验全部目标卷归属与归档内文件完整性。
            volumes_meta = manifest.get("volumes") if isinstance(manifest.get("volumes"), dict) else {}
            volume_targets: list[tuple[str, Path, Path]] = []
            for vol in plan.overwrite_volumes:
                mountpoint = _resolve_volume_mountpoint(agent.backend.docker, binding, vol)
                vol_entry = volumes_meta.get(vol)
                vol_archive = unpacked_dir / "volumes" / f"{vol}.tar.gz"
                if not isinstance(vol_entry, dict) or not vol_archive.is_file():
                    raise _BackupFailure("backup_volume_missing", verified_sha256=actual_sha256)
                _, vol_sha = _sha256_file(vol_archive)
                if vol_entry.get("sha256") != vol_sha:
                    raise _BackupFailure("backup_digest_mismatch", verified_sha256=actual_sha256)
                volume_targets.append((vol, mountpoint, vol_archive))

            db_target: tuple[str, Path] | None = None
            if plan.restore_command:
                _, cname, _ = _locate_database_container(
                    agent.backend.docker, binding, plan.overwrite_database_service, plan.service_sources,
                )
                if cname is None:
                    raise _BackupFailure("restore_database_unavailable", verified_sha256=actual_sha256)
                dump_path = unpacked_dir / "db" / "database.sql"
                db_meta = manifest.get("database_file")
                if not isinstance(db_meta, dict) or not dump_path.is_file():
                    raise _BackupFailure("backup_database_missing", verified_sha256=actual_sha256)
                _, db_sha = _sha256_file(dump_path)
                if db_meta.get("sha256") != db_sha:
                    raise _BackupFailure("backup_digest_mismatch", verified_sha256=actual_sha256)
                db_target = (cname, dump_path)

            # 6. 按序停受影响应用服务，再逐卷/逐库先落盘进度后覆写。
            stopped_containers = _stop_downtime_services(agent.backend.docker, binding, plan)
            for vol, mountpoint, vol_archive in volume_targets:
                if vol not in progress["touched_volumes"]:
                    progress["touched_volumes"].append(vol)
                _update_progress(agent.ledger, job.operation_id, progress)
                _clear_directory_contents(mountpoint)
                _safe_extract_tar(vol_archive, mountpoint)

            if db_target is not None:
                cname, dump_path = db_target
                progress["database_started"] = True
                _update_progress(agent.ledger, job.operation_id, progress)
                _exec_restore_from_file(agent.backend.docker, cname, plan.restore_command, dump_path)
                progress["database_finished"] = True
                _update_progress(agent.ledger, job.operation_id, progress)

            restarted_containers = list(stopped_containers)
            _start_stopped_services(agent.backend.docker, restarted_containers)
            stopped_containers = []

            post_state = _wait_post_restore_ready(agent, binding, restarted_containers)
            post_ready, post_reason = _post_state_ready_for_success(plan, post_state)
            if post_ready:
                final_status = "succeeded"
                partial_overwrite = False
                reason_code = None
            else:
                final_status = "unknown"
                partial_overwrite = bool(progress["touched_volumes"] or progress["database_started"])
                reason_code = post_reason
            result = _save_restore_result(
                agent.ledger,
                job.operation_id,
                make_result(
                    final_status,
                    grant_id=grant.grant_id,
                    verified_sha256=actual_sha256,
                    partial_overwrite=partial_overwrite,
                    touched_volumes=tuple(progress["touched_volumes"]),
                    database_touched=bool(progress["database_started"]),
                    post_database_revision=post_state.database_revision if post_state is not None else None,
                    post_state=post_state,
                    reason_code=reason_code,
                ),
                progress=progress,
            )
        except (_BackupFailure, RemoteError, OSError, tarfile.TarError) as error:
            restarted_on_error: list[str] = []
            if stopped_containers:
                restarted_on_error = list(stopped_containers)
                _start_stopped_services(agent.backend.docker, restarted_on_error)
            touched_any = bool(progress["touched_volumes"] or progress["database_started"])
            if isinstance(error, _BackupFailure):
                reason = error.reason_code
                status = "unknown" if touched_any else error.status
            else:
                reason = str(error) if isinstance(error, RemoteError) else "restore_io_error"
                status = "unknown" if touched_any else "failed"
            post_state = (
                _wait_post_restore_ready(
                    agent,
                    binding,
                    restarted_on_error,
                    timeout_seconds=_RESTORE_FALLBACK_READY_TIMEOUT_SECONDS,
                )
                if touched_any
                else None
            )
            result = _save_restore_result(
                agent.ledger,
                job.operation_id,
                make_result(
                    status,
                    grant_id=grant.grant_id,
                    verified_sha256=actual_sha256,
                    partial_overwrite=touched_any,
                    touched_volumes=tuple(progress["touched_volumes"]),
                    database_touched=bool(progress["database_started"]),
                    post_database_revision=post_state.database_revision if post_state is not None else None,
                    post_state=post_state,
                    reason_code=reason,
                ),
                progress=progress,
            )
        finally:
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)

        agent.channel.report_restore(result)
        return result.status


def reconcile_local(agent, row):
    """进程重启或重连后核对并补报本地未确认的备份/恢复操作，严禁自动二次覆盖。"""
    kind = row["kind"]
    with agent.ledger.locked(row["binding"]):
        fresh = agent.ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (row["id"],)).fetchone()
        if fresh is None:
            raise RemoteError("remote_original_operation_missing")
        if kind == "backup":
            job = RemoteBackupJob.model_validate_json(fresh["payload"])
            result = _reconcile_existing_backup(agent, job, fresh)
            agent.channel.report_backup(result)
            return result
        if kind == "restore":
            job = RemoteRestoreJob.model_validate_json(fresh["payload"])
            result = _reconcile_existing_restore(agent, job, fresh)
            agent.channel.report_restore(result)
            return result
        raise RemoteError("remote_original_operation_binding_invalid")
