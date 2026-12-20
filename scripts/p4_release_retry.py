"""上传中断后，用保留的加密归档和停机账本副本继续 P4 桌面与跨机演练。"""

import argparse
from contextlib import closing
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="停机的 p4-release-* 临时目录")
    parser.add_argument("vault", type=Path, help="取回的 hub.age 和 stopped.age 所在目录")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--inventory", required=True)
    parser.add_argument("--node", action="store_true", help="从还原库演练独立节点交付，默认等待原生窗口审批")
    args = parser.parse_args()
    source = args.source.resolve()
    if not __debug__ or os.geteuid() == 0 or source.parent != Path.home() or not source.name.startswith("p4-release-"):
        parser.error("请用本轮普通运行账号，指定主目录内的临时演练实例。")
    assert not (source / "host.sock").exists()
    os.umask(0o077)
    for name in list(os.environ):
        if name.startswith(("PG", "CLOUDHELM_", "DBOS_")):
            del os.environ[name]
    with TemporaryDirectory(prefix="p4-release-", dir=Path.home()) as work:
        root = Path(work)
        os.environ["CLOUDHELM_STATE_ROOT"] = work
        from scripts.p4_backup_drill import _postgres
        from scripts.p4_encrypted_backup import retrieve_backup
        from scripts.p4_release_host import runner
        from scripts.p4_release_recovery import recover
        from modules.workflow.recovery_evidence import read_inventory

        print("从密文重新开始隔离演练", work, flush=True)
        start = datetime.now(UTC)
        identity = source / "identity"
        subprocess.run(["age", "-d", "-i", identity, "-o", root / "stopped.json",
                        args.vault / "stopped.age"], check=True)
        frozen = read_inventory(root / "stopped.json", args.inventory)
        assert frozen.manifest_sha256 == args.manifest
        manifest = retrieve_backup(args.vault / "hub.age", root / "backup", identity, args.manifest)
        assert manifest["object_id"] == frozen.inventory.installation_id
        # 只使用本轮停止后的账本副本。原目录留作故障排查，不启动第二个 Runner。
        disks = source / "development-storage"
        assert not any(disks.glob("dev-storage-*"))
        shutil.copytree(disks, root / "development-storage")
        shutil.copytree(source / "resources", root / "resources")
        path, = (root / "resources").glob("*/ledger.sqlite3")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = dict(db.execute("SELECT key,value FROM configuration"))
        pool = json.loads(rows["pool"])
        assert pool["hub_incarnation"] == frozen.inventory.installation_id and pool["resource_generation"] == 1
        host = runner("resource_host").HostConfiguration(registrations=[
            dict(pool=pool, runner=json.loads(value)) for key, value in rows.items() if key.startswith("runner:")])
        if not args.node:
            (root / "desktop").mkdir()
        with _postgres(root / "restored"):
            recover(root, None, {"manifest_sha256": args.manifest}, {"inventory_sha256": args.inventory},
                    None, start, offline_host=host, node=args.node)
    print("临时还原库、执行器账本副本及演练目录已清理", datetime.now(UTC), flush=True)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    main()
