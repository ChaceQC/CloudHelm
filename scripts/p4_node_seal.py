"""P4-15 在目标机备份项目镜像，并在新安装中按原 Release 核对归档。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from modules.artifacts.content_store import ArtifactStore
from packages.contracts.p1.build_records import BuildArtifactRecord, build_artifact_record
from scripts.p4_backup_drill import _run
from scripts.p4_encrypted_backup import retrieve_backup, seal_backup


def seal_file(source: Path, archive: Path, recipient: bytes) -> None:
    """直接加密业务快照，解密后保留文件原文。"""
    with archive.open("xb") as output:
        subprocess.run(["age", "-e", "-R", "-", source], input=recipient, stdout=output,
                       stderr=subprocess.DEVNULL, check=True)


def restore(work, archives, digest, expected):
    with TemporaryDirectory(dir=work) as stage:
        retrieved = Path(stage) / "backup"
        manifest = retrieve_backup(work / "images.age", retrieved, work.with_suffix(".identity"), digest)
        assert manifest["kind"] == "oci" and manifest["object_id"] == "p4-node-builder"
        status = _run("restore", retrieved, "--digest", digest, "--to", archives)
        assert status["status"] == "isolated"
    checked = {}
    with ArtifactStore(archives) as store:
        for record in expected:
            item = BuildArtifactRecord.model_validate(record)
            if item.storage_id not in checked:
                checked[item.storage_id] = store.query(item.storage_id)
            assert build_artifact_record(item.role, checked[item.storage_id]) == item, "release_artifact_mismatch"
    assert {p.name for p in archives.iterdir()} == checked.keys()
    return dict(archives=len(checked), archive_bytes=sum(item.archive_bytes for item in checked.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("save", "restore"))
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("reference", help="备份时传代码提交，恢复时传单独登记的清单摘要")
    args = parser.parse_args()
    if not __debug__:
        parser.error("请启用 Python 断言")
    os.umask(0o077)
    if args.action == "restore":
        print(json.dumps(restore(args.work, args.artifacts, args.reference, json.load(sys.stdin))))
        return
    with TemporaryDirectory(dir=args.work) as stage:
        backup = Path(stage) / "backup"
        result = _run("oci", backup, "--artifacts", args.artifacts, "--executor-id", "p4-node-builder",
                      "--code-ref", args.reference, "--freeze-id", "images-written", "--escrow-id", "p4-node",
                      "--storage-ids", *json.load(sys.stdin))
        archive = args.work / "images.age"
        seal_backup(backup, archive, args.work / "recipient", public=True)
        result["encrypted_bytes"] = archive.stat().st_size
    print(json.dumps(result))


if __name__ == "__main__":
    main()
