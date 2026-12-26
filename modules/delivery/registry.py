"""通用标准 OCI Distribution v2 容器镜像仓库客户端与归档传输工具。

支持任意符合 OCI Distribution v2 协议的容器仓库（Docker Hub、GHCR、Harbor、ACR、私有仓库等），
支持 WWW-Authenticate Bearer/Basic 认证挑战、匿名公开镜像拉取、托管凭据认证、HTTPS 校验与安全重定向，
供 Remote Agent 拉取镜像与 Hub 校验镜像复用。
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
from http.client import HTTPException, HTTPSConnection
import io
import json
import os
import re
import ssl
import tarfile
import tempfile
from typing import BinaryIO, Literal
from urllib.parse import urlencode, urljoin, urlsplit
import zlib

from pydantic import SecretStr, ValidationError

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.oci_archive import inspect_oci_archive
from packages.contracts.nodes.remote_channel import RemoteRegistryCredentialItem
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    ArtifactLimits,
    ArtifactLocationRecord,
    OCI_MANIFEST,
    OciDescriptor,
)
from packages.contracts.releases.build_records import BuildArtifactRecord, build_artifact_record
from packages.contracts.releases.registry import RegistryImageSource
from packages.contracts.workspaces.git import content_digest

_LIMITS = ArtifactLimits()
_MAX_LAYOUT = 1024 * 1024
_MAX_REDIRECTS = 5
_INLINE = ("oci-layout", "index.json")

_OCI_INDEX = "application/vnd.oci.image.index.v1+json"
_DOCKER_MANIFEST_V2 = "application/vnd.docker.distribution.manifest.v2+json"
_DOCKER_MANIFEST_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
_ACCEPT_MANIFESTS = ", ".join((OCI_MANIFEST, _DOCKER_MANIFEST_V2, _OCI_INDEX, _DOCKER_MANIFEST_LIST))

_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[0-9]{1,5})?$")
_REPOSITORY_RE = re.compile(r"^[a-z0-9]+(?:[._/-][a-z0-9]+)*$")
_CHALLENGE_PARAM_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')
_DOCKER_HUB_ALIASES = frozenset({"docker.io", "index.docker.io", "registry-1.docker.io"})
_DOCKER_HUB_API_HOST = "registry-1.docker.io"


class RegistryError(RuntimeError):
    """返回稳定的错误码，不泄露凭据、令牌或签名重定向链接。"""

    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


@dataclass(frozen=True)
class RegistryCredential:
    """容器 Registry 认证凭据（仅停留在内存，repr 不输出密文）。"""

    registry_host: str
    auth_kind: Literal["basic", "bearer"] = "basic"
    username: str | None = None
    secret: SecretStr = field(default_factory=lambda: SecretStr(""), repr=False)
    credential_id: str | None = None


def credential_from_bundle_item(item: RemoteRegistryCredentialItem) -> RegistryCredential:
    """校验摘要后，把 Hub 下发的远程凭据项转为客户端凭据对象。"""
    try:
        raw = base64.b64decode(item.secret_base64, validate=True)
    except (ValueError, TypeError):
        raise RegistryError("registry_credential_mismatch") from None
    if "sha256:" + hashlib.sha256(raw).hexdigest() != item.secret_sha256:
        raise RegistryError("registry_credential_mismatch")
    try:
        secret_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise RegistryError("registry_credential_mismatch") from None
    return RegistryCredential(
        registry_host=item.registry_host,
        auth_kind=item.auth_kind,
        username=item.username,
        secret=SecretStr(secret_text),
        credential_id=item.credential_id,
    )


def normalize_registry_host(registry_host: str) -> tuple[str, str]:
    """校验并返回 `(规范展示主机, 实际 API 请求主机)`。"""
    if not isinstance(registry_host, str):
        raise RegistryError("registry_host_invalid")
    host = registry_host.strip().lower()
    if not host or len(host) > 255 or not _HOST_RE.fullmatch(host):
        raise RegistryError("registry_host_invalid")
    if ":" in host:
        name, port_text = host.rsplit(":", 1)
        port = int(port_text)
        if not name or not 1 <= port <= 65535:
            raise RegistryError("registry_host_invalid")
    if host in _DOCKER_HUB_ALIASES:
        return "docker.io", _DOCKER_HUB_API_HOST
    return host, host


def normalize_repository(registry_host: str, repository: str) -> str:
    """校验仓库路径；Docker Hub 官方短名自动补全 `library/` 前缀。"""
    if not isinstance(repository, str):
        raise RegistryError("registry_host_invalid")
    repo = repository.strip().lower()
    if not repo or len(repo) > 240 or ".." in repo.split("/") or not _REPOSITORY_RE.fullmatch(repo):
        raise RegistryError("registry_host_invalid")
    canonical, _ = normalize_registry_host(registry_host)
    if canonical == "docker.io" and "/" not in repo:
        return f"library/{repo}"
    return repo


def parse_www_authenticate(header: str) -> tuple[str, dict[str, str]]:
    """解析标准 HTTP `WWW-Authenticate` 头（Bearer / Basic 挑战）。"""
    if not isinstance(header, str) or not header.strip():
        raise RegistryError("registry_auth_challenge_unsupported")
    text = header.strip()
    parts = text.split(None, 1)
    scheme = parts[0].lower()
    params: dict[str, str] = {}
    if len(parts) == 2:
        for match in _CHALLENGE_PARAM_RE.finditer(parts[1]):
            key = match.group(1).lower()
            if match.group(2) is not None:
                value = re.sub(r"\\(.)", r"\1", match.group(2))
            else:
                value = match.group(3)
            params[key] = value
    return scheme, params


def _split_host_port(netloc: str) -> tuple[str, int | None]:
    if not netloc or "@" in netloc or any(ch.isspace() for ch in netloc):
        raise RegistryError("registry_location_rejected")
    if ":" in netloc:
        host, port_text = netloc.rsplit(":", 1)
        if not host or not port_text.isdigit():
            raise RegistryError("registry_location_rejected")
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise RegistryError("registry_location_rejected")
        return host, port
    return netloc, None


def _validate_https_url(raw_url: str, *, base_url: str) -> tuple[str, str]:
    if not isinstance(raw_url, str) or not raw_url.strip() or any(ch in raw_url for ch in "\r\n\x00"):
        raise RegistryError("registry_location_rejected")
    parsed = urlsplit(urljoin(base_url, raw_url.strip()))
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or ".." in parsed.path.split("/")
    ):
        raise RegistryError("registry_location_rejected")
    _split_host_port(parsed.netloc)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return parsed.netloc.lower(), path


def _validate_credential(canonical_host: str, credential: RegistryCredential | None) -> None:
    if credential is None:
        return
    cred_canonical, _ = normalize_registry_host(credential.registry_host)
    if cred_canonical != canonical_host:
        raise RegistryError("registry_credential_mismatch")
    secret_val = credential.secret.get_secret_value()
    if not secret_val or any(ch in secret_val for ch in "\r\n\x00"):
        raise RegistryError("registry_credential_mismatch")
    if credential.auth_kind == "basic":
        if not credential.username or any(ch in credential.username for ch in ":\r\n\x00"):
            raise RegistryError("registry_credential_mismatch")
    elif credential.auth_kind == "bearer":
        if credential.username is not None:
            raise RegistryError("registry_credential_mismatch")
    else:
        raise RegistryError("registry_credential_mismatch")


class OciRegistryClient:
    """标准 OCI Distribution v2 HTTPS 客户端。"""

    def __init__(
        self,
        registry_host: str,
        repository: str,
        credential: RegistryCredential | None = None,
        *,
        timeout: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
    ):
        self.canonical_host, self.api_host = normalize_registry_host(registry_host)
        self.repository = normalize_repository(self.canonical_host, repository)
        _validate_credential(self.canonical_host, credential)
        self._credential = credential
        self._timeout = timeout
        self._ssl_context = ssl_context or ssl.create_default_context()
        self._auth_header: str | None = (
            "Bearer " + credential.secret.get_secret_value()
            if credential is not None and credential.auth_kind == "bearer"
            else None
        )
        self._token_cache: dict[tuple[str, str, str], str] = {}
        self.base = f"/v2/{self.repository}/"

    def _basic_header(self) -> str | None:
        if self._credential is None or self._credential.auth_kind != "basic":
            return None
        pair = f"{self._credential.username}:{self._credential.secret.get_secret_value()}".encode("utf-8")
        return "Basic " + base64.b64encode(pair).decode("ascii")

    @contextmanager
    def _https_open(self, netloc: str, method: str, path: str, *, headers: dict[str, str], body=None):
        host, port = _split_host_port(netloc)
        connection = HTTPSConnection(host, port=port, timeout=self._timeout, context=self._ssl_context)
        try:
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                if response.status == 429:
                    raise RegistryError("registry_rate_limited")
                if response.status >= 500:
                    raise RegistryError("registry_transfer_unknown")
                yield response
        except RegistryError:
            raise
        except (OSError, HTTPException, ValueError, ssl.SSLError):
            raise RegistryError("registry_transfer_unknown") from None
        finally:
            connection.close()

    def _exchange_bearer_token(self, params: dict[str, str]) -> str:
        realm = params.get("realm")
        if not realm:
            raise RegistryError("registry_auth_challenge_unsupported")
        netloc, path = _validate_https_url(realm, base_url=f"https://{self.api_host}/")
        service = params.get("service", "")
        scope = params.get("scope", "")
        cache_key = (realm, service, scope)
        cached = self._token_cache.get(cache_key)
        if cached is not None:
            return cached
        query_items: list[tuple[str, str]] = []
        if service:
            query_items.append(("service", service))
        if scope:
            query_items.append(("scope", scope))
        if query_items:
            sep = "&" if "?" in path else "?"
            path = f"{path}{sep}{urlencode(query_items)}"
        req_headers: dict[str, str] = {"Accept": "application/json"}
        if self._credential is not None:
            if self._credential.auth_kind == "basic":
                req_headers["Authorization"] = self._basic_header() or ""
            elif self._credential.auth_kind == "bearer":
                req_headers["Authorization"] = "Bearer " + self._credential.secret.get_secret_value()
        with self._https_open(netloc, "GET", path, headers=req_headers) as response:
            if response.status in (401, 403):
                raise RegistryError("registry_access_denied")
            if response.status != 200:
                raise RegistryError("registry_token_unavailable")
            raw = response.read(65537)
            if len(raw) > 65536:
                raise RegistryError("registry_token_unavailable")
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise RegistryError("registry_token_unavailable") from None
        token = data.get("token") or data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise RegistryError("registry_token_unavailable")
        self._token_cache[cache_key] = token
        return token

    def _resolve_challenge(self, www_authenticate: str) -> str:
        scheme, params = parse_www_authenticate(www_authenticate)
        if scheme == "bearer":
            token = self._exchange_bearer_token(params)
            self._auth_header = "Bearer " + token
            return self._auth_header
        if scheme == "basic":
            basic = self._basic_header()
            if basic is None:
                raise RegistryError("registry_access_denied")
            self._auth_header = basic
            return basic
        raise RegistryError("registry_auth_challenge_unsupported")

    @contextmanager
    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body=None,
        follow_redirects: bool = False,
    ):
        base_headers = dict(headers or {})
        req_headers = dict(base_headers)
        if self._auth_header:
            req_headers["Authorization"] = self._auth_header

        challenge: str | None = None
        can_replay_body = body is None or isinstance(body, (bytes, bytearray))
        with self._https_open(self.api_host, method, path, headers=req_headers, body=body) as response:
            if response.status == 401:
                challenge = response.getheader("WWW-Authenticate", "")
            elif response.status == 403:
                raise RegistryError("registry_access_denied")
            elif follow_redirects and response.status in (301, 302, 303, 307, 308):
                next_netloc, next_path = _validate_https_url(
                    response.getheader("Location", ""), base_url=f"https://{self.api_host}{path}",
                )
            else:
                yield response
                return

        if challenge is not None:
            if not challenge:
                raise RegistryError("registry_access_denied")
            if not can_replay_body:
                if hasattr(body, "seek"):
                    body.seek(0)
                else:
                    raise RegistryError("registry_transfer_unknown")
            auth_header = self._resolve_challenge(challenge)
            retry_headers = dict(base_headers)
            retry_headers["Authorization"] = auth_header
            with self._https_open(self.api_host, method, path, headers=retry_headers, body=body) as response:
                if response.status in (401, 403):
                    raise RegistryError("registry_access_denied")
                if not (follow_redirects and response.status in (301, 302, 303, 307, 308)):
                    yield response
                    return
                next_netloc, next_path = _validate_https_url(
                    response.getheader("Location", ""), base_url=f"https://{self.api_host}{path}",
                )

        # 安全重定向循环：跨域跳转一律剥离 Authorization，防止凭据泄露给第三方对象存储。
        current_netloc, current_path = next_netloc, next_path
        for _ in range(_MAX_REDIRECTS):
            redirect_headers = dict(base_headers)
            if current_netloc == self.api_host and self._auth_header:
                redirect_headers["Authorization"] = self._auth_header
            else:
                redirect_headers.pop("Authorization", None)
            with self._https_open(current_netloc, method, current_path, headers=redirect_headers) as response:
                if response.status in (401, 403):
                    raise RegistryError("registry_access_denied")
                if response.status in (301, 302, 303, 307, 308):
                    current_netloc, current_path = _validate_https_url(
                        response.getheader("Location", ""),
                        base_url=f"https://{current_netloc}{current_path}",
                    )
                    continue
                yield response
                return
        raise RegistryError("registry_location_rejected")

    def _same_host_location(self, response, *, prefixes: tuple[str, ...]) -> str:
        netloc, path = _validate_https_url(
            response.getheader("Location", ""), base_url=f"https://{self.api_host}/",
        )
        if netloc != self.api_host or not any(path.startswith(prefix) for prefix in prefixes):
            raise RegistryError("registry_location_rejected")
        return path

    def check_access(self) -> bool:
        """检查仓库 `/v2/` 连通性与凭据认证状态。"""
        with self._request("GET", "/v2/") as response:
            if response.status != 200:
                raise RegistryError("registry_access_denied")
            return True

    def head_manifest(self, reference: str) -> dict[str, str] | None:
        path = f"{self.base}manifests/{reference}"
        with self._request("HEAD", path, headers={"Accept": _ACCEPT_MANIFESTS}) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                raise RegistryError("registry_manifest_unavailable")
            return {
                "digest": response.getheader("Docker-Content-Digest", ""),
                "content_type": response.getheader("Content-Type", ""),
                "content_length": response.getheader("Content-Length", ""),
            }

    def read_manifest(self, reference: str, limit: int = _LIMITS.max_json_bytes) -> bytes | None:
        path = f"{self.base}manifests/{reference}"
        with self._request("GET", path, headers={"Accept": _ACCEPT_MANIFESTS}) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                raise RegistryError("registry_manifest_unavailable")
            data = response.read(limit + 1)
            if len(data) > limit:
                raise RegistryError("registry_manifest_too_large")
        if reference.startswith("sha256:") and content_digest(data) != reference:
            raise RegistryError("registry_manifest_mismatch")
        return data

    def download_blob(
        self,
        digest: str,
        size: int,
        output: BinaryIO,
        *,
        max_bytes: int | None = None,
    ) -> int:
        if size < 0 or (max_bytes is not None and size > max_bytes):
            raise RegistryError("registry_blob_size_mismatch")
        path = f"{self.base}blobs/{digest}"
        with self._request("GET", path, follow_redirects=True) as response:
            if response.status != 200:
                raise RegistryError("registry_blob_unavailable")
            remaining = size
            hasher = hashlib.sha256()
            written = 0
            while block := response.read(min(remaining + 1, 65536)):
                remaining -= len(block)
                if remaining < 0:
                    raise RegistryError("registry_blob_size_mismatch")
                hasher.update(block)
                output.write(block)
                written += len(block)
            if remaining != 0:
                raise RegistryError("registry_blob_size_mismatch")
            if "sha256:" + hasher.hexdigest() != digest:
                raise RegistryError("registry_blob_digest_mismatch")
            return written

    def upload_blob(self, item: OciDescriptor, stream: BinaryIO) -> None:
        with self._request("HEAD", f"{self.base}blobs/{item.digest}") as response:
            if response.status == 200:
                return
            if response.status != 404:
                raise RegistryError("registry_blob_unavailable")
        start = f"{self.base}blobs/uploads/"
        prefixes = (start, f"{self.base}blobs/upload/")
        with self._request("POST", start) as response:
            if response.status != 202:
                raise RegistryError("registry_upload_rejected")
            upload_path = self._same_host_location(response, prefixes=prefixes)
        if item.size_bytes:
            headers = {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(item.size_bytes),
                "Content-Range": f"0-{item.size_bytes - 1}",
            }
            with self._request("PATCH", upload_path, headers=headers, body=stream) as response:
                if response.status != 202:
                    raise RegistryError("registry_upload_rejected")
                upload_path = self._same_host_location(response, prefixes=prefixes)
        sep = "&" if "?" in upload_path else "?"
        commit_path = f"{upload_path}{sep}{urlencode({'digest': item.digest})}"
        with self._request("PUT", commit_path, body=b"") as response:
            if response.status != 201 or response.getheader("Docker-Content-Digest", item.digest) != item.digest:
                raise RegistryError("registry_blob_commit_unconfirmed")

    def upload_manifest(self, data: bytes, reference: str, *, media_type: str = OCI_MANIFEST) -> None:
        path = f"{self.base}manifests/{reference}"
        with self._request("PUT", path, headers={"Content-Type": media_type}, body=data) as response:
            expected = reference if reference.startswith("sha256:") else content_digest(data)
            if response.status != 201 or response.getheader("Docker-Content-Digest", expected) != expected:
                raise RegistryError("registry_manifest_commit_unconfirmed")


def _check_archive(
    stream: BinaryIO,
    *,
    expected_platform: str | None = None,
    artifact: BuildArtifactRecord | None = None,
) -> ArtifactContent:
    try:
        content = inspect_oci_archive(stream, _LIMITS, expected_platform=expected_platform)
    except ArtifactContentError:
        raise RegistryError("registry_archive_invalid") from None
    if artifact is not None and build_artifact_record(artifact.role, content) != artifact:
        raise RegistryError("registry_artifact_mismatch")
    return content


def archive_layout_from_stream(stream: BinaryIO) -> str:
    """保留原始 OCI tar 头与小文件字节，供精确重建相同字节归档使用。"""
    raw = bytearray()
    stream.seek(0)
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for entry in archive:
            size = tarfile.BLOCKSIZE + (entry.size if entry.name in _INLINE else 0)
            if len(raw) + size > _MAX_LAYOUT:
                raise RegistryError("registry_layout_too_large")
            stream.seek(entry.offset)
            raw.extend(stream.read(size))
    stream.seek(0)
    return base64.b64encode(zlib.compress(raw)).decode("ascii")


def registry_source_from_archive(
    stream: BinaryIO,
    *,
    registry_host: str,
    repository: str,
    artifact: BuildArtifactRecord,
    credential_id: str | None = None,
    max_bytes: int | None = None,
) -> RegistryImageSource:
    """从本地已校验的 OCI 归档生成不可变 Registry 镜像源声明，不联网。"""
    _check_archive(stream, expected_platform=artifact.platform, artifact=artifact)
    canonical_host, _ = normalize_registry_host(registry_host)
    return RegistryImageSource(
        role=artifact.role,
        registry_host=canonical_host,
        repository=repository.strip().lower(),
        manifest_digest=artifact.manifest_digest,
        config_digest=artifact.config_digest,
        platform=artifact.platform,
        credential_id=credential_id,
        max_bytes=max_bytes if max_bytes is not None else max(artifact.archive_bytes, 1024),
        archive_layout=archive_layout_from_stream(stream),
    )


def push_registry_image(
    source: RegistryImageSource,
    stream: BinaryIO,
    credential: RegistryCredential | None = None,
    *,
    artifact: BuildArtifactRecord | None = None,
    timeout: float = 30.0,
    ssl_context: ssl.SSLContext | None = None,
) -> None:
    """将已核对的本地 OCI 归档推送到目标容器 Registry。"""
    content = _check_archive(stream, expected_platform=source.platform, artifact=artifact)
    if content.manifest.digest != source.manifest_digest or content.config.digest != source.config_digest:
        raise RegistryError("registry_artifact_mismatch")
    if source.archive_layout is not None and archive_layout_from_stream(stream) != source.archive_layout:
        raise RegistryError("registry_layout_mismatch")
    client = OciRegistryClient(
        source.registry_host, source.repository, credential, timeout=timeout, ssl_context=ssl_context,
    )
    stored = client.read_manifest(source.manifest_digest, _LIMITS.max_json_bytes)
    if stored is not None:
        if content_digest(stored) != content.manifest.digest:
            raise RegistryError("registry_manifest_mismatch")
        return
    stream.seek(0)
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for item in dict.fromkeys((content.config, *content.layers)):
            with archive.extractfile("blobs/sha256/" + item.digest[7:]) as blob_stream:
                client.upload_blob(item, blob_stream)
        with archive.extractfile("blobs/sha256/" + content.manifest.digest[7:]) as manifest_stream:
            client.upload_manifest(manifest_stream.read(), content.manifest.digest)


def _restore_with_layout(
    source: RegistryImageSource,
    client: OciRegistryClient,
    manifest: bytes,
    output: BinaryIO,
    *,
    artifact: BuildArtifactRecord | None = None,
) -> ArtifactContent:
    data = json.loads(manifest)
    if data["config"]["digest"] != source.config_digest:
        raise RegistryError("registry_config_mismatch")
    sizes = {item["digest"]: item["size"] for item in (data["config"], *data["layers"])}
    max_archive = artifact.archive_bytes if artifact is not None else source.max_bytes
    decoder = zlib.decompressobj()
    assert source.archive_layout is not None
    layout = io.BytesIO(decoder.decompress(base64.b64decode(source.archive_layout, validate=True), _MAX_LAYOUT))
    if not decoder.eof or decoder.unused_data:
        raise RegistryError("registry_layout_invalid")
    output.seek(0)
    output.truncate()
    while header := layout.read(tarfile.BLOCKSIZE):
        entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        padding = -entry.size % tarfile.BLOCKSIZE
        if entry.size < 0 or output.tell() + entry.size + padding + 3 * tarfile.BLOCKSIZE > max_archive:
            raise RegistryError("registry_layout_invalid")
        output.write(header)
        if entry.name in _INLINE:
            output.write(layout.read(entry.size))
        elif entry.isdir() and entry.size == 0:
            continue
        elif entry.name == "blobs/sha256/" + source.manifest_digest[7:]:
            if entry.size != len(manifest):
                raise RegistryError("registry_manifest_mismatch")
            output.write(manifest)
        else:
            match = re.fullmatch(r"blobs/sha256/([a-f0-9]{64})", entry.name)
            if not match or sizes.pop("sha256:" + match[1], None) != entry.size:
                raise RegistryError("registry_blob_not_approved")
            client.download_blob("sha256:" + match[1], entry.size, output, max_bytes=source.max_bytes)
        output.write(bytes(padding))
    if artifact is not None:
        while output.tell() < artifact.archive_bytes:
            output.write(bytes(min(artifact.archive_bytes - output.tell(), 65536)))
    else:
        output.write(bytes(2 * tarfile.BLOCKSIZE))
    return _check_archive(output, expected_platform=source.platform, artifact=artifact)


def _tar_file_header(name: str, size: int) -> bytes:
    info = tarfile.TarInfo(name=name)
    info.size = size
    info.mode = 0o644
    info.type = tarfile.REGTYPE
    info.mtime = 0
    return info.tobuf(tarfile.USTAR_FORMAT)


def _tar_dir_header(name: str) -> bytes:
    info = tarfile.TarInfo(name=name)
    info.size = 0
    info.mode = 0o755
    info.type = tarfile.DIRTYPE
    info.mtime = 0
    return info.tobuf(tarfile.USTAR_FORMAT)


def _download_as_oci_archive(
    source: RegistryImageSource,
    client: OciRegistryClient,
    manifest: bytes,
    output: BinaryIO,
    *,
    artifact: BuildArtifactRecord | None = None,
) -> ArtifactContent:
    """无预存 archive_layout 时，按标准 OCI Image Layout 实时流式拼装 USTAR tar 归档。"""
    data = json.loads(manifest)
    if data.get("config", {}).get("digest") != source.config_digest:
        raise RegistryError("registry_config_mismatch")
    os_name, arch_name = source.platform.split("/", 1)
    index_bytes = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": _OCI_INDEX,
            "manifests": [
                {
                    "mediaType": data.get("mediaType", OCI_MANIFEST),
                    "digest": source.manifest_digest,
                    "size": len(manifest),
                    "platform": {"os": os_name, "architecture": arch_name},
                }
            ],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    oci_layout_bytes = b'{"imageLayoutVersion":"1.0.0"}'

    blobs_to_fetch: list[tuple[str, int]] = []
    seen_digests: set[str] = {source.manifest_digest}
    for descriptor in (data["config"], *data.get("layers", ())):
        digest = descriptor["digest"]
        size = descriptor["size"]
        if type(size) is not int or size < 0:
            raise RegistryError("registry_archive_invalid")
        if digest not in seen_digests:
            seen_digests.add(digest)
            blobs_to_fetch.append((digest, size))

    max_archive = min(source.max_bytes, _LIMITS.max_archive_bytes)
    output.seek(0)
    output.truncate()

    def _write_bytes_entry(name: str, payload: bytes) -> None:
        padding = -len(payload) % tarfile.BLOCKSIZE
        if output.tell() + tarfile.BLOCKSIZE + len(payload) + padding + 2 * tarfile.BLOCKSIZE > max_archive:
            raise RegistryError("registry_blob_size_mismatch")
        output.write(_tar_file_header(name, len(payload)))
        output.write(payload)
        if padding:
            output.write(bytes(padding))

    def _write_dir_entry(name: str) -> None:
        if output.tell() + tarfile.BLOCKSIZE + 2 * tarfile.BLOCKSIZE > max_archive:
            raise RegistryError("registry_blob_size_mismatch")
        output.write(_tar_dir_header(name))

    _write_bytes_entry("oci-layout", oci_layout_bytes)
    _write_bytes_entry("index.json", index_bytes)
    _write_dir_entry("blobs")
    _write_dir_entry("blobs/sha256")
    _write_bytes_entry("blobs/sha256/" + source.manifest_digest[7:], manifest)

    for digest, size in blobs_to_fetch:
        padding = -size % tarfile.BLOCKSIZE
        if output.tell() + tarfile.BLOCKSIZE + size + padding + 2 * tarfile.BLOCKSIZE > max_archive:
            raise RegistryError("registry_blob_size_mismatch")
        output.write(_tar_file_header("blobs/sha256/" + digest[7:], size))
        client.download_blob(digest, size, output, max_bytes=max_archive)
        if padding:
            output.write(bytes(padding))

    output.write(bytes(2 * tarfile.BLOCKSIZE))
    return _check_archive(output, expected_platform=source.platform, artifact=artifact)


def download_registry_image(
    source: RegistryImageSource,
    output: BinaryIO,
    credential: RegistryCredential | None = None,
    *,
    artifact: BuildArtifactRecord | None = None,
    timeout: float = 30.0,
    ssl_context: ssl.SSLContext | None = None,
) -> ArtifactContent:
    """从通用 OCI Registry 拉取指定摘要镜像并写入可读写输出流，返回已核对的归档信息。"""
    client = OciRegistryClient(
        source.registry_host, source.repository, credential, timeout=timeout, ssl_context=ssl_context,
    )
    manifest = client.read_manifest(source.manifest_digest, min(_LIMITS.max_json_bytes, source.max_bytes))
    if manifest is None:
        raise RegistryError("registry_manifest_missing")
    if content_digest(manifest) != source.manifest_digest:
        raise RegistryError("registry_manifest_mismatch")
    try:
        if source.archive_layout is not None:
            return _restore_with_layout(source, client, manifest, output, artifact=artifact)
        return _download_as_oci_archive(source, client, manifest, output, artifact=artifact)
    except RegistryError:
        raise
    except (KeyError, TypeError, ValueError, RecursionError, tarfile.TarError, zlib.error):
        raise RegistryError("registry_archive_invalid") from None


def verify_registry_image(
    source: RegistryImageSource,
    credential: RegistryCredential | None = None,
    *,
    full_download: bool = False,
    timeout: float = 30.0,
    ssl_context: ssl.SSLContext | None = None,
) -> bool:
    """核对镜像清单与配置摘要。仅用于远端探测，不会写入已验证制品或副本位置。"""
    if full_download:
        with tempfile.TemporaryFile() as output:
            try:
                download_registry_image(
                    source, output, credential, timeout=timeout, ssl_context=ssl_context,
                )
            except RegistryError as error:
                if error.code == "registry_manifest_missing":
                    return False
                raise
        return True

    client = OciRegistryClient(
        source.registry_host, source.repository, credential, timeout=timeout, ssl_context=ssl_context,
    )
    manifest = client.read_manifest(source.manifest_digest, _LIMITS.max_json_bytes)
    if manifest is None:
        return False
    try:
        data = json.loads(manifest.decode("utf-8"))
        config_desc = data["config"]
        config_digest = config_desc["digest"]
        config_size = config_desc["size"]
    except (UnicodeDecodeError, KeyError, TypeError, ValueError):
        raise RegistryError("registry_archive_invalid") from None
    if config_digest != source.config_digest or type(config_size) is not int or config_size > _LIMITS.max_json_bytes:
        raise RegistryError("registry_config_mismatch")
    config_buf = io.BytesIO()
    client.download_blob(config_digest, config_size, config_buf, max_bytes=_LIMITS.max_json_bytes)
    try:
        config_json = json.loads(config_buf.getvalue().decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RegistryError("registry_config_mismatch") from None
    os_name, arch_name = source.platform.split("/", 1)
    if config_json.get("os") != os_name or config_json.get("architecture") != arch_name:
        raise RegistryError("registry_config_mismatch")
    return True


def _resolve_registry_credential(
    source: RegistryImageSource,
    credentials,
) -> RegistryCredential | None:
    if credentials is None:
        return None
    if isinstance(credentials, RegistryCredential):
        return credentials
    if isinstance(credentials, RemoteRegistryCredentialItem):
        return credential_from_bundle_item(credentials)
    if isinstance(credentials, Mapping):
        if source.credential_id is None:
            return None
        matched = credentials.get(source.credential_id)
        if matched is None:
            raise RegistryError("registry_credential_mismatch")
        if isinstance(matched, RegistryCredential):
            return matched
        if isinstance(matched, RemoteRegistryCredentialItem):
            return credential_from_bundle_item(matched)
    raise RegistryError("registry_credential_mismatch")


def fetch_and_register_registry_artifact(
    uow_factory,
    *,
    project_id: str,
    source: RegistryImageSource,
    artifact_store: ArtifactStore,
    credentials=None,
    source_operation_id: str | None = None,
    artifact: BuildArtifactRecord | None = None,
    timeout: float = 30.0,
    ssl_context: ssl.SSLContext | None = None,
) -> tuple[ArtifactContent, ArtifactLocationRecord]:
    """按摘要拉回镜像、完成 OCI 校验和原子发布后，再开短事务登记制品和 Hub 副本。"""
    from modules.artifacts.registry_store import register_artifact_location_in_uow

    if not isinstance(project_id, str) or not project_id.strip() or len(project_id) > 160:
        raise RegistryError("registry_project_invalid")
    if not isinstance(source, RegistryImageSource):
        raise RegistryError("registry_source_invalid")
    try:
        validated_source = RegistryImageSource.model_validate(source.model_dump(mode="python"))
    except ValidationError:
        raise RegistryError("registry_source_invalid") from None
    if not isinstance(artifact_store, ArtifactStore):
        raise RegistryError("registry_artifact_store_required")

    credential = _resolve_registry_credential(validated_source, credentials)

    # 先在事务外完成网络拉取、OCI 归档校验与 Hub 盘面原子发布。
    with tempfile.TemporaryDirectory(prefix="cloudhelm-registry-fetch-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        archive_path = os.path.join(tmpdir, "image.oci.tar")
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(archive_path, flags, 0o600)
        with os.fdopen(descriptor, "w+b") as stream:
            downloaded = download_registry_image(
                validated_source,
                stream,
                credential,
                artifact=artifact,
                timeout=timeout,
                ssl_context=ssl_context,
            )
            stream.flush()
            stream.seek(0)
            try:
                inspected = inspect_oci_archive(
                    stream, _LIMITS, expected_platform=validated_source.platform,
                )
            except ArtifactContentError:
                raise RegistryError("registry_archive_invalid") from None
            if (
                inspected != downloaded
                or inspected.platform != validated_source.platform
                or inspected.manifest.digest != validated_source.manifest_digest
                or inspected.config.digest != validated_source.config_digest
                or inspected.image_id != validated_source.config_digest
            ):
                raise RegistryError("registry_artifact_mismatch")
        try:
            published = artifact_store.publish(
                archive_path,
                expected_archive_digest=downloaded.archive_digest,
                expected_platform=validated_source.platform,
            )
        except ArtifactContentError as error:
            raise RegistryError("registry_archive_invalid", error.code) from None
        if published != downloaded:
            raise RegistryError("registry_archive_invalid")

    metadata = {
        "registry_verified": True,
        "registry_host": validated_source.registry_host,
        "repository": validated_source.repository,
        "reference": validated_source.reference,
        "manifest_digest": validated_source.manifest_digest,
        "config_digest": validated_source.config_digest,
        "registry_references": [validated_source.reference],
    }
    with uow_factory() as uow:
        location = register_artifact_location_in_uow(
            uow,
            project_id,
            published,
            store_kind="hub",
            source_kind="registry_download",
            source_operation_id=source_operation_id,
            metadata=metadata,
        )
    return published, location
