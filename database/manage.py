"""数据库初始化、增量升级与状态查询命令行入口，凭据不进入参数或输出。"""

import argparse
import json
import sys
from dataclasses import asdict

from sqlalchemy import inspect, select

from database.connection import create_engine_from_settings
from database.maintenance import (
    MaintenanceError,
    initialize_database,
    migration_history,
    upgrade_database,
)
from database.metadata import BUSINESS_SCHEMA
from database.readiness import (
    BASELINE_CORE_COLUMNS,
    DatabaseNotReady,
    assert_schema_ready,
    require_maintenance_role,
)
from database.settings import DatabaseConfigurationError, DatabaseSettings, load_database_settings
from database.tables import BUSINESS_REVISION, schema_migration_history
from database.uow import DatabaseFailure, UnitOfWork


def _status(settings: DatabaseSettings) -> dict[str, object]:
    engine = create_engine_from_settings(settings, purpose="maintenance")
    try:
        with UnitOfWork(engine) as uow:
            require_maintenance_role(uow.connection)
            inspector = inspect(uow.connection)
            if not inspector.has_table("runtime_baseline", schema=BUSINESS_SCHEMA):
                return {"status": "not_initialized"}
            row = uow.connection.execute(select(*BASELINE_CORE_COLUMNS)).mappings().one_or_none()
            if row is None:
                return {"status": "unknown", "reason": "installation_provenance_missing"}
            if row["mode"] == "ready":
                try:
                    return {"status": "ready", **asdict(assert_schema_ready(uow.connection))}
                except DatabaseNotReady as failure:
                    if str(failure) == "database_upgrade_required":
                        return {
                            "status": "upgrade_required",
                            "installation_id": row["installation_id"],
                            "current_revision": row["business_revision"],
                            "target_revision": BUSINESS_REVISION,
                        }
                    raise
            result: dict[str, object] = {
                "status": row["mode"],
                "installation_id": row["installation_id"],
                "initialization_operation_id": row["initialization_operation_id"],
            }
            if row["mode"] == "upgrading":
                result["current_revision"] = row["business_revision"]
                result["target_revision"] = BUSINESS_REVISION
                if inspector.has_table("schema_migration_history", schema=BUSINESS_SCHEMA):
                    latest = uow.connection.execute(
                        select(schema_migration_history.c.operation_id).order_by(
                            schema_migration_history.c.started_at.desc(),
                            schema_migration_history.c.migration_id.desc(),
                        ).limit(1)
                    ).scalar_one_or_none()
                    if latest is not None:
                        result["upgrade_operation_id"] = latest
            return result
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="CloudHelm 数据库维护工具")
    parser.add_argument("action", choices=("initialize", "upgrade", "status", "history"))
    parser.add_argument("--operation-id", help="用于幂等或断点续跑的稳定操作标识")
    parser.add_argument("--target-revision", help="可选的目标迁移版本，默认升至最新版本")
    args = parser.parse_args()
    try:
        settings = load_database_settings("migrator")
        if args.action == "initialize":
            baseline = initialize_database(settings, operation_id=args.operation_id)
            result: dict[str, object] = {"status": "ready", **asdict(baseline)}
        elif args.action == "upgrade":
            baseline = upgrade_database(
                settings, operation_id=args.operation_id, target_revision=args.target_revision
            )
            result = {"status": "ready", **asdict(baseline)}
        elif args.action == "history":
            result = {
                "status": "ok",
                "target_revision": BUSINESS_REVISION,
                "history": migration_history(settings),
            }
        else:
            result = _status(settings)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (MaintenanceError, DatabaseNotReady, DatabaseConfigurationError, DatabaseFailure) as failure:
        print(json.dumps({"status": "rejected", "reason": str(failure)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception:
        print('{"status":"rejected","reason":"maintenance_unavailable"}', file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
