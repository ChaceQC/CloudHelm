"""节点侧在线加密备份与摘要核对还原执行器。"""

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
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from modules.collaboration.errors import TaskBoundaryError
from modules.secret_box import open_envelope, seal_envelope
from packages.contracts.maintenance.backups import (
    BackupArtifactEntry,
    RemoteBackupJob,
    RemoteBackupResult,
    RemoteRestoreJob,
    RemoteRestoreResult,
)
from . import containers
from .ledger import RemoteError, private_directory

_BACKUP_MAGIC = b"CHBK1"
_TAG_PREFIX = b"cloudhelm-backup-v1|"
_KEK_DOMAIN = b"cloudhelm-node-backup-kek-v1"
_CHUNK_BYTES = 1024 * 1024
_MAX_BACKUP_BYTES = 4 * 1024**3
_MIN_FREE_BYTES = 64 * 1024 * 1024
_EXEC_TIMEOUT_SECONDS = 600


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


def _check_free_space(target_dir: Path, resources, plan) -> int:
    available = shutil.disk_usage(target_dir).free
    if resources is not None and plan is not None and hasattr(resources, "verify"):
        try:
            verified = resources.verify(plan.configuration.resources)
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


def _detect_database_container(docker, namespace: str, *, requested_service: str | None, plan) -> tuple[str | None, str | None, dict | None]:
    if requested_service:
        cname = f"{namespace}-{requested_service}"
        try:
            info = docker.inspect(cname)
        except RemoteError:
            raise _BackupFailure("backup_database_unavailable") from None
        return requested_service, cname, info

    if plan is not None:
        role = containers.database_service(plan)
        if role:
            cname = f"{namespace}-{role}"
            try:
                info = docker.inspect(cname)
                return role, cname, info
            except RemoteError:
                raise _BackupFailure("backup_database_unavailable") from None

    filters = quote(json.dumps({"label": [f"cloudhelm.namespace={namespace}"]}))
    try:
        items = docker.api("GET", "/containers/json?all=1&filters=" + filters) or []
    except RemoteError:
        return None, None, None
    for item in items:
        labels = item.get("Labels") or {}
        if role := labels.get("cloudhelm.database"):
            cname = f"{namespace}-{role}"
            return role, cname, docker.inspect(cname)
    for item in items:
        if item.get("State") != "running":
            continue
        names = [n.removeprefix("/") for n in (item.get("Names") or ())]
        if not names:
            continue
        cname = names[0]
        try:
            info = docker.inspect(cname)
        except RemoteError:
            continue
        env = _container_env(info)
        if any(k in env for k in ("POSTGRES_USER", "POSTGRES_DB", "MYSQL_DATABASE", "MARIADB_DATABASE")):
            role = (info.get("Config") or {}).get("Labels", {}).get("cloudhelm.service") or cname.removeprefix(namespace + "-")
            return role, cname, info
    return None, None, None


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
    # 真实 Docker 实例走流式管道落盘以支持大库转储；测试替身走 docker.command。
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
        for current, dirs, files in os.walk(root, followlinks=False):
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


def _save_restore_result(ledger, operation_id: str, result: RemoteRestoreResult) -> RemoteRestoreResult:
    now = datetime.now(UTC).isoformat()
    with ledger.transaction():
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


