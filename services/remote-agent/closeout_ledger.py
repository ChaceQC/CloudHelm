"""The immutable local closeout SQLite schema, operational tables and fence validation."""

import re


OPERATIONAL_TABLES = (
    "CREATE TABLE restart_operations (id TEXT PRIMARY KEY, binding TEXT NOT NULL, digest TEXT NOT NULL, "
    "step TEXT NOT NULL DEFAULT 'restart_service', request_digest TEXT NOT NULL, grant_id TEXT NOT NULL UNIQUE, "
    "acceptance TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'unknown', result TEXT, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE backup_operations (id TEXT PRIMARY KEY, kind TEXT NOT NULL, backup_id TEXT NOT NULL, "
    "binding TEXT NOT NULL, plan_digest TEXT, request_digest TEXT, grant_id TEXT, acceptance TEXT, "
    "progress_json TEXT, status TEXT NOT NULL, artifact_path TEXT, size_bytes INTEGER, sha256_digest TEXT, "
    "payload TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
)

SCHEMA = (
    "CREATE TABLE closeouts (operation TEXT PRIMARY KEY, fence_digest TEXT NOT NULL, "
    "ledger_facts TEXT NOT NULL, physical_evidence TEXT, receipt TEXT)",
    "CREATE UNIQUE INDEX binding_owner ON operations(binding) "
    "WHERE status NOT IN ('succeeded', 'closed_retained')",
    "CREATE TRIGGER closeout_grant_insert BEFORE INSERT ON grants "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=NEW.operation) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_grant_update BEFORE UPDATE ON grants "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.operation) AND "
    "(NEW.id != OLD.id OR NEW.operation != OLD.operation OR NEW.step != OLD.step OR "
    "NEW.acceptance != OLD.acceptance OR NEW.closed != 1) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_grant_delete BEFORE DELETE ON grants "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.operation) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_step_insert BEFORE INSERT ON steps "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=NEW.operation) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_step_update BEFORE UPDATE ON steps "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.operation) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_step_delete BEFORE DELETE ON steps "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.operation) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_operation_update BEFORE UPDATE ON operations "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.id) AND "
    "(NEW.id != OLD.id OR NEW.binding != OLD.binding OR NEW.digest != OLD.digest OR "
    "NEW.payload != OLD.payload OR NEW.status NOT IN ('active', 'closed_retained') OR "
    "(OLD.status='closed_retained' AND NEW.status != OLD.status) OR "
    "(NEW.status='closed_retained' AND (SELECT receipt FROM closeouts WHERE operation=OLD.id) IS NULL)) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_operation_delete BEFORE DELETE ON operations "
    "WHEN EXISTS (SELECT 1 FROM closeouts WHERE operation=OLD.id) "
    "BEGIN SELECT RAISE(ABORT, 'remote_operation_sealed'); END",
    "CREATE TRIGGER closeout_record_delete BEFORE DELETE ON closeouts "
    "BEGIN SELECT RAISE(ABORT, 'remote_closeout_immutable'); END",
    "CREATE TRIGGER closeout_record_update BEFORE UPDATE ON closeouts "
    "WHEN OLD.receipt IS NOT NULL OR NEW.operation != OLD.operation OR "
    "NEW.fence_digest != OLD.fence_digest OR NEW.ledger_facts != OLD.ledger_facts OR "
    "NEW.receipt IS NULL OR NEW.physical_evidence IS NULL "
    "BEGIN SELECT RAISE(ABORT, 'remote_closeout_immutable'); END",
)


def validate(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != 1:
        raise ValueError("remote_ledger_schema_unsupported")
    for statement in (*OPERATIONAL_TABLES, *SCHEMA):
        words = statement.split()
        if words[:2] == ["CREATE", "TRIGGER"]:
            kind, name = "trigger", words[2]
        elif words[:3] == ["CREATE", "UNIQUE", "INDEX"]:
            kind, name = "index", words[3]
        elif words[:2] == ["CREATE", "TABLE"]:
            kind, name = "table", words[2]
        else:
            continue
        row = db.execute("SELECT sql FROM sqlite_master WHERE type=? AND name=?", (kind, name)).fetchone()
        if row is None or re.sub(r"\s+", " ", row[0]).strip().lower() != statement.lower():
            raise ValueError("remote_ledger_schema_invalid")
    return version
