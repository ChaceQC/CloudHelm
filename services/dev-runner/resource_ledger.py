"""One private, synchronous SQLite ledger and start lock per observed Linux host."""

import fcntl
import hashlib
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

from modules.platform_paths import runtime_gid, runtime_uid, state_path
from packages.contracts.p0.resource_contracts import ResourceRequest
from packages.contracts.p1.resource_protocol import (
    STORAGE_BACKEND, ExecutorReceipt, PoolRegistration, RunnerRegistration, match_runner, resource_request_digest,
)
from .resource_limits import process_binding

ROOT = state_path("resources")


def observed_host_id():
    # Registration also requires infrastructure review: this identifies an OS
    # host, and does not prove that two VMs have independent physical budgets.
    value = Path("/etc/machine-id").read_text(encoding="utf-8").strip()
    if len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("resource_host_identity_unavailable")
    return "linux-host-" + hashlib.sha256(value.encode("ascii")).hexdigest()


def _private_directory(path):
    if not path.exists():
        raise ValueError("resource_ledger_missing_reconcile_required")
    for item in (path, *path.parents):
        state = item.lstat()
        if stat.S_ISLNK(state.st_mode) or not stat.S_ISDIR(state.st_mode):
            raise ValueError("resource_ledger_directory_invalid")
        if state.st_mode & 0o022:
            raise ValueError("resource_ledger_parent_writable")
    state = path.stat()
    if (os.geteuid() != 0 and state.st_uid != os.getuid()) or state.st_mode & 0o077:
        raise ValueError("resource_ledger_directory_not_private")


def _file(path, *, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags | (os.O_CREAT | os.O_EXCL if create else 0), 0o600)
    except FileNotFoundError:
        raise ValueError("resource_ledger_missing_reconcile_required") from None
    if create and os.geteuid() == 0:
        parent = path.parent.stat()
        os.fchown(fd, parent.st_uid, parent.st_gid)
    state = os.fstat(fd)
    if (not stat.S_ISREG(state.st_mode) or (os.geteuid() != 0 and state.st_uid != os.getuid())
            or state.st_mode & 0o077 or state.st_nlink != 1):
        os.close(fd)
        raise ValueError("resource_ledger_file_not_private")
    return fd


def _check_registration(pool, runner):
    if (pool.pool.physical_host_id != observed_host_id()
            or runner.physical_host_id != pool.pool.physical_host_id
            or runner.host_resource_pool_id != pool.pool.host_resource_pool_id
            or runner.executor_instance_id not in pool.pool.executor_instance_ids
            or runner.hub_incarnation != pool.hub_incarnation
            or runner.resource_generation != pool.resource_generation):
        raise ValueError("resource_local_host_registration_mismatch")


def initialize_ledger(pool, registrations):
    """Install the whole host once, before any Runner on it can accept work."""
    from .resource_recovery import check_inventory

    runners = {runner.executor_instance_id: runner for runner in registrations}
    if len(runners) != len(registrations) or runners.keys() != set(pool.pool.executor_instance_ids):
        raise ValueError("resource_ledger_full_registration_required")
    for runner in registrations:
        _check_registration(pool, runner)
    if ROOT.exists() and any(ROOT.iterdir()):
        raise ValueError("resource_ledger_existing_state_reconcile_required")
    check_inventory(runners, ())
    if not ROOT.exists():
        ROOT.mkdir(mode=0o700, parents=True)
        if os.geteuid() == 0:
            os.chown(ROOT, runtime_uid(), runtime_gid())
    _private_directory(ROOT)
    directory = ROOT / pool.pool.physical_host_id
    directory.mkdir(mode=0o700)
    if os.geteuid() == 0:
        os.chown(directory, ROOT.stat().st_uid, ROOT.stat().st_gid)
    path = directory / "ledger.sqlite3"
    descriptor = _file(directory / "start.lock", create=True)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        os.close(_file(path, create=True))
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as db:
            db.executescript("""PRAGMA synchronous=FULL;
                BEGIN IMMEDIATE;
                CREATE TABLE configuration (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE allocations
                (reservation_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,
                 request_json TEXT NOT NULL, receipt_json TEXT NOT NULL);""")
            values = {"pool": pool.model_dump_json(), "allocation_count": "0"}
            values.update(("runner:" + key, runner.model_dump_json()) for key, runner in runners.items())
            db.executemany("INSERT INTO configuration VALUES (?, ?)", values.items())
            db.execute("COMMIT")
    finally:
        os.close(descriptor)


