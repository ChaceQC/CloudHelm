"""Maintenance CLI for packaging Remote Agents and inspecting registered targets."""

from __future__ import annotations

import argparse
import json

from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import delivery_targets, project_build_bindings
from modules.delivery.remote_packager import build_remote_agent_bundle
from modules.delivery.target_build import register_build_binding


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudHelm Remote Agent 维护工具")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build-bundle", help="打包独立运行的 Remote Agent")
    ls_p = sub.add_parser("list-targets", help="查看目标安装、物理宿主和构建绑定")
    ls_p.add_argument("--project-id", default=None)
    bind = sub.add_parser("bind-build", help="登记项目使用的构建 Runner，节点归档还需指定归档库")
    bind.add_argument("--project-id", required=True)
    bind.add_argument("--target-id", required=True)
    bind.add_argument("--installation-id", required=True)
    bind.add_argument("--runner-id", required=True)
    bind.add_argument("--archive-store-id", help="节点归档库 ID。省略时归档到 Hub。")
    args = parser.parse_args(argv)

    if args.command == "build-bundle":
        bundle = build_remote_agent_bundle()
        print(json.dumps({
            "archive_path": str(bundle.archive_path),
            "sha256": bundle.sha256,
            "file_count": bundle.file_count,
            "size_bytes": bundle.size_bytes,
        }, ensure_ascii=False))
        return 0

    engine = create_engine_from_settings(load_database_settings("migrator"), purpose="maintenance")
    try:
        if args.command == "bind-build":
            with UnitOfWork(engine) as uow:
                register_build_binding(uow, args.project_id, target_id=args.target_id,
                    installation_id=args.installation_id, runner_id=args.runner_id, archive_store_id=args.archive_store_id)
            print(json.dumps({"status": "registered"}))
            return 0
        with UnitOfWork(engine) as uow:
            binding = project_build_bindings.c
            stmt = select(delivery_targets, binding.runner_id, binding.archive_store_id).outerjoin(project_build_bindings)
            if args.project_id:
                stmt = stmt.where(delivery_targets.c.project_id == args.project_id)
            rows = uow.connection.execute(stmt.order_by(delivery_targets.c.project_id, delivery_targets.c.target_id)).mappings().all()
            print(json.dumps([
                {
                    "project_id": r["project_id"],
                    "target_id": r["target_id"],
                    "installation_id": r["installation_id"],
                    "physical_host_id": r["physical_host_id"],
                    "platform": r["registration_json"]["platform"],
                    "runner_id": r["runner_id"],
                    "archive_store_id": r["archive_store_id"],
                    "executor_instance": r["registration_json"].get("executor_instance"),
                    "generation": r["registration_json"].get("generation"),
                }
                for r in rows
            ], ensure_ascii=False, indent=2))
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
