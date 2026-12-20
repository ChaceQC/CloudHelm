"""在已停止写入的演练制品库旁，单独加密、取回并逐字节核对 OCI 备份。"""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from scripts.p4_backup_drill import _run
from scripts.p4_encrypted_backup import new_identity, retrieve_backup, seal_backup


def check(source, work):
    originals = {item.parent.name: item.stat().st_size for item in source.glob("oci-*/archive.oci.tar")}
    assert originals
    identity, archive = work / "identity", work / "images.age"
    new_identity(identity)
    with TemporaryDirectory(dir=work) as stage:
        backup = Path(stage) / "backup"
        result = _run("oci", backup, "--artifacts", source, "--executor-id", "p4-node-builder",
                      "--code-ref", "p4-node-drill", "--freeze-id", "images-written", "--escrow-id", "temporary")
        digest = result["manifest_sha256"]
        seal_backup(backup, archive, identity)
    started = monotonic()
    retrieved, restored = work / "retrieved", work / "restored"
    retrieve_backup(archive, retrieved, identity, digest)
    status = _run("restore", retrieved, "--digest", digest, "--to", restored)
    assert status["status"] == "isolated" and {item.name for item in restored.iterdir()} == originals.keys()
    for name in originals:
        with (source / name / "archive.oci.tar").open("rb") as before, (restored / name / "archive.oci.tar").open("rb") as after:
            while block := before.read(1024**2):
                assert block == after.read(len(block))
            assert not after.read(1)
    print("已核对镜像数", len(originals), "原字节", sum(originals.values()), "密文字节", archive.stat().st_size,
          "备份秒数", result["backup_seconds"], "取回至核对秒数", round(monotonic() - started, 3), digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("请启用 Python 断言")
    with TemporaryDirectory(dir=args.scratch) as temp:
        check(args.artifacts, Path(temp))
