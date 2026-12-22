"""Dynamic linear Alembic migration runner with one transaction and original identity."""

import hashlib
import json
from importlib.metadata import version
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, Table, create_engine, func, inspect, select, text
from sqlalchemy.pool import NullPool
from psycopg import sql

POSTCHECKS = ("schema_integrity", "data_integrity", "application_probe")


def _rows(connection, *, reference_only: bool):
    digest, count = hashlib.sha256(), 0
    if reference_only:
        for row in connection.execute(text("SELECT id,title,body,created_at,updated_at FROM public.notes ORDER BY id")).yield_per(256):
            count += 1
            if count > 100000:
                raise ValueError("migration_data_scope_unsupported")
            digest.update(json.dumps(list(row), default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        return count, digest.hexdigest()
    schema = inspect(connection)
    tables = sorted(t for t in schema.get_table_names(schema="public") if t != "alembic_version")
    for table in tables:
        relation = Table(table, MetaData(), schema="public")
        n = connection.scalar(select(func.count()).select_from(relation))
        count += n
        digest.update(f"{table}:{n}|".encode("utf-8"))
    return count, digest.hexdigest()


def postchecks(connection, baseline, *, verify_unchanged_data, target_head: str, reference_only: bool):
    schema = inspect(connection)
    if reference_only:
        columns = schema.get_columns("notes", schema="public")
        expected = {"id", "title", "body", "created_at", "updated_at"}
        if {item["name"] for item in columns} != expected or any(item["nullable"] for item in columns):
            raise ValueError("migration_schema_columns_invalid")
        types = {item["name"]: item["type"] for item in columns}
        indexes = {item["name"]: item["column_names"] for item in schema.get_indexes("notes", schema="public")
                   if not item["unique"]}
        if (str(types["id"]) != "INTEGER" or getattr(types["title"], "length", None) != 120
                or getattr(types["body"], "length", None) != 4000
                or not all(getattr(types[key], "timezone", False) for key in ("created_at", "updated_at"))
                or schema.get_pk_constraint("notes", schema="public")["constrained_columns"] != ["id"]
                or indexes.get("ix_notes_updated_at") != ["updated_at"]
                or (target_head == "0003_notes_title" and indexes.get("ix_notes_title") not in (["title"], ["title", "id"]))):
            raise ValueError("migration_schema_constraints_invalid")
    else:
        tables = set(schema.get_table_names(schema="public"))
        if "alembic_version" not in tables:
            raise ValueError("migration_schema_constraints_invalid")
    # 原操作复查时仍须能完整读取数据。提交后应用可能已写入新数据。
    observed_data = _rows(connection, reference_only=reference_only)
    if verify_unchanged_data and observed_data != baseline:
        raise ValueError("migration_data_changed")
    # Fixed read-only application query, independent of a running new backend.
    connection.execute(text("SET LOCAL ROLE reference_app"))
    if tuple(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars()) != (target_head,):
        raise ValueError("migration_application_revision_unreadable")
    if reference_only:
        connection.execute(text("SELECT id,title,body,created_at,updated_at FROM public.notes ORDER BY updated_at DESC,id DESC LIMIT 1")).all()
    connection.execute(text("RESET ROLE"))
    return POSTCHECKS


def _upgrade(connection, context, directory, chain, start):
    sources = []
    for revision in chain:
        path = directory / Path(revision["path"]).name
        raw = path.read_bytes()
        if revision["digest"] != "sha256:" + hashlib.sha256(raw).hexdigest():
            raise ValueError("migration_script_digest_invalid")
        sources.append((path, raw))
    with Operations.context(context):
        for revision, (path, raw) in zip(chain[start:], sources[start:], strict=True):
            namespace = {"__file__": str(path), "__name__": "cloudhelm_revision"}
            # Execute only pending scripts, using the same bytes that were verified above.
            exec(compile(raw, str(path), "exec"), namespace)
            if (namespace.get("revision") != revision["revision"]
                    or namespace["down_revision"] != revision["down_revision"]
                    or namespace.get("branch_labels") is not None or namespace.get("depends_on") is not None):
                raise ValueError("migration_declaration_changed")
            namespace["upgrade"]()
            if revision["down_revision"] is None:
                connection.execute(text("INSERT INTO public.alembic_version(version_num) VALUES (:revision)"), revision)
            else:
                changed = connection.execute(text("UPDATE public.alembic_version SET version_num = :revision "
                    "WHERE version_num = :down_revision"), revision)
                if changed.rowcount != 1:
                    raise ValueError("migration_start_revision_changed")


def _lock(connection, database_id):
    key = int.from_bytes(hashlib.sha256(("cloudhelm:migration-lock:v1\0" + database_id).encode("utf-8")).digest()[:8], "big", signed=True)
    if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
        raise ValueError("migration_lock_busy")


def _existing(connection, request):
    present = connection.scalar(text("SELECT to_regclass('cloudhelm_delivery.operations')"))
    if present is None:
        return None
    installation = connection.scalar(text("SELECT installation_id FROM cloudhelm_delivery.installation "
        "WHERE database_instance_id=:database_instance_id AND database_name=current_database()"), request)
    if installation != request["installation_id"]:
        raise ValueError("migration_database_lineage_invalid")
    row = connection.execute(text("SELECT operation_id,input_digest,target_revision,baseline_count,baseline_digest "
        "FROM cloudhelm_delivery.operations WHERE operation_id=:operation_id"), request).mappings().one_or_none()
    if row is not None and (row["input_digest"] != request["input_digest"]
            or row["target_revision"] != request["target_database_revision"]):
        raise ValueError("migration_original_identity_conflict")
    return row


def _original_result(connection, request, row):
    """A missing row never means not_started; only the original success can settle."""
    target_head = request["target_database_revision"]
    if row is None:
        return {"status": "unknown"}
    heads = tuple(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars())
    if heads != (target_head,):
        return {"status": "unknown"}
    checks = postchecks(
        connection, (row["baseline_count"], row["baseline_digest"]),
        verify_unchanged_data=False, target_head=target_head, reference_only=request["reference_schema"],
    )
    return {"status": "succeeded", "operation_id": row["operation_id"], "input_digest": row["input_digest"],
            "database_revision": target_head, "postchecks": checks}


def _grant_app_privileges(connection) -> None:
    connection.execute(text("GRANT USAGE ON SCHEMA public TO reference_app"))
    connection.execute(text("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO reference_app"))
    connection.execute(text("REVOKE INSERT,UPDATE,DELETE ON public.alembic_version FROM reference_app"))
    connection.execute(text("GRANT SELECT ON public.alembic_version TO reference_app"))
    connection.execute(text("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO reference_app"))


def _initialize(connection, request):
    # Existing data requires independent restore/compatibility evidence, not an implicit upgrade.
    if inspect(connection).get_table_names(schema="public"):
        raise ValueError("migration_existing_data_restore_evidence_required")
    connection.execute(text("CREATE SCHEMA cloudhelm_delivery"))
    connection.execute(text("REVOKE ALL ON SCHEMA cloudhelm_delivery FROM PUBLIC"))
    connection.execute(text("CREATE TABLE cloudhelm_delivery.installation(installation_id TEXT PRIMARY KEY, "
        "database_instance_id TEXT NOT NULL, database_name TEXT NOT NULL)"))
    connection.execute(text("INSERT INTO cloudhelm_delivery.installation VALUES "
        "(:installation_id, :database_instance_id, current_database())"), request)
    connection.execute(text("CREATE TABLE cloudhelm_delivery.operations(operation_id TEXT PRIMARY KEY, "
        "input_digest TEXT NOT NULL,target_revision TEXT NOT NULL,baseline_count BIGINT NOT NULL,baseline_digest TEXT NOT NULL)"))
    connection.execute(text("CREATE TABLE public.alembic_version(version_num VARCHAR(32) PRIMARY KEY)"))


def run(connection, request, directory):
    if request["query_only"]:
        connection.execute(text("SET TRANSACTION READ ONLY"))
    if version("alembic") != "1.20.0":
        raise ValueError("migration_alembic_version_unsupported")
    pg_num = int(connection.scalar(text("SHOW server_version_num")))
    if not 160013 <= pg_num < 170000:
        raise ValueError("migration_postgres_version_unsupported")
    connection.execute(text("SET LOCAL log_statement='none'"))
    connection.execute(text("SET LOCAL log_min_error_statement='panic'"))
    connection.execute(text("SET LOCAL log_parameter_max_length=0"))
    connection.execute(text("SET LOCAL log_parameter_max_length_on_error=0"))
    connection.execute(text("SET LOCAL lock_timeout='5s'"))
    connection.execute(text("SET LOCAL statement_timeout='300s'"))
    _lock(connection, request["database_instance_id"])
    existing = _existing(connection, request)
    if existing is not None or request["query_only"]:
        return _original_result(connection, request, existing)
    chain, target_head = request["migration_chain"], request["target_database_revision"]
    revisions = [item["revision"] for item in chain]
    if not revisions or revisions[-1] != target_head:
        raise ValueError("migration_unreviewed_scripts")
    context = MigrationContext.configure(connection, opts={"transactional_ddl": True, "version_table_schema": "public"})
    expected = request["expected_revision"]
    installed = connection.scalar(text("SELECT to_regclass('cloudhelm_delivery.operations')")) is not None
    ref_only = request["reference_schema"]
    if installed:
        if expected not in revisions or context.get_current_heads() != (expected,):
            raise ValueError("migration_start_revision_changed")
        start, baseline = revisions.index(expected) + 1, _rows(connection, reference_only=ref_only)
    else:
        if expected is not None:
            raise ValueError("migration_start_revision_changed")
        start, baseline = 0, (0, hashlib.sha256().hexdigest())

    try:
        with connection.begin_nested():
            if not installed:
                _initialize(connection, request)
            _upgrade(connection, context, directory, chain, start)
            if not installed:
                statement = sql.SQL("CREATE ROLE reference_app LOGIN PASSWORD {}").format(sql.Literal(request["application_password"]))
                connection.connection.driver_connection.execute(statement)
            if start < len(chain):
                _grant_app_privileges(connection)
            checks = postchecks(connection, baseline, verify_unchanged_data=start == len(chain) or ref_only,
                target_head=target_head, reference_only=ref_only)
            _record_success(connection, request, baseline, target_head)
    except Exception:
        # 仅本次执行亲历的事务失败可确认。仍持有迁移锁，在保存点回滚后核对原库。
        if _existing(connection, request) is not None:
            return {"status": "unknown"}
        if installed:
            if context.get_current_heads() != (expected,) or _rows(connection, reference_only=ref_only) != baseline:
                return {"status": "unknown"}
        elif inspect(connection).get_table_names(schema="public"):
            return {"status": "unknown"}
        return {"status": "failed_known", "operation_id": request["operation_id"],
                "input_digest": request["input_digest"], "database_revision": expected}
    return {"status": "succeeded", "operation_id": request["operation_id"], "input_digest": request["input_digest"],
            "database_revision": target_head, "postchecks": checks}


def _record_success(connection, request, baseline, target_head: str):
    connection.execute(text("INSERT INTO cloudhelm_delivery.operations VALUES "
        "(:operation_id,:input_digest,:head,:count,:digest)"), request | {"head": target_head, "count": baseline[0], "digest": baseline[1]})


def execute(database_url, request, *, directory=Path("/app/migrations/versions")):
    """No driver error, SQL parameter or URL is returned to the control channel."""
    engine = create_engine(database_url, poolclass=NullPool, hide_parameters=True, echo=False)
    try:
        with engine.begin() as connection:
            result = run(connection, request, directory)
        return result
    except Exception:
        return {"status": "unknown"}
    finally:
        engine.dispose()
