"""用临时 OCI 归档核对同机交接。Docker 与下载通道都不连接外部服务。"""

import gzip
import os
import time
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import Mock, patch

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from packages.contracts.releases.build_records import BuildArtifactRecord, build_artifact_record
from tests.contracts.artifact_content import archive, digest, image

archives = import_module("services.remote-agent.archives")
receipts = archives.archive_receipts


def check(base):
    root = base / "artifacts"
    root.mkdir(mode=0o700)
    members = image(compressed=True)
    data = archive(members)
    source = base / "source.tar"
    source.write_bytes(data)
    with ArtifactStore(root) as store:
        artifact = build_artifact_record("backend", store.publish(source))
    with TestCase().assertRaisesRegex(ValueError, "build_artifact_binding_invalid"):
        BuildArtifactRecord.model_validate(artifact.model_dump() | {"storage_id": "oci-" + "0" * 64})
    stored = root / artifact.storage_id
    path = stored / "archive.oci.tar"
    root.chmod(0o500)
    step = Obj(kind="artifact_prepare", step_id="artifact_prepare", input_digest=artifact.archive_digest)
    plan = Obj(steps=[step], step_inputs={step.kind: {"local_tags": {"backend": "local:backend"}}},
        configuration=Obj(resources=Obj(disk_bytes=1024**2)), docker_identity_kind="oci_manifest")
    deployment = Obj(plan=plan, plan_digest=artifact.archive_digest,
                     manifest=Obj(artifacts=[artifact], node_runner_id="builder", archive_store_id="store-east"))
    docker, channel = Mock(), Mock()
    docker.api.return_value = {"Id": artifact.manifest_digest, "Os": "linux", "Architecture": "amd64",
        "RootFS": {"Layers": [digest(gzip.decompress(members[-1][1]))]}}
    channel.download.side_effect = AssertionError("同机交接不得改走下载")

    def prepare(name, *, available=1024**2, seconds=10, archive_store_id="store-east", **kwargs):
        directory = base / name
        directory.mkdir(mode=0o700)
        deployment.operation_id = name
        return archives.prepare(channel, docker, deployment, directory,
            archive_store_id=archive_store_id,
            check_resources=lambda: {"available_bytes": available}, work_deadline=time.monotonic() + seconds, **kwargs)

    def rejected(name, error, **kwargs):
        with TestCase().assertRaises(error):
            prepare(name, node_root=str(root), **kwargs)
        assert not list((base / name).iterdir())

    facts = prepare("first", node_root=str(root))
    assert facts == {"backend": artifact.archive_digest}
    private = base / "first" / (artifact.storage_id + ".tar")
    assert not private.samefile(path) and private.read_bytes() == path.read_bytes() == data
    assert private.stat().st_mode & 0o077 == 0
    docker.command.assert_called_once_with("image", "tag", artifact.manifest_digest, "local:backend", supervised=True)
    receipts.record_completed(deployment, base / "first", facts)
    previous = receipts.completion_record(deployment)
    assert previous["archive_store_id"] == "store-east"
    assert archives.known_rejection(plan, "remote_archive_store_mismatch")
    assert not archives.known_rejection(plan, "remote_archive_space_insufficient")
    for name, store in (("wrong-store", "store-west"), ("no-store", None)):
        with TestCase().assertRaisesRegex(archives.RemoteError, "remote_archive_store_mismatch"):
            prepare(name, node_root=str(root), archive_store_id=store, previous_completion=previous)
        assert not list((base / name).iterdir())
    rejected("space", archives.RemoteError, available=len(data) - 1)
    rejected("late", archives.RemoteError, seconds=-1)
    path.chmod(0o600)
    rejected("writable", archives.RemoteError)
    path.write_bytes(data[:-1] + b"x")
    path.chmod(0o400)
    rejected("corrupt", ArtifactContentError)
    stored.chmod(0o700)
    path.unlink()
    rejected("missing", FileNotFoundError)
    assert prepare("reuse", node_root=str(root), previous_completion=previous) == facts
    deployment.manifest.archive_store_id = "store-west"
    rejected("other-store", FileNotFoundError, archive_store_id="store-west", previous_completion=previous)
    deployment.manifest.archive_store_id = "store-east"
    for name, create in (("symlink", lambda: path.symlink_to(source)), ("fifo", lambda: os.mkfifo(path))):
        create()
        stored.chmod(0o500)
        rejected(name, archives.RemoteError)
        stored.chmod(0o700)
        path.unlink()
    channel.download.assert_not_called()
    with TestCase().assertRaisesRegex(archives.RemoteError, "remote_artifact_store_unavailable"):
        prepare("unconfigured")
    channel.download.assert_not_called()
    deployment.manifest.node_runner_id = None
    deployment.manifest.archive_store_id = None

    # 验收沙箱不读取 Remote Agent 子进程的交接目录。
    channel.download.side_effect = lambda operation, item, output, **kwargs: output.write(data)
    with patch.dict(os.environ, CLOUDHELM_NODE_ARTIFACT_ROOT=str(root)):
        assert prepare("download") == facts
    channel.download.assert_called_once()

    # 即使节点有交接目录，Hub 归档仍按清单下载，不能借用其他归档库的私有副本。
    channel.download.reset_mock()
    assert prepare("hub", node_root=str(root), previous_completion=previous) == facts
    channel.download.assert_called_once()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check(Path(directory))
    print("归档库权限、只读复制、同库复用、损坏与缺失拒绝、Hub 下载检查通过")