def execute_backup(ledger, docker, resources, job: RemoteBackupJob, *, plan=None) -> RemoteBackupResult:
    """在节点受保护目录中执行数据库逻辑转储与命名卷归档，加密落盘并写入 backup_operations 账本。"""
    binding_id = _safe_segment(job.binding.binding_id)
    backup_id = _safe_segment(job.backup_id)

    def make_result(status: str, **kwargs) -> RemoteBackupResult:
        return RemoteBackupResult(
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            executor_instance=job.executor_instance,
            generation=job.generation,
            status=status,
            observed_at=datetime.now(UTC),
            **kwargs,
        )

    with ledger.locked(binding_id):
        existing = ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
        if existing is not None:
            if existing["kind"] != "backup" or existing["payload"] != job.model_dump_json():
                raise RemoteError("remote_original_operation_binding_invalid")
            if existing["result"]:
                return RemoteBackupResult.model_validate_json(existing["result"])
            return make_result("unknown", reason_code="backup_execution_unconfirmed")

        now_dt = datetime.now(UTC)
        if now_dt >= job.expires_at:
            return make_result("failed", reason_code="backup_job_expired")

        now_iso = now_dt.isoformat()
        try:
            with ledger.transaction():
                ledger.db.execute(
                    "INSERT INTO backup_operations("
                    "id, kind, backup_id, binding, status, payload, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?)",
                    (
                        job.operation_id,
                        "backup",
                        job.backup_id,
                        binding_id,
                        "running",
                        job.model_dump_json(),
                        now_iso,
                        now_iso,
                    ),
                )
        except sqlite3.IntegrityError as error:
            code = "remote_maintenance_active" if "remote_maintenance_active" in str(error) else "backup_ledger_conflict"
            return make_result("failed", reason_code=code)

        staging_dir: Path | None = None
        try:
            backups_root = private_directory(ledger.directory / "backups")
            binding_dir = private_directory(backups_root / binding_id)
            backup_dir = private_directory(binding_dir / backup_id)
            available = _check_free_space(backup_dir, resources, plan)
            kek = _load_or_create_backup_key(ledger.directory)

            staging_dir = private_directory(backup_dir / f".stage-{secrets.token_hex(6)}")
            entries: list[BackupArtifactEntry] = []
            manifest: dict[str, object] = {
                "backup_id": job.backup_id,
                "operation_id": job.operation_id,
                "binding_id": binding_id,
                "namespace": job.binding.namespace,
                "release_id": job.release_id,
                "database_revision": job.database_revision,
                "database_file": None,
                "volumes": {},
            }

            if job.include_database:
                role, cname, info = _detect_database_container(
                    docker,
                    job.binding.namespace,
                    requested_service=job.service,
                    plan=plan,
                )
                dump_cmd: tuple[str, ...] | None = job.dump_command or None
                if dump_cmd is None and info is not None:
                    dump_cmd = _default_dump_command(_container_env(info))
                if dump_cmd is not None:
                    if cname is None:
                        raise _BackupFailure("backup_database_unavailable")
                    db_dir = private_directory(staging_dir / "db")
                    dump_path = db_dir / "database.sql"
                    _exec_dump_to_file(
                        docker,
                        cname,
                        dump_cmd,
                        dump_path,
                        min(available // 2, _MAX_BACKUP_BYTES),
                    )
                    size, digest = _sha256_file(dump_path)
                    entry_name = f"{role or 'database'}.sql"
                    entries.append(
                        BackupArtifactEntry(
                            kind="database_dump",
                            name=entry_name,
                            size_bytes=size,
                            sha256=digest,
                        )
                    )
                    manifest["database_file"] = {"path": "db/database.sql", "sha256": digest, "size_bytes": size}
                elif job.service is not None:
                    raise _BackupFailure("backup_database_unavailable")

            if job.include_volumes and job.volumes:
                vol_dir = private_directory(staging_dir / "volumes")
                vol_map: dict[str, dict[str, object]] = {}
                for vol in job.volumes:
                    mountpoint = _resolve_volume_mountpoint(docker, job.binding, vol)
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
            result = make_result(
                "succeeded",
                size_bytes=final_size,
                sha256_digest=final_sha256,
                encrypted=True,
                entries=tuple(entries),
            )
            return _save_backup_result(ledger, job.operation_id, result, artifact_path=encrypted_path)
        except _BackupFailure as failure:
            return _save_backup_result(
                ledger,
                job.operation_id,
                make_result(failure.status, reason_code=failure.reason_code),
            )
        except (RemoteError, OSError, tarfile.TarError) as error:
            reason = str(error) if isinstance(error, RemoteError) else "backup_io_error"
            return _save_backup_result(ledger, job.operation_id, make_result("failed", reason_code=reason))
        finally:
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)


