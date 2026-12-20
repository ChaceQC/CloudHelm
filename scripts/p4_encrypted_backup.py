"""P4-15 加密取回演练。只用本轮的临时身份、备份目录和 PostgreSQL。"""

from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
import time

import psycopg

from packages.contracts.p1.delivery_records import EnvironmentState
from scripts.p4_backup import BackupError, LEDGER, verify_backup
from scripts.p4_backup_drill import RPO_SECONDS, RTO_SECONDS, _postgres, _run, _seed_hub
from scripts.p4_offsite import offsite


def new_identity(path: Path) -> None:
    subprocess.run(["age-keygen", "-o", path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def seal_backup(source: Path, archive: Path, key_file: Path, *, public: bool = False) -> None:
    """把私有备份目录直接送给 age。身份文件或收件人公钥文件放在备份目录外。"""
    with archive.open("xb") as output, subprocess.Popen(
        ["age", "-e", "-R" if public else "-i", key_file],
        stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
    ) as process:
        with tarfile.open(fileobj=process.stdin, mode="w|", bufsize=1024 * 1024) as package:
            package.add(source, arcname=".")
    if process.returncode:
        raise BackupError("age 加密失败。")


def _backup_member(member, destination):
    if not (member.isdir() or member.isfile()):
        raise BackupError("备份只能包含目录和普通文件。")
    # 标准过滤器检查路径，但默认会改动权限。验清单前还需保留备份时的读写权限。
    return tarfile.data_filter(member, destination).replace(mode=member.mode & 0o777)


def retrieve_backup(archive: Path, target: Path, identity: Path, digest: str) -> dict:
    """先由 age 完整解密到临时文件，通过清单检查后才交出取回的目录。"""
    with TemporaryFile(dir=target.parent) as plain, TemporaryDirectory(dir=target.parent) as staging:
        result = subprocess.run(["age", "-d", "-i", identity, archive], stdout=plain, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise BackupError("age 解密失败。")
        plain.seek(0)
        with tarfile.open(fileobj=plain, mode="r|", bufsize=1024 * 1024) as package:
            package.extractall(staging, filter=_backup_member)
        manifest = verify_backup(Path(staging), digest)
        target.mkdir(mode=0o700)
        Path(staging).rename(target)
        return manifest


def _capture(root, vault, keys, code):
    _seed_hub()
    os.environ["PGUSER"] = "postgres"
    with psycopg.connect(dbname="postgres", autocommit=True) as admin:
        admin.execute("CREATE DATABASE project")
    with psycopg.connect(dbname="project") as db:
        db.execute("CREATE TABLE orders (id integer PRIMARY KEY)")
        db.execute("INSERT INTO orders VALUES (1), (2)")
    uploads, records = root / "uploads", root / "records"
    uploads.mkdir()
    records.mkdir()
    (uploads / "one.txt").write_text("订单一", encoding="utf-8")
    (records / "maintenance.txt").write_text("等待交还", encoding="utf-8")
    ledger = import_module("services.remote-agent.ledger").Ledger(root / "remote", "drill", initialize=True)
    with closing(ledger):
        state = EnvironmentState(environment_revision=2)
        ledger.db.execute("INSERT INTO environments VALUES ('orders', ?)", (state.model_dump_json(),))

    sources = {
        "project": ["--project-id", "orders", "--database", "project", "--data", uploads],
        "ledger": ["--executor-id", "drill", "--ledger", root / "remote" / "ledger.sqlite3", "--records", records],
    }
    backups = {}
    for kind, arguments in sources.items():
        identity, archive = keys / kind, vault / f"{kind}.tar.age"
        new_identity(identity)
        # 每份备份单独生成和销毁，外部只留下密文、独立身份文件和进程内的清单摘要。
        with TemporaryDirectory(dir=root) as temporary:
            source = Path(temporary) / kind
            backup = _run(kind, source, *arguments, "--code-ref", code, "--freeze-id", kind + "-stop",
                          "--escrow-id", kind + "-local")
            started = time.monotonic()
            seal_backup(source, archive, identity)
            backup.update(seal_seconds=round(time.monotonic() - started, 3), archive_bytes=archive.stat().st_size)
            backups[kind] = backup
    with psycopg.connect(dbname="hub") as db:
        db.execute("INSERT INTO cloudhelm.users(user_id, display_name) VALUES ('after', '备份后新增')")
    with psycopg.connect(dbname="project") as db:
        db.execute("INSERT INTO orders VALUES (3)")
    return backups


def _hub_state(source):
    with psycopg.connect(host=str(source), dbname="hub") as db:
        return db.execute("""
            SELECT installation_id, mode,
                   (SELECT display_name FROM cloudhelm.users WHERE user_id = 'after'),
                   (SELECT status FROM dbos.workflow_status WHERE workflow_uuid = 'drill')
            FROM cloudhelm.runtime_baseline
        """).fetchone()


def _check_project(directory, source, before):
    assert (directory / "data" / "one.txt").read_text("utf-8") == "订单一"
    with psycopg.connect(dbname="recovered_orders") as db:
        assert db.execute("SELECT id FROM orders ORDER BY id").fetchall() == [(1,), (2,)]
        db.execute("INSERT INTO orders VALUES (4)")
    with psycopg.connect(dbname="recovered_orders") as db:
        assert db.execute("SELECT id FROM orders ORDER BY id").fetchall() == [(1,), (2,), (4,)]
    with psycopg.connect(host=str(source), dbname="project") as db:
        assert db.execute("SELECT id FROM orders ORDER BY id").fetchall() == [(2,), (3,)]
    assert _hub_state(source) == before


def _check_ledger(directory):
    assert not (directory / "ledger.sqlite3").exists()
    with closing(sqlite3.connect((directory / LEDGER).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("SELECT installation FROM lineage").fetchall() == [("drill",)]
        state, = db.execute("SELECT value FROM environments WHERE binding='orders'").fetchone()
        assert EnvironmentState.model_validate_json(state).environment_revision == 2
    assert (directory / "records" / "maintenance.txt").read_text("utf-8") == "等待交还"


def _recover(restore, vault, keys, backups, source, before, failure):
    for kind, backup in backups.items():
        retrieved, target = restore / kind, restore / f"isolated-{kind}"
        digest = backup["manifest_sha256"]
        started = time.monotonic()
        manifest = retrieve_backup(vault / f"{kind}.tar.age", retrieved, keys / kind, digest)
        elapsed = time.monotonic() - started
        assert (manifest["kind"], manifest["object_id"]) == (kind, backup["object_id"])
        database = ["--database", "recovered_orders"] if kind == "project" else []
        result = _run("restore", retrieved, "--digest", digest, "--to", target, *database)
        if kind == "project":
            assert result["status"] == "isolated"
            _check_project(target, source, before)
        else:
            assert result["status"] == "review_only"
            _check_ledger(target)
        age = (failure - datetime.fromisoformat(backup["captured_at"])).total_seconds()
        duration = (datetime.now(UTC) - failure).total_seconds()
        backup.update(status=result["status"], retrieve_seconds=round(elapsed, 3),
                      restore_seconds=result["elapsed_seconds"], age_seconds=round(age, 3),
                      recovery_seconds=round(duration, 3),
                      within_target=0 <= age <= RPO_SECONDS and 0 <= duration <= RTO_SECONDS)


def _check_refusals(restore, vault, keys, backups):
    for kind, missing, other in (("project", "data/one.txt", "ledger"), ("ledger", "records/maintenance.txt", "project")):
        # 使用正确身份重新加密残缺的副本，核对清单能否发现加密前就已丢失的文件。
        (restore / kind / missing).unlink()
        incomplete = vault / f"{kind}-incomplete.tar.age"
        seal_backup(restore / kind, incomplete, keys / kind)
        archive = vault / f"{kind}.tar.age"
        for package, identity, reason in (
            (archive, keys / other, "age 解密失败"),
            (archive, keys / "missing", "age 解密失败"),
            (incomplete, keys / kind, "备份材料缺失"),
        ):
            destination = restore / "rejected"
            try:
                retrieve_backup(package, destination, identity, backups[kind]["manifest_sha256"])
            except BackupError as error:
                assert reason in str(error) and not destination.exists()
            else:
                raise AssertionError("身份或备份材料不符时仍交出了取回目录。")


def main():
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    started = time.monotonic()
    code = subprocess.check_output(["git", "rev-parse", "HEAD"], encoding="utf-8").strip()
    with (
        TemporaryDirectory(prefix="p4-original-", dir="/tmp") as local,
        TemporaryDirectory(prefix="p4-encrypted-", dir="/tmp") as encrypted,
        TemporaryDirectory(prefix="p4-identities-", dir="/tmp") as identities,
        TemporaryDirectory(prefix="p4-retrieved-", dir="/tmp") as retrieved,
    ):
        root, vault, keys, restore = map(Path, (local, encrypted, identities, retrieved))
        source = root / "source"
        with _postgres(source):
            backups = _capture(root, vault, keys, code)
            before = _hub_state(source)
            assert before[1:] == ("ready", "备份后新增", "ENQUEUED")
            with offsite(vault) as fetch:
                failure = datetime.now(UTC)
                with psycopg.connect(dbname="project") as db:
                    db.execute("DELETE FROM orders WHERE id = 1")
                for name in ("uploads", "records", "remote"):
                    shutil.rmtree(root / name)
                fetch()
                with _postgres(restore / "target"):
                    _recover(restore, vault, keys, backups, source, before, failure)
        _check_refusals(restore, vault, keys, backups)
    print(json.dumps({"code_ref": code, "failure": failure.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
                      "report": backups, "elapsed_seconds": round(time.monotonic() - started, 3)}, ensure_ascii=False))
    if not all(row["within_target"] for row in backups.values()):
        raise SystemExit("演练超过预设的 RPO 或 RTO，请查看各项计时。")


if __name__ == "__main__":
    main()
