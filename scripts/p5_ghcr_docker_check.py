"""用真实 Docker 启动只会等待的合成程序。Registry 与 Hub 均在内存中模拟。"""

import gzip
import io
import json
import os
import subprocess
import tarfile
import time
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from modules.artifacts.oci_archive import inspect_oci_archive
from modules.delivery.ghcr import ghcr_image_from_archive
from packages.contracts.p1.build_artifacts import ArtifactLimits, OCI_CONFIG, OCI_LAYER_GZIP, OCI_MANIFEST
from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.ghcr import GhcrUploadApproval
from scripts.p1.check_artifact_content import archive, descriptor, digest, encoded
from scripts.p5_ghcr_check import Response
from scripts.p5_ghcr_node_check import node, recipe

Docker = import_module("services.remote-agent.docker_io").Docker


def synthetic_images(root, namespace):
    binary = root / "wait"
    subprocess.run(["gcc", "-static", "-s", "-x", "c", "-", "-o", binary], check=True,
                   input=b"#include <unistd.h>\nint main(void){for(;;)pause();}")
    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode="w") as tar:
        entry = tarfile.TarInfo("wait")
        entry.mode, entry.size = 0o755, binary.stat().st_size
        with binary.open("rb") as source:
            tar.addfile(entry, source)
    blob = gzip.compress(layer.getvalue(), mtime=0)
    images = {}
    for role in ("frontend", "backend", "postgres"):
        config = encoded({"architecture": "amd64", "os": "linux",
            "config": {"Cmd": ["/wait"], "Labels": {"cloudhelm.check": namespace + "-" + role}},
            "rootfs": {"type": "layers", "diff_ids": [digest(layer.getvalue())]}})
        manifest = encoded({"schemaVersion": 2, "mediaType": OCI_MANIFEST, "config": descriptor(config, OCI_CONFIG),
                            "layers": [descriptor(blob, OCI_LAYER_GZIP)]})
        index = encoded({"schemaVersion": 2, "manifests": [descriptor(manifest, OCI_MANIFEST)]})
        images[role] = archive([
            ("oci-layout", encoded({"imageLayoutVersion": "1.0.0"}), tarfile.REGTYPE),
            ("index.json", index, tarfile.REGTYPE),
            *(("blobs/sha256/" + digest(data)[7:], data, tarfile.REGTYPE) for data in (manifest, config, blob)),
        ])
    return images


def check(root):
    namespace = "ch-" + uuid4().hex
    docker = Docker(root / "docker")
    info = docker.api("GET", "/info")
    identity = "oci_manifest" if "containerd" in str(info["DriverStatus"]).lower() else "oci_config"
    raw = synthetic_images(root, namespace)
    artifacts = tuple(build_artifact_record(role, inspect_oci_archive(io.BytesIO(data), ArtifactLimits()))
                      for role, data in raw.items())
    backend = artifacts[1]
    scope = dict(project_id="drill-project", repository="example/notes")
    ref = ghcr_image_from_archive(io.BytesIO(raw["backend"]), **scope, artifact=backend,
                                  pull_identity="node", max_bytes=backend.archive_bytes)
    approval = GhcrUploadApproval(image=ref, push_identity="publisher", approved_for_upload=True)
    deployment = recipe(artifacts, approval, identity=identity, namespace=namespace)
    credential = root / "credential"
    credential.touch(mode=0o600)
    credential.write_bytes(encoded(dict(**scope, access="pull", identity="node", username="actor", token="fixture")))
    hub = Mock()
    hub.download.side_effect = lambda operation, item, output, **kw: output.write(raw[item.role])

    def respond(method, path, **kwargs):
        assert method == "GET"
        if path.startswith("/token?"):
            return Response(200, b'{"token":"test-session"}')
        assert path == "/v2/example/notes/manifests/" + backend.manifest_digest or path.startswith("/v2/example/notes/blobs/")
        with tarfile.open(fileobj=io.BytesIO(raw["backend"])) as tar:
            return Response(200, tar.extractfile("blobs/sha256/" + path.split("sha256:")[1]).read())

    directory = root / deployment.operation_id
    directory.mkdir(mode=0o700)
    network = docker.api("POST", "/networks/create", {"Name": namespace + "-application", "Internal": True})
    name = namespace + "-backend"
    update = deployment.plan.step_inputs["service_update"]
    try:
        with (patch.dict(os.environ, CLOUDHELM_GHCR_PULL_CREDENTIAL_FILE=str(credential)),
              patch("modules.delivery.ghcr_registry._request", side_effect=respond) as http):
            facts = node.archives.prepare(hub, docker, deployment, directory,
                check_resources=lambda: {"available_bytes": 2**30}, work_deadline=time.monotonic() + 60)
            assert http.call_count == 4 and [call.args[1].role for call in hub.download.call_args_list] == ["frontend", "postgres"]
            node.archive_receipts.record_completed(deployment, directory, facts)
            assert node.archive_receipts.query_completed(docker, deployment, directory)["status"] == "succeeded"
            assert http.call_count == 4
        node.containers.create_service(docker, SimpleNamespace(parent=""), deployment, "backend", {}, 1)
        running = docker.inspect(name)
        assert running["State"]["Running"] and running["Image"] == update["expected_loaded_image_ids"]["backend"]
        assert running["Config"]["Labels"]["cloudhelm.check"] == name
        print(f"Docker {info['ServerVersion']} 通过 {identity} 核对，运行容器镜像为 {running['Image']}。")
    finally:
        docker.api("DELETE", "/containers/" + name + "?force=1", expected=(204, 404))
        docker.api("DELETE", "/networks/" + network["Id"])
        for tag in update["local_tags"].values():
            docker.api("DELETE", "/images/" + tag, expected=(200, 404))


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check(Path(directory))
