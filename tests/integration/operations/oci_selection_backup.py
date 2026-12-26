"""在同一制品库中备份选定的 OCI 归档，检查清单、成员范围和缺件处理。"""

from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory

from modules.artifacts.content_store import ArtifactStore
from tests.contracts.artifact_content import archive, digest, image
from tests.integration.operations.backup_restore import _run


def main():
    with TemporaryDirectory(dir="/tmp") as temporary:
        root = Path(temporary)
        source, backup, target = root / "source", root / "backup", root / "target"
        source.mkdir(mode=0o700)
        members = image(compressed=True)
        original = archive(members)
        selected = {}
        with ArtifactStore(source) as store:
            path = root / "image.tar"
            for content in (original, original + bytes(tarfile.BLOCKSIZE)):
                path.write_bytes(content)
                selected[store.publish(path).storage_id] = content
            path.write_bytes(archive(image()))
            other = store.publish(path)
            assert other.storage_id not in selected
        options = ("--artifacts", source, "--executor-id", "node-01", "--code-ref", "check",
                   "--freeze-id", "stop-01", "--escrow-id", "keys-01", "--storage-ids")
        first, second = selected
        point = _run("oci", backup, *options, first, second, "--storage-ids", first)
        assert {p.name for p in (backup / "archives").iterdir()} == {f"{key}.json" for key in selected}
        assert {p.name for p in (backup / "sha256").iterdir()} == {digest(data)[7:] for _, data, _ in members}
        _run("restore", backup, "--digest", point["manifest_sha256"], "--to", target)
        assert {p.name: (p / "archive.oci.tar").read_bytes() for p in target.iterdir()} == selected
        _run("oci", root / "missing", *options, *selected, "oci-" + "f" * 64, refusal="artifact_not_found")
        assert not (root / "missing" / "manifest.json").exists()
        print("只还原了所选的两份归档。重复 ID 和共享成员已去重，另一份归档的专有成员未写入，缺件时拒绝备份。")


if __name__ == "__main__":
    main()