class ResourceLedger:
    def __init__(self, pool: PoolRegistration, runner: RunnerRegistration):
        _check_registration(pool, runner)
        self.pool, self.registration = pool, runner
        self._active = ContextVar("resource_ledger_connection", default=None)
        self.directory = ROOT / pool.pool.physical_host_id
        _private_directory(self.directory)
        self.path = self.directory / "ledger.sqlite3"
        self._identity = None
        try:
            with self.locked() as db:
                if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("resource_ledger_corrupt_reconcile_required")
                values = dict(db.execute("SELECT key, value FROM configuration"))
                self.runners = {key[7:]: RunnerRegistration.model_validate_json(value)
                                for key, value in values.items() if key.startswith("runner:")}
                self.retired = {key[8:]: value for key, value in values.items() if key.startswith("retired:")}
                if ("pool" not in values or PoolRegistration.model_validate_json(values["pool"]) != pool
                        or self.runners.keys() != set(pool.pool.executor_instance_ids)
                        or self.runners.get(runner.executor_instance_id) != runner):
                    raise ValueError("resource_local_registration_conflict")
                for registration in self.runners.values():
                    _check_registration(pool, registration)
        except sqlite3.DatabaseError:
            raise ValueError("resource_ledger_corrupt_reconcile_required") from None

    @contextmanager
    def locked(self):
        active = self._active.get()
        if active is not None:
            yield active
            return
        fd = _file(self.directory / "start.lock")
        db = None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            descriptor = _file(self.path)
            state = os.fstat(descriptor)
            os.close(descriptor)
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
            identity = (state.st_dev, state.st_ino, db.execute(
                "SELECT value FROM configuration WHERE key='pool'").fetchone())
            if self._identity is not None and self._identity != identity:
                raise ValueError("resource_ledger_replaced_reconcile_required")
            self._identity = identity
            db.execute("PRAGMA synchronous=FULL")
            # Rows are append-only, including every closed operation. A missing row
            # also invalidates capacity accounting for the other Runners on this host.
            count = db.execute("SELECT value FROM configuration WHERE key='allocation_count'").fetchone()
            if count != (str(db.execute("SELECT count(*) FROM allocations").fetchone()[0]),):
                raise ValueError("resource_ledger_incomplete_reconcile_required")
            token = self._active.set(db)
            try:
                yield db
            finally:
                self._active.reset(token)
        finally:
            if db is not None:
                db.close()
            os.close(fd)

    def records(self, db, reservation_id=None):
        sql = "SELECT reservation_id, operation_id, request_json, receipt_json FROM allocations"
        rows = db.execute(sql) if reservation_id is None else db.execute(sql + " WHERE reservation_id=?", (reservation_id,))
        for key, operation, raw, fact in rows:
            request = ResourceRequest.model_validate_json(raw)
            receipt = ExecutorReceipt.model_validate_json(fact)
            runner = self.runners.get(request.identity.executor_instance_id)
            if (key != request.identity.reservation_id or operation != request.identity.operation_id
                    or runner is None or request.request_digest != resource_request_digest(request)
                    or receipt.identity != request.identity or receipt.request_digest != request.request_digest):
                raise ValueError("resource_ledger_identity_mismatch")
            identity = request.identity
            if (receipt.disk_reclaimed
                    and self.retired.get(str(identity.resource_generation)) == identity.hub_incarnation):
                runner = runner.model_copy(update={"hub_incarnation": identity.hub_incarnation,
                                                   "resource_generation": identity.resource_generation})
            match_runner(runner, request, runner.backend)
            bound = receipt.state not in {"accepted", "closed_unstarted"}
            expected = ("storage-" + runner.storage.storage_id if runner.backend == STORAGE_BACKEND
                        else process_binding(request))
            if receipt.process_binding != (expected if bound else None):
                raise ValueError("resource_ledger_process_binding_mismatch")
            yield request, receipt

    def read(self, db, reservation_id):
        return next(self.records(db, reservation_id), None)

    @staticmethod
    def save(db, request, receipt, *, create=False):
        db.execute("BEGIN IMMEDIATE")
        try:
            if create:
                db.execute("INSERT INTO allocations VALUES (?, ?, ?, ?)", (
                    request.identity.reservation_id, request.identity.operation_id,
                    request.model_dump_json(), receipt.model_dump_json()))
                db.execute("UPDATE configuration SET value=value+1 WHERE key='allocation_count'")
            else:
                db.execute("UPDATE allocations SET receipt_json=? WHERE reservation_id=?",
                           (receipt.model_dump_json(), request.identity.reservation_id))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