def execute_restore(ledger, docker, resources, job: RemoteRestoreJob, *, plan=None) -> RemoteRestoreResult:
    """严格核对本地加密备份 SHA-256 后解密还原命名卷与数据库，写入 backup_operations 账本。"""
    binding_id = _safe_segment(job.binding.binding_id)
    backup_id = _safe_segment(job.backup_id)

    def make_result(status: str, *, verified_sha256: str | None = None, reason_code: str | None = None) -> RemoteRestoreResult:
        return RemoteRestoreResult(
            restore_id=job.restore_id,
            backup_id=job.backup_id,
            operation_id=job.operation_id,
            executor_instance=job.executor_instance,
            generation=job.generation,
            status=status,
            observed_at=datetime.now(UTC),
            verified_sha256=verified_sha256,
            reason_code=reason_code,
        )

    with ledger.locked(binding_id):
        existing = ledger.db.execute("SELECT * FROM backup_operations WHERE id=?", (job.operation_id,)).fetchone()
        if existing is not None:
            if existing["kind"] != "restore" or existing["payload"] != job.model_dump_json():
                raise RemoteError("remote_original_operation_binding_invalid")
            if existing["result"]:
                return RemoteRestoreResult.model_validate_json(existing["result"])
            return make_result("unknown", reason_code="restore_execution_unconfirmed")

        now_dt = datetime.now(UTC)
        if now_dt >= job.expires_at:
            return make_result("failed", reason_code="restore_job_expired")

        now_iso = now_dt.isoformat()
        try:
            with ledger.transaction():
                ledger.db.execute(
                    "INSERT INTO backup_operations("
                    "id, kind, backup_id, binding, status, payload, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?)",
                    (
                        job.operation_id,
                        "restore",
                        job.backup_id,
                        binding_id,
                        "running",
                        job.model_dump_json(),
                        now_iso,
                        now_iso,
                    ),
                )
        except sqlite3.IntegrityError as error:
            code = "remote_maintenance_active" if "remote_maintenance_active" in str(error) else "restore_ledger_conflict"
            return make_result("failed", reason_code=code)

        staging_dir: Path | None = None
        verified_sha256: str | None = None
        try:
            backups_root = (ledger.directory / "backups").resolve(strict=False)
            backup_dir = backups_root / binding_id / backup_id
            encrypted_path = backup_dir / "backup.enc"
            if encrypted_path.is_symlink() or not encrypted_path.is_file():
                raise _BackupFailure("backup_artifact_missing")
            if not encrypted_path.resolve(strict=True).is_relative_to(backups_root):
                raise _BackupFailure("backup_path_invalid")

            _, actual_sha256 = _sha256_file(encrypted_path)
            if not hmac.compare_digest(actual_sha256, job.expected_sha256):
                raise _BackupFailure("backup_digest_mismatch", verified_sha256=actual_sha256)
            verified_sha256 = actual_sha256

            _check_free_space(backup_dir, resources, plan)
            kek = _load_or_create_backup_key(ledger.directory)
            staging_dir = private_directory(backup_dir / f".restore-{secrets.token_hex(6)}")
            decrypted_bundle = staging_dir / "bundle.tar.gz"
            _decrypt_file(encrypted_path, decrypted_bundle, kek=kek, binding_id=binding_id, backup_id=backup_id)

            unpacked_dir = private_directory(staging_dir / "unpacked")
            _safe_extract_tar(decrypted_bundle, unpacked_dir)

            manifest_path = unpacked_dir / "manifest.json"
            if not manifest_path.is_file():
                raise _BackupFailure("backup_manifest_missing", verified_sha256=verified_sha256)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except ValueError:
                raise _BackupFailure("backup_manifest_invalid", verified_sha256=verified_sha256) from None
            if (
                not isinstance(manifest, dict)
                or manifest.get("backup_id") != job.backup_id
                or manifest.get("binding_id") != binding_id
            ):
                raise _BackupFailure("backup_manifest_mismatch", verified_sha256=verified_sha256)

            volumes_meta = manifest.get("volumes") if isinstance(manifest.get("volumes"), dict) else {}
            for vol in job.volumes:
                mountpoint = _resolve_volume_mountpoint(docker, job.binding, vol)
                vol_entry = volumes_meta.get(vol)
                vol_archive = unpacked_dir / "volumes" / f"{vol}.tar.gz"
                if not isinstance(vol_entry, dict) or not vol_archive.is_file():
                    raise _BackupFailure("backup_volume_missing", verified_sha256=verified_sha256)
                _, vol_sha = _sha256_file(vol_archive)
                if vol_entry.get("sha256") != vol_sha:
                    raise _BackupFailure("backup_digest_mismatch", verified_sha256=verified_sha256)
                _clear_directory_contents(mountpoint)
                _safe_extract_tar(vol_archive, mountpoint)

            if job.restore_command:
                _, cname, _ = _detect_database_container(
                    docker,
                    job.binding.namespace,
                    requested_service=job.service,
                    plan=plan,
                )
                if cname is None:
                    raise _BackupFailure("restore_database_unavailable", verified_sha256=verified_sha256)
                dump_path = unpacked_dir / "db" / "database.sql"
                db_meta = manifest.get("database_file")
                if not isinstance(db_meta, dict) or not dump_path.is_file():
                    raise _BackupFailure("backup_database_missing", verified_sha256=verified_sha256)
                _, db_sha = _sha256_file(dump_path)
                if db_meta.get("sha256") != db_sha:
                    raise _BackupFailure("backup_digest_mismatch", verified_sha256=verified_sha256)
                _exec_restore_from_file(docker, cname, job.restore_command, dump_path)

            return _save_restore_result(
                ledger,
                job.operation_id,
                make_result("succeeded", verified_sha256=verified_sha256),
            )
        except _BackupFailure as failure:
            return _save_restore_result(
                ledger,
                job.operation_id,
                make_result(
                    failure.status,
                    verified_sha256=failure.verified_sha256 or verified_sha256,
                    reason_code=failure.reason_code,
                ),
            )
        except (RemoteError, OSError, tarfile.TarError) as error:
            reason = str(error) if isinstance(error, RemoteError) else "restore_io_error"
            return _save_restore_result(
                ledger,
                job.operation_id,
                make_result("failed", verified_sha256=verified_sha256, reason_code=reason),
            )
        finally:
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)
