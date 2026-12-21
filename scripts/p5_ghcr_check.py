"""在内存中模拟 GHCR。只使用合成归档和测试身份，不连接网络。"""

import io
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from pydantic import SecretStr, ValidationError

from modules.artifacts.oci_archive import inspect_oci_archive
from modules.delivery.ghcr import (
    GhcrCredential, GhcrError, download_ghcr_image, ghcr_image_from_archive, push_ghcr_image, verify_ghcr_image,
)
from packages.contracts.p1.build_artifacts import ArtifactLimits, OCI_MANIFEST
from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.ghcr import GhcrImage, GhcrUploadApproval
from scripts.p1.check_artifact_content import archive, digest, image


class Response(io.BytesIO):
    def __init__(self, status, data=b"", **headers):
        super().__init__(data)
        self.status = status
        self.getheader = headers.get


def main():
    data = archive(image(compressed=True))
    source = io.BytesIO(data)
    content = inspect_oci_archive(source, ArtifactLimits())
    artifact = build_artifact_record("backend", content)
    scope = dict(project_id="notes", repository="example/notes-backend")
    ref = ghcr_image_from_archive(source, **scope, artifact=artifact, pull_identity="node", max_bytes=len(data))
    ref = GhcrImage.model_validate_json(ref.model_dump_json())
    assert ref.reference == "ghcr.io/example/notes-backend@" + content.manifest.digest
    push = GhcrCredential("publisher", "actor", SecretStr("upload-fixture"), access="push", **scope)
    pull = GhcrCredential("node", "actor", SecretStr("read-fixture"), access="pull", **scope)
    approval = GhcrUploadApproval(image=ref, push_identity=push.identity, approved_for_upload=True)
    check = TestCase()
    for change in (dict(approved_for_upload=False), dict(push_identity="node")):
        with check.assertRaises(ValidationError):
            GhcrUploadApproval(**(approval.model_dump() | change))
    for change in (dict(max_bytes=len(data) - 1), dict(repository="example/notes-backend:latest")):
        with check.assertRaises(ValidationError):
            GhcrImage(**(ref.model_dump() | change))

    copies, calls = {}, []
    base = "/v2/example/notes-backend/"
    manifest = base + "manifests/" + artifact.manifest_digest
    upload = "/v2/example/other/blobs/upload/test"
    commit = base + "blobs/uploads/test"
    download_host = "pkg-containers.githubusercontent.com"

    class Connection:
        def __init__(self, host, timeout):
            self.host = host
            assert timeout > 0

        def request(self, method, path, *, body, headers):
            self.response = respond(self.host, method, path, body, headers)

        def getresponse(self):
            return self.response

        def close(self):
            pass

    def respond(host, method, path, body, headers):
        calls.append(method)
        url = urlsplit(path)
        if host == "pkg-containers.githubusercontent.com":
            assert method == "GET" and "Authorization" not in headers
            return Response(200, copies[url.path])
        assert host == "ghcr.io"
        if url.path == "/token":
            assert headers["Authorization"].startswith("Basic ")
            actions = "pull,push" if publisher else "pull"
            assert parse_qs(url.query)["scope"] == ["repository:example/notes-backend:" + actions]
            return Response(200, b'{"token":"test-session"}')
        assert headers["Authorization"] == "Bearer test-session"
        if method == "GET" and path == manifest:
            assert headers["Accept"] == OCI_MANIFEST
            return Response(200, copies[path]) if path in copies else Response(404)
        if method == "GET":
            assert path in copies
            return Response(307, Location=f"https://{download_host}{path}?signature=fixture")
        assert publisher
        if method == "HEAD":
            return Response(200 if path in copies else 404)
        if method == "POST" and path == base + "blobs/uploads/":
            return Response(202, Location=upload)
        if method == "PATCH" and path == upload:
            copies[upload] = body.read()
            assert len(copies[upload]) == int(headers["Content-Length"])
            assert headers["Content-Range"] == f"0-{len(copies[upload]) - 1}"
            return Response(202, Location="https://ghcr.io" + commit + "?state=fixture")
        if method == "PUT" and url.path == commit:
            value = copies.pop(upload)
            assert parse_qs(url.query) == {"state": ["fixture"], "digest": [digest(value)]}
            copies[base + "blobs/" + digest(value)] = value
            return Response(201)
        assert method == "PUT" and path == manifest and headers["Content-Type"] == OCI_MANIFEST
        assert digest(body) == content.manifest.digest
        copies[manifest] = body
        raise TimeoutError("已写入清单，但测试响应丢失")

    with patch("modules.delivery.ghcr_registry.HTTPSConnection", Connection):
        with check.assertRaisesRegex(GhcrError, "ghcr_artifact_mismatch"):
            push_ghcr_image(approval, push, io.BytesIO(archive(image())))
        for credential in (pull, replace(push, project_id="other"), replace(push, repository="example/other")):
            with check.assertRaisesRegex(GhcrError, "ghcr_credential_mismatch"):
                push_ghcr_image(approval, credential, source)
        with check.assertRaisesRegex(GhcrError, "ghcr_credential_mismatch"):
            verify_ghcr_image(ref, push)
        assert not calls
        publisher = False
        assert verify_ghcr_image(ref, pull) is False
        publisher = True
        with check.assertRaisesRegex(GhcrError, "ghcr_location_rejected"):
            push_ghcr_image(approval, push, source)
        assert calls[-1] == "POST"
        upload = base + "blobs/upload/test"
        with check.assertRaisesRegex(GhcrError, "ghcr_transfer_unknown"):
            push_ghcr_image(approval, push, source)
        calls.clear()
        publisher = False
        assert verify_ghcr_image(ref, pull)
        restored = io.BytesIO()
        download_ghcr_image(ref, pull, restored)
        assert restored.read() == data and set(calls) == {"GET"}
        for path in (manifest, base + "blobs/" + artifact.config_digest, base + "blobs/" + content.layers[0].digest):
            original = copies[path]
            copies[path] = bytes([original[0] ^ 1]) + original[1:]
            with check.assertRaises(GhcrError):
                verify_ghcr_image(ref, pull)
            copies[path] = original
        download_host = "example.invalid"
        with check.assertRaisesRegex(GhcrError, "ghcr_location_rejected"):
            verify_ghcr_image(ref, pull)
    print("GHCR 离线检查通过，覆盖批准范围、推送丢响应、只读查证、原归档还原、内容损坏和下载跳转。")


if __name__ == "__main__":
    main()
