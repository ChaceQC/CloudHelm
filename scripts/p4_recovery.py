"""停掉 API 和 Worker 后，核对还原库或检查旧版是否还有工作在执行。"""

import json
import logging
import sys
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path

from dbos import DBOSClient, DBOSPortableJSONSerializer

from database.connection import create_engine_from_settings
from database.readiness import DatabaseNotReady
from database.settings import DatabaseConfigurationError, load_database_settings
from database.uow import DatabaseFailure, UnitOfWork
from modules.execution.cli import read_registration_file
from modules.identity.cli import SafeArgumentParser
from modules.workflow.recovery import authorize_recovery, current_task_inventory, inspect_hub
from modules.workflow.recovery_compare import TargetInventory
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA


def _run(args, engine):
    evidence = {}
    if args.command != "check-switch":
        if args.current_hub_file:
            settings = load_database_settings("migrator", environ={
                "CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": args.current_hub_file,
            })
            current = create_engine_from_settings(settings, purpose="maintenance")
            with ExitStack() as cleanup:
                cleanup.callback(current.dispose)
                connection = cleanup.enter_context(current.begin())
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                evidence["current_tasks"] = current_task_inventory(connection)
        try:
            evidence["target_inventories"] = [
                TargetInventory.model_validate_json(path.read_text(encoding="utf-8")) for path in args.target_inventory
            ]
        except (OSError, ValueError):
            raise DatabaseNotReady("recovery_target_inventory_invalid") from None
    registrations = []
    if args.command == "authorize" and args.registration_file:
        config = import_module("services.dev-runner.resource_host").HostConfiguration
        for path in args.registration_file:
            try:
                registrations.append(read_registration_file(path, config))
            except (ValueError, OSError):
                raise DatabaseNotReady("recovery_runner_registration_invalid") from None
    client = DBOSClient(
        system_database_engine=engine, dbos_system_schema=DBOS_SCHEMA, application_name=APPLICATION_NAME,
        serializer=DBOSPortableJSONSerializer(), use_listen_notify=False, retry_connection_errors=False,
        observability_query_timeout_sec=5,
    )
    try:
        with UnitOfWork(engine) as uow:
            if args.command == "authorize":
                return authorize_recovery(
                    uow.connection, client, review_digest=args.review_digest, workflows=args.allow_workflow,
                    targets=args.verified_target, registrations=registrations, **evidence,
                )
            report = inspect_hub(uow.connection, client, switching=args.command == "check-switch", **evidence)
            return {"status": "blocked" if report["blockers"] else "reviewed", **report}
    finally:
        client.destroy()


def main():
    parser = SafeArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="查看还原范围、待核对项目和本次核对摘要")
    commands.add_parser("check-switch", help="在旧版停机后核对未完成工作，不修改数据库")
    authorize = commands.add_parser("authorize", help="核对后授权恢复，保留审计记录")
    for command in (inspect, authorize):
        command.add_argument("--current-hub-file", help="同一安装停写后最新库的维护连接文件")
        command.add_argument("--target-inventory", type=Path, action="append", default=[],
                             help="本次还原在目标机生成的现场盘点文件，每台安装一份")
    authorize.add_argument("--review-digest", required=True, help="本次 inspect 输出的 review_digest")
    authorize.add_argument("--allow-workflow", action="append", default=[], help="允许恢复的工作流 ID，逐个指定")
    authorize.add_argument("--verified-target", action="append", default=[], help="逐个确认已核对现场的远端安装 ID")
    authorize.add_argument("--registration-file", action="append", default=[], help="每台 Runner 宿主换绑后的登记文件")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    engine = None
    try:
        if sys.platform != "linux":
            raise DatabaseNotReady("maintenance_linux_required")
        engine = create_engine_from_settings(load_database_settings("migrator"), purpose="maintenance")
        result = _run(args, engine)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] == "blocked")
    except (DatabaseNotReady, DatabaseConfigurationError, DatabaseFailure) as failure:
        print(json.dumps({"status": "rejected", "reason": str(failure)}), file=sys.stderr)
    except Exception:
        print('{"status":"rejected","reason":"recovery_unavailable"}', file=sys.stderr)
    finally:
        if engine is not None:
            engine.dispose()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
