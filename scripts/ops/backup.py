"""CloudHelm 离线备份与隔离还原。用法见 docs/development/backup.md。"""

import argparse
from contextlib import closing
from datetime import UTC, datetime
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import tomllib

MANIFEST = "manifest.json"
LEDGER = "ledger.review.sqlite3"
ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "pyproject.toml"
REMOTE_VERSION = ROOT / "remote-version.json"
KINDS = ("hub", "project", "ledger", "oci")


class BackupError(RuntimeError):
    """只对外报告操作类别，驱动异常和命令输出可能带有连接信息。"""


class _OperationalFailure(RuntimeError):
    def __init__(self, error_type: str):
        super().__init__(error_type)
        self.error_type = error_type


def _cloudhelm_version() -> str:
    if PROJECT.is_file():
        return str(tomllib.loads(PROJECT.read_text("utf-8"))["project"]["version"])
    if REMOTE_VERSION.is_file():
        data = json.loads(REMOTE_VERSION.read_text("utf-8"))
        version = data.get("version")
        if isinstance(version, str) and version:
            return version
    raise BackupError("缺少版本清单，无法确定当前 CloudHelm 版本。")


def _load_oci_ops():
    try:
        oci_mod = import_module("scripts.ops.oci_backup")
        artifact_err = import_module("modules.common.errors").ArtifactContentError
    except ModuleNotFoundError:
        raise BackupError("当前独立运行包仅支持 ledger 备份与核验，OCI 备份请在完整环境执行。") from None
    return oci_mod, artifact_err


def _load_postgres_ops():
    try:
        pg_mod = import_module("scripts.ops.backup_postgres")
        psycopg_mod = import_module("psycopg")
        sa_err = import_module("sqlalchemy.exc").SQLAlchemyError
        readiness_err = import_module("database.readiness").DatabaseNotReady
        artifact_err = import_module("modules.common.errors").ArtifactContentError
    except ModuleNotFoundError:
        raise BackupError("当前独立运行包仅支持 ledger 备份与核验，数据库备份还原请在 Hub 环境执行。") from None
    return pg_mod, psycopg_mod, sa_err, readiness_err, artifact_err


def _oci_pack(artifacts: Path, root: Path, storage_ids):
    oci_mod, artifact_err = _load_oci_ops()
    try:
        oci_mod.pack(artifacts, root, storage_ids)
    except artifact_err as error:
        raise BackupError(f"请检查 OCI 制品和制品库权限（{error.code}）。") from None


def _oci_unpack(backup: Path, destination: Path):
    oci_mod, artifact_err = _load_oci_ops()
    try:
        oci_mod.unpack(backup, destination)
    except artifact_err as error:
        raise BackupError(f"请检查 OCI 制品和制品库权限（{error.code}）。") from None


def _dump_database(database: str, hub: bool, destination: Path) -> dict:
    pg_mod, psycopg_mod, sa_err, readiness_err, artifact_err = _load_postgres_ops()
    try:
        return pg_mod.dump_database(database, hub, destination)
    except pg_mod.BackupError as error:
        raise BackupError(str(error)) from None
    except artifact_err as error:
        raise BackupError(f"请检查 OCI 制品和制品库权限（{error.code}）。") from None
    except psycopg_mod.errors.DuplicateDatabase:
        raise FileExistsError() from None
    except (readiness_err, psycopg_mod.Error, sa_err) as error:
        raise _OperationalFailure(type(error).__name__) from None


def _restore_database(database: str, manifest: dict, backup: Path, files: Path, digest: str) -> str | None:
    pg_mod, psycopg_mod, sa_err, readiness_err, artifact_err = _load_postgres_ops()
    try:
        return pg_mod.restore_database(database, manifest, backup, files, digest)
    except pg_mod.BackupError as error:
        raise BackupError(str(error)) from None
    except artifact_err as error:
        raise BackupError(f"请检查 OCI 制品和制品库权限（{error.code}）。") from None
    except psycopg_mod.errors.DuplicateDatabase:
        raise FileExistsError() from None
    except (readiness_err, psycopg_mod.Error, sa_err) as error:
        raise _OperationalFailure(type(error).__name__) from None


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _inventory(root):
    entries = {}
    pending = list(root.iterdir())
    while pending:
        path = pending.pop()
        info = path.lstat()
        key = str(path.relative_to(root))
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
            entries[key] = {"directory": True, "mode": stat.S_IMODE(info.st_mode)}
        elif stat.S_ISREG(info.st_mode):
            if key != MANIFEST:
                entries[key] = {"bytes": info.st_size, "mode": stat.S_IMODE(info.st_mode), "sha256": _sha256(path)}
        else:
            raise BackupError("备份包含符号链接或特殊文件。")
    return entries


