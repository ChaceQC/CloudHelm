"""用两个共享压缩层、镜像身份不同的合成制品检查 OCI 备份与还原。"""

import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory

from modules.artifacts.content_store import ArtifactStore
from packages.contracts.p1.build_artifacts import OCI_CONFIG, OCI_MANIFEST
from tests.contracts.artifact_content import archive, descriptor, digest, encoded, image, rejection
from tests.integration.operations.backup_restore import _run
from scripts.ops.oci_backup import unpack


def main():
    first = image(compressed=True)
    layout, _, (_, manifest, _), (_, config, _), layer = first
    config = encoded(json.loads(config) | {"config": {"Env": ["VARIANT=second"]}})
    manifest = encoded(json.loads(manifest) | {"config": descriptor(config, OCI_CONFIG)})
    index = encoded({"schemaVersion": 2, "manifests": [descriptor(manifest, OCI_MANIFEST)]})
    second = [
        ("blobs/", b"", tarfile.DIRTYPE), ("blobs/sha256/", b"", tarfile.DIRTYPE), layer,
        ("blobs/sha256/" + digest(config)[7:], config, tarfile.REGTYPE),
        ("blobs/sha256/" + digest(manifest)[7:], manifest, tarfile.REGTYPE),
        layout, ("index.json", index, tarfile.REGTYPE),
    ]
    with TemporaryDirectory(dir="/tmp") as temporary:
        root = Path(temporary)
        source, backup, target, damaged = (root / name for name in ("source", "backup", "target", "damaged"))
        source.mkdir(mode=0o700)
        originals = {}
        with ArtifactStore(source) as store:
            for content in (archive(first), archive(second) + bytes(tarfile.BLOCKSIZE)):
                path = root / "image.tar"
                path.write_bytes(content)
                receipt = store.publish(path)
                originals[receipt.storage_id] = content
        point = _run("oci", backup, "--artifacts", source, "--executor-id", "node-01",
                     "--code-ref", "check", "--freeze-id", "stop-01", "--escrow-id", "keys-01")
        assert (point["kind"], point["object_id"]) == ("oci", "node-01")
        assert _run("list", root)["unchecked"] == [{k: v for k, v in point.items() if k != "elapsed_seconds"}]
        checksum = point["manifest_sha256"]
        assert _run("verify", backup, "--digest", checksum)["status"] == "verified"
        expected = {digest(data)[7:]: data for _, data, kind in first + second if kind == tarfile.REGTYPE}
        assert {p.name: p.read_bytes() for p in (backup / "sha256").iterdir()} == expected
        assert _run("restore", backup, "--digest", checksum, "--to", target)["status"] == "isolated"
        assert {p.name for p in target.iterdir()} == originals.keys()
        with ArtifactStore(target) as store:
            assert len({store.query(key).image_id for key in originals}) == 2
            for key, content in originals.items():
                with store.open_archive(key) as raw:
                    assert raw.read() == content
        (backup / "sha256" / digest(layer[1])[7:]).write_bytes(bytes(len(layer[1])))
        _run("restore", backup, "--digest", checksum, "--to", damaged, refusal="备份材料缺失")
        assert not damaged.exists()
        damaged.mkdir(mode=0o700)
        rejection(lambda: unpack(backup, damaged), "artifact_expected_digest_mismatch")
        assert not any(damaged.iterdir())
        print(f"两份 OCI 归档逐字节还原，共保存 {len(expected)} 份成员数据。共享层损坏时清单检查和制品发布均拒绝。")


if __name__ == "__main__":
    main()
