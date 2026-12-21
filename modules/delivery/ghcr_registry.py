"""GHCR 的 OCI Distribution v2 请求。只向 ghcr.io 发送认证信息。"""

import base64
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPSConnection
from typing import BinaryIO, Literal
from urllib.parse import urlencode, urljoin, urlsplit

from pydantic import SecretStr

from packages.contracts.p1.build_artifacts import OCI_MANIFEST, OciDescriptor
from packages.contracts.p1.ghcr import GhcrImage


class GhcrError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class GhcrCredential:
    """由作业或节点从私有配置提供，禁止从待部署的计划反推凭据或授权范围。"""

    identity: str
    username: str
    token: SecretStr = field(repr=False)
    project_id: str
    repository: str
    access: Literal["pull", "push"]


@contextmanager
def _request(method, path, *, headers, body=None, host="ghcr.io"):
    # 不记录目标 URL。上传会话和 GitHub 下载链接都可能带临时签名。
    connection = HTTPSConnection(host, timeout=30)
    try:
        connection.request(method, path, body=body, headers=headers)
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise GhcrError("ghcr_access_denied")
            if response.status == 429:
                raise GhcrError("ghcr_rate_limited")
            if response.status >= 500:
                raise GhcrError("ghcr_transfer_unknown")
            yield response
    except (OSError, HTTPException, ValueError):
        raise GhcrError("ghcr_transfer_unknown") from None
    finally:
        connection.close()


def _location(response, *, host, prefix):
    location = urlsplit(urljoin("https://ghcr.io/", response.getheader("Location", "")))
    if (location.scheme != "https" or location.netloc != host or not location.path.startswith(prefix)
            or location.fragment or ".." in location.path.split("/")):
        raise GhcrError("ghcr_location_rejected")
    return location.path + (("?" + location.query) if location.query else "")


class Registry:
    def __init__(self, image: GhcrImage, credential: GhcrCredential, *, push_identity: str | None = None):
        access = "push" if push_identity else "pull"
        if (credential.project_id != image.project_id or credential.repository != image.repository
                or credential.identity != (push_identity or image.pull_identity) or credential.access != access
                or not re.fullmatch(r"[A-Za-z0-9._-]+(?:\[bot\])?", credential.username)
                or not credential.token.get_secret_value()):
            raise GhcrError("ghcr_credential_mismatch")
        actions = "pull,push" if push_identity else "pull"
        query = urlencode({"service": "ghcr.io", "scope": f"repository:{image.repository}:{actions}"})
        basic = f"{credential.username}:{credential.token.get_secret_value()}".encode("utf-8")
        auth = "Basic " + base64.b64encode(basic).decode("ascii")
        with _request("GET", "/token?" + query, headers={"Authorization": auth}) as response:
            if response.status != 200:
                raise GhcrError("ghcr_token_unavailable")
            data = json.loads(response.read(65537))
            token = data.get("token") if isinstance(data, dict) else None
            if not isinstance(token, str) or not token:
                raise GhcrError("ghcr_token_unavailable")
        self.headers = {"Authorization": "Bearer " + token}
        self.base = f"/v2/{image.repository}/"
        self.manifest = self.base + "manifests/" + image.artifact.manifest_digest

    def read_manifest(self, limit: int) -> bytes | None:
        with _request("GET", self.manifest, headers=self.headers | {"Accept": OCI_MANIFEST}) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                raise GhcrError("ghcr_manifest_unavailable")
            data = response.read(limit + 1)
            if len(data) > limit:
                raise GhcrError("ghcr_manifest_too_large")
            return data

    def download_blob(self, digest: str, size: int, output: BinaryIO):
        def copy(response):
            if response.status != 200:
                raise GhcrError("ghcr_blob_unavailable")
            remaining = size
            while block := response.read(min(remaining + 1, 65536)):
                remaining -= len(block)
                if remaining < 0:
                    raise GhcrError("ghcr_blob_size_mismatch")
                output.write(block)
            if remaining:
                raise GhcrError("ghcr_blob_size_mismatch")

        with _request("GET", self.base + "blobs/" + digest, headers=self.headers) as response:
            if response.status not in (302, 307):
                return copy(response)
            host = "pkg-containers.githubusercontent.com"
            path = _location(response, host=host, prefix="/")
        with _request("GET", path, host=host, headers={}) as response:
            copy(response)

    def upload_blob(self, item: OciDescriptor, stream: BinaryIO):
        with _request("HEAD", self.base + "blobs/" + item.digest, headers=self.headers) as response:
            if response.status == 200:
                return
            if response.status != 404:
                raise GhcrError("ghcr_blob_unavailable")
        start = self.base + "blobs/uploads/"
        # 创建会话用 uploads/，GHCR 返回的后续地址也可能使用同仓库的 upload/。
        sessions = (start, self.base + "blobs/upload/")
        with _request("POST", start, headers=self.headers) as response:
            if response.status != 202:
                raise GhcrError("ghcr_upload_rejected")
            path = _location(response, host="ghcr.io", prefix=sessions)
        headers = self.headers | {"Content-Type": "application/octet-stream", "Content-Length": str(item.size_bytes)}
        if item.size_bytes:
            headers["Content-Range"] = f"0-{item.size_bytes - 1}"
            with _request("PATCH", path, headers=headers, body=stream) as response:
                if response.status != 202:
                    raise GhcrError("ghcr_upload_rejected")
                path = _location(response, host="ghcr.io", prefix=sessions)
        path += ("&" if "?" in path else "?") + urlencode({"digest": item.digest})
        with _request("PUT", path, headers=self.headers, body=b"") as response:
            if response.status != 201 or response.getheader("Docker-Content-Digest", item.digest) != item.digest:
                raise GhcrError("ghcr_blob_commit_unconfirmed")

    def upload_manifest(self, data: bytes, digest: str):
        headers = self.headers | {"Content-Type": OCI_MANIFEST}
        with _request("PUT", self.manifest, headers=headers, body=data) as response:
            if response.status != 201 or response.getheader("Docker-Content-Digest", digest) != digest:
                raise GhcrError("ghcr_manifest_commit_unconfirmed")
