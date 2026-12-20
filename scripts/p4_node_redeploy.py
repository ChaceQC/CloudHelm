"""首次部署中断时，使用仍在线的演练 Hub 和原三版制品，在另一个新环境中重新审批。"""

import argparse
import logging
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch

from database.connection import create_engine_from_settings
from modules.identity.bootstrap import IdentityMaintenance
from scripts.p4_node_release import DeliveryApplication, RemoteApplication, engineering_enqueuer, exercise, remote_app, serve_https
from scripts.p4_permits_fixture import new_session
from scripts.p4_release_backup import ReleaseDatabase
from scripts.p4_release_host import failure
from scripts.p4_sessions_fixture import services


def retry(args, root):
    db = ReleaseDatabase(args.hub, "hub")
    engine = create_engine_from_settings(db.settings("migrator"), purpose="maintenance")
    try:
        actor = new_session(IdentityMaintenance(engine), root / "operator")
        with services(db, actor.session_id) as hub:
            delivery = DeliveryApplication(hub.api.normal, hub.api.control,
                enqueue_deployment=engineering_enqueuer(hub.client, "deployment"))
            versions = [entry.value for entry in reversed(delivery.list_releases(actor, args.project).items)]
            assert len(versions) == 3 and all(item.node_runner_id == "p4-node-builder" for item in versions)
            assert not list((args.hub / "development-storage").glob("*/data/archive/artifacts/*/archive.oci.tar"))
            print("沿用已验证的版本", [item.release_id for item in versions], flush=True)
            remote = remote_app(RemoteApplication(hub.worker.control, artifact_store=None))
            requested = 0

            @remote.middleware("http")
            async def count(request, call_next):
                nonlocal requested
                if request.url.path.startswith("/remote/v1/artifacts/"):
                    requested += 1
                return await call_next(request)

            with serve_https(root / "tls", remote) as address:
                with patch.dict(os.environ, CLOUDHELM_REMOTE_PORT=address[0].rsplit(":", 1)[1],
                                CLOUDHELM_REMOTE_CA_FILE=address[1]):
                    exercise(root / "node", address, actor, delivery, engine, versions,
                             artifacts=args.artifacts, dependencies=os.environ["P4_NODE_TOOLS"] + "/deps")
            assert requested == 0
            print("新环境三版部署完成，目标机归档下载请求为 0，Hub 制品目录未写入镜像。")
    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hub", type=Path)
    parser.add_argument("project")
    parser.add_argument("artifacts")
    args = parser.parse_args()
    if (not __debug__ or not re.fullmatch(r"/home/cloudhelm/p4-release-[a-z0-9_]+", str(args.hub))
            or not re.fullmatch(r"/var/lib/chp4-[0-9a-f]{12}", os.environ["P4_NODE_TOOLS"])
            or not re.fullmatch(r"/var/lib/trial-[0-9a-f]{12}/development-storage/dev-storage-[0-9a-f]{32}/data/archive/artifacts", args.artifacts)):
        parser.error("请启用断言并指定本轮 Hub、临时工具目录和同机归档目录。")
    try:
        with TemporaryDirectory(dir=args.hub) as directory:
            retry(args, Path(directory))
    except Exception as error:
        failure(error)
        raise SystemExit(1) from None
