"""离线核对并授权 Hub 还原，或在启动后查询本次获批的工作流。"""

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
from modules.identity.cli import SafeArgumentParser
from modules.recovery.recovery import (
    authorize_recovery,
    current_task_inventory,
    inspect_hub,
    reconcile_completion,
    reconcile_handback,
    recovery_status,
)
from modules.recovery.recovery_compare import TargetInventory
from modules.recovery.recovery_evidence import export_inventory, read_inventory
from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA


def _run(args, engine):
    if args.command == "export-inventory":
        with engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return export_inventory(connection, current_task_inventory(connection), freeze_id=args.freeze_id,
                                    manifest_sha256=args.manifest_sha256, destination=args.to)
    evidence = {}
    if args.command in ("inspect", "authorize", "restore-completion", "restore-handback-approval"):
        if args.task_inventory:
            evidence["frozen"] = read_inventory(*args.task_inventory)
        elif args.current_hub_file:
            settings = load_database_settings("migrator", environ={
                "CLOUDHELM_MIGRATOR_DATABASE_URL_FILE": args.current_hub_file,
            })
            current = create_engine_from_settings(settings, purpose="maintenance")
            with ExitStack() as cleanup:
                cleanup.callback(current.dispose)
                connection = cleanup.enter_context(current.begin())
                connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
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
        read_registration_file = import_module("services.dev-runner.resource_cli").read_registration_file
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
            if args.command == "status":
                uow.connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                return recovery_status(uow.connection, client, args.recovery_id)
            if args.command == "restore-completion":
                return reconcile_completion(uow, client, review_digest=args.review_digest, task_id=args.task_id,
                                            git_root=args.git, **evidence)
            if args.command == "restore-handback-approval":
                return reconcile_handback(uow, client, review_digest=args.review_digest,
                                          maintenance_id=args.maintenance_id, **evidence)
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
    status = commands.add_parser("status", help="查询本次还原的授权记录和工作流状态，无需停机")
    status.add_argument("--recovery-id", required=True, help="还原命令返回的 recovery_id")
    export = commands.add_parser("export-inventory", help="从停写后的原库导出任务、完成报告和等待本机确认的交还审批")
    export.add_argument("--to", type=Path, required=True, help="私有目录中的新文件")
    export.add_argument("--freeze-id", required=True, help="最后一次停写的登记编号")
    export.add_argument("--manifest-sha256", required=True, help="要核对的备份清单摘要")
    completion = commands.add_parser("restore-completion", help="补记已合入和验收的任务完成报告，保持隔离")
    completion.add_argument("--task-id", required=True)
    completion.add_argument("--git", type=Path, required=True, help="已还原的 Git 目录")
    completion.add_argument("--review-digest", required=True)
    handback = commands.add_parser("restore-handback-approval", help="补记原交还审批，保留维护锁和隔离状态")
    handback.add_argument("--maintenance-id", required=True)
    handback.add_argument("--review-digest", required=True)
    authorize = commands.add_parser("authorize", help="核对后授权恢复，保留审计记录")
    for command in (inspect, authorize, completion, handback):
        restoring = command in (completion, handback)
        source = command.add_mutually_exclusive_group(required=restoring)
        if not restoring:
            source.add_argument("--current-hub-file", help="同一安装停写后最新库的维护连接文件")
        source.add_argument("--task-inventory", nargs=2, metavar=("FILE", "SHA256"),
                            help="从原机之外取回的停写记录及单独保管的摘要")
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