def _check_source(directory, names):
    for name in names:
        path = Path(directory, name)
        if (path.is_symlink() or not (path.is_file() or path.is_dir())
                or name in {"PG_VERSION", "pg_wal", ".pgpass", ".ssh", "secrets", "model_secret_key",
                            "bootstrap_password", "id_rsa", "id_ed25519"}
                or name.startswith(".env") or name.endswith((".key", ".pem", ".token", "_database_url"))):
            raise BackupError("请单独保存密钥，并排除 PostgreSQL 数据目录、符号链接和特殊文件。")
    return ()


def _ledger_details(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise BackupError("SQLite 账本完整性检查失败。")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if {"lineage", "operations", "grants", "steps", "environments"} <= tables:
            kind = "remote"
        elif {"configuration", "allocations"} <= tables:
            kind = "runner"
        else:
            raise BackupError("无法识别执行器账本。")
        return {"type": kind, "user_version": db.execute("PRAGMA user_version").fetchone()[0],
                "tables": sorted(tables)}


def _new_directory(path, sources):
    if any(path.resolve().is_relative_to(source.resolve()) for source in sources):
        raise BackupError("输出目录不能放在输入目录中。")
    path.mkdir(mode=0o700)
    if path.stat().st_mode & 0o077:
        raise BackupError("请使用 Linux 私有目录。")


def create_backup(args):
    started = time.monotonic()
    root = args.backup
    sources = {key: getattr(args, key) for key in ("git", "artifacts", "data", "records")
               if getattr(args, key, None)}
    _new_directory(root, sources.values())
    metadata = {
        "format": 1, "kind": args.command, "freeze_id": args.freeze_id, "escrow_id": args.escrow_id,
        "code_ref": args.code_ref, "cloudhelm_version": _cloudhelm_version(),
        "started_at": datetime.now(UTC).isoformat(),
    }
    if args.command == "oci":
        metadata["captured_at"] = datetime.now(UTC).isoformat()
        metadata["object_id"] = args.executor_id
        _oci_pack(args.artifacts, root, args.storage_ids)
    else:
        for name, source in sources.items():
            _check_source(source.parent, [source.name])
            shutil.copytree(source, root / name, ignore=_check_source)
    if args.command == "ledger":
        _check_source(args.ledger.parent, [args.ledger.name])
        with closing(sqlite3.connect(args.ledger.as_uri() + "?mode=ro", uri=True)) as source, \
                closing(sqlite3.connect(root / LEDGER)) as target:
            metadata["captured_at"] = datetime.now(UTC).isoformat()
            source.backup(target)
        metadata["ledger"] = _ledger_details(root / LEDGER)
        metadata["sqlite_version"] = sqlite3.sqlite_version
        metadata["object_id"] = args.executor_id
    elif args.command in ("hub", "project"):
        pg = _dump_database(args.database, args.command == "hub", root)
        metadata["postgresql"] = pg
        metadata["captured_at"] = pg["captured_at"]
        metadata["object_id"] = pg["hub"]["installation_id"] if args.command == "hub" else args.project_id
    metadata["files"] = _inventory(root)
    metadata["finished_at"] = datetime.now(UTC).isoformat()
    metadata["backup_seconds"] = round(time.monotonic() - started, 3)
    (root / MANIFEST).write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return _summary(root)


def _summary(root):
    path = root / MANIFEST
    data = json.loads(path.read_text("utf-8"))
    return {"directory": root.name, "manifest_sha256": _sha256(path),
            **{key: data[key] for key in ("kind", "object_id", "captured_at", "backup_seconds")}}


def verify_backup(root, digest):
    path = root / MANIFEST
    if path.is_symlink() or not path.is_file() or _sha256(path) != digest:
        raise BackupError("备份清单缺失或与单独保管的摘要不符。")
    manifest = json.loads(path.read_text("utf-8"))
    if manifest["format"] != 1 or manifest["kind"] not in KINDS:
        raise BackupError("不支持的备份格式。")
    if manifest["files"] != _inventory(root):
        raise BackupError("备份材料缺失、被改动或包含多余文件。")
    if manifest["kind"] == "ledger":
        if _ledger_details(root / LEDGER) != manifest["ledger"]:
            raise BackupError("执行器账本结构与清单不符。")
    elif manifest["kind"] in ("hub", "project"):
        subprocess.run(["pg_restore", "--list", root / "database.dump"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return manifest


def restore_backup(args, manifest):
    kind = manifest["kind"]
    if bool(args.database) != (kind in ("hub", "project")):
        raise BackupError("Hub 和项目还原需指定新库名，账本和 OCI 还原不使用数据库参数。")
    if kind == "hub" and _cloudhelm_version() != manifest["cloudhelm_version"]:
        raise BackupError("请使用与备份匹配的 CloudHelm 版本。")
    _new_directory(args.to, [args.backup])
    if kind == "oci":
        _oci_unpack(args.backup, args.to)
        return {"status": "isolated"}
    for path in args.backup.iterdir():
        if path.is_dir():
            shutil.copytree(path, args.to / path.name)
    if kind == "ledger":
        shutil.copy2(args.backup / LEDGER, args.to / LEDGER)
    expected = {k: v for k, v in manifest["files"].items() if k != "database.dump"}
    if _inventory(args.to) != expected:
        raise BackupError("还原文件与清单不符，请继续隔离。")
    if kind == "ledger":
        return {"status": "review_only"}
    recovery_id = _restore_database(args.database, manifest, args.backup, args.to, args.digest)
    if kind == "hub":
        return {"status": "recovery_required", "recovery_id": recovery_id}
    return {"status": "isolated"}


def _arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in (*KINDS, "list", "verify", "restore"):
        sub = commands.add_parser(command)
        sub.add_argument("backup", type=Path)
        if command in KINDS:
            for name in ("freeze-id", "code-ref", "escrow-id"):
                sub.add_argument("--" + name, required=True)
        if command in ("hub", "project", "restore"):
            sub.add_argument("--database", required=command != "restore")
        if command == "hub":
            sub.add_argument("--git", type=Path, required=True)
            sub.add_argument("--artifacts", type=Path, help="迁移期间将整个制品库一并保存，默认只备份制品索引")
        if command == "oci":
            sub.add_argument("--artifacts", type=Path, required=True, help="已停写的节点制品库")
            sub.add_argument("--storage-ids", nargs="+", action="extend", metavar="STORAGE_ID",
                             help="只备份已按项目核对的归档 ID，省略时备份整个制品库")
        if command == "project":
            sub.add_argument("--project-id", required=True)
            sub.add_argument("--data", type=Path, required=True)
        if command in ("ledger", "oci"):
            sub.add_argument("--executor-id", required=True)
        if command == "ledger":
            sub.add_argument("--ledger", type=Path, required=True)
            sub.add_argument("--records", type=Path)
        if command in ("verify", "restore"):
            sub.add_argument("--digest", required=True)
        if command == "restore":
            sub.add_argument("--to", type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.absolute())
        elif name == "database" and value is not None:
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,62}", value):
                raise BackupError("只接受数据库名称，请通过 libpq 配置连接。")
        elif name.endswith("_id") or name == "code_ref":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", value):
                raise BackupError("请输入简短的登记编号或版本标识。")
    if args.command == "ledger" and args.records and args.ledger.resolve().is_relative_to(args.records.resolve()):
        raise BackupError("请将维护记录放在单独的目录，避免同时复制运行中的 SQLite 文件。")
    return args


def main():
    os.umask(0o077)
    started = time.monotonic()
    try:
        args = _arguments()
        if args.command == "list":
            result = {"unchecked": [_summary(p.parent) for p in sorted(args.backup.glob("*/" + MANIFEST))]}
        elif args.command in {"verify", "restore"}:
            manifest = verify_backup(args.backup, args.digest)
            result = {"status": "verified"} if args.command == "verify" else restore_backup(args, manifest)
            result.update(_summary(args.backup))
        else:
            result = create_backup(args)
        print(json.dumps({**result, "elapsed_seconds": round(time.monotonic() - started, 3)}, ensure_ascii=False))
        return 0
    except BackupError as error:
        reason = str(error)
    except FileExistsError:
        reason = "目录或数据库已存在，拒绝覆盖。"
    except _OperationalFailure as error:
        reason = f"备份或还原失败，请核对权限、版本、输入和隔离库。错误类型 {error.error_type}"
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.CalledProcessError) as error:
        reason = f"备份或还原失败，请核对权限、版本、输入和隔离库。错误类型 {type(error).__name__}"
    print(reason, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
