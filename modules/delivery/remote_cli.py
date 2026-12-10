"""Maintenance CLI for packaging Remote Agents and inspecting registered targets."""

from __future__ import annotations

import argparse
import json

from sqlalchemy import select

from database.connection import create_engine_from_settings
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import delivery_targets
from modules.delivery.remote_packager import build_remote_agent_bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CloudHelm Remote Agent maintenance CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build-bundle", help="Build deterministic standalone remote-agent tar.gz bundle")
    ls_p = sub.add_parser("list-targets", help="List registered delivery targets")
    ls_p.add_argument("--project-id", default=None)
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
        with UnitOfWork(engine) as uow:
            stmt = select(delivery_targets)
            if args.project_id:
                stmt = stmt.where(delivery_targets.c.project_id == args.project_id)
            rows = uow.connection.execute(stmt.order_by(delivery_targets.c.project_id, delivery_targets.c.target_id)).mappings().all()
            print(json.dumps([
                {
                    "project_id": r["project_id"],
                    "target_id": r["target_id"],
                    "installation_id": r["installation_id"],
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
