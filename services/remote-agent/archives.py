"""Verify real OCI bytes, pull from multi-registry sources or Hub, measure unpacked layers, then load."""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import ssl
import stat
import tarfile
import time
import zlib
from contextlib import ExitStack, contextmanager
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from modules.artifacts.content_files import _absolute_parts, file_shape, new_file
from modules.artifacts.errors import ArtifactContentError
from packages.contracts.releases.artifacts import ArtifactLimits, OCI_LAYER_GZIP, OCI_MANIFEST
from . import archive_receipts, deadline
from .channel import RemoteChannelError
from .ledger import RemoteError


_TRANSFER_DELAYS = (0, 0.1, 0.2)
_UNUSABLE_ARCHIVE = (OSError, EOFError, ArtifactContentError, RemoteError, tarfile.TarError, zlib.error)
_DOCKER_MANIFEST_V2 = "application/vnd.docker.distribution.manifest.v2+json"
_DOCKER_LAYER_GZIP = "application/vnd.docker.image.rootfs.diff.tar.gzip"
_GZIP_LAYER_MEDIA_TYPES = {OCI_LAYER_GZIP, _DOCKER_LAYER_GZIP}
_ACCEPT_MANIFEST = ", ".join((OCI_MANIFEST, _DOCKER_MANIFEST_V2))
_MAX_LAYOUT = 1024 * 1024
_INLINE = ("oci-layout", "index.json")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_AUTH_PARAM_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))')
_PLATFORM_ARCH = {"linux/amd64": "amd64", "linux/arm64": "arm64"}


def known_rejection(plan, code):
    return code == "remote_archive_store_mismatch" or (
        bool(getattr(plan, "registry_sources", ())) and code in deadline.REGISTRY_REJECTIONS
    )


def _member(archive, name, size, stream):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode = size, 0o400
    archive.addfile(entry, stream)


@contextmanager
def _layer(archive, descriptor):
    with archive.extractfile("blobs/sha256/" + descriptor.digest[7:]) as raw:
        if descriptor.media_type in _GZIP_LAYER_MEDIA_TYPES:
            with gzip.GzipFile(fileobj=raw) as layer:
                yield layer
        else:
            yield raw


def _is_loopback_host(host_port: str) -> bool:
    host = host_port.rsplit(":", 1)[0].strip("[]").lower() if ":" in host_port and not host_port.startswith("[") else host_port.strip("[]").lower()
    if host_port.startswith("["):
        host = host_port[1:].split("]", 1)[0].lower()
    return host in _LOOPBACK_HOSTS


def _normalize_registry_host(host: str) -> str:
    lowered = host.lower()
    if lowered in {"docker.io", "index.docker.io"}:
        return "registry-1.docker.io"
    return host


def _parse_www_authenticate(header: str) -> tuple[str, dict[str, str]]:
    text = (header or "").strip()
    if not text:
        return "", {}
    scheme, _, rest = text.partition(" ")
    params = {}
    for match in _AUTH_PARAM_RE.finditer(rest):
        params[match.group(1).lower()] = match.group(2) if match.group(2) is not None else match.group(3)
    return scheme.lower(), params


def _validate_url(url: str, *, allow_http_loopback: bool = True) -> None:
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc:
        return
    if allow_http_loopback and parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS:
        return
    raise RemoteError("remote_registry_access_denied")


class _OciRegistryClient:
    """标准 OCI Distribution v2 拉取客户端：支持 Bearer/Basic/匿名、重定向去凭据与严格摘要核对。"""

    def __init__(self, source, credential: dict | None, *, work_deadline: float):
        self.source = source
        self.credential = credential
        self.work_deadline = work_deadline
        self.host = _normalize_registry_host(source.registry_host)
        self.scheme = "https"
        self.auth_header: str | None = None
        self.client = httpx.Client(follow_redirects=False, trust_env=False, timeout=httpx.Timeout(30, read=60))

    def close(self):
        self.client.close()

    def _remaining(self) -> float:
        remaining = self.work_deadline - time.monotonic()
        if remaining <= 0:
            raise RemoteError("remote_archive_deadline_exceeded")
        return remaining

    def _base_url(self) -> str:
        return f"{self.scheme}://{self.host}"

    def _basic_header(self) -> str:
        if not self.credential or self.credential.get("auth_kind") != "basic":
            raise RemoteError("remote_registry_access_denied")
        username = self.credential.get("username") or ""
        secret = self.credential.get("secret") or ""
        if not username or not secret:
            raise RemoteError("remote_registry_access_denied")
        encoded = base64.b64encode(f"{username}:{secret}".encode("utf-8")).decode("ascii")
        return "Basic " + encoded

    def _exchange_bearer_token(self, params: dict[str, str]) -> str:
        realm = params.get("realm")
        if not realm:
            if self.credential and self.credential.get("auth_kind") == "bearer" and self.credential.get("secret"):
                return "Bearer " + self.credential["secret"]
            raise RemoteError("remote_registry_access_denied")
        _validate_url(realm)
        query = {}
        if params.get("service"):
            query["service"] = params["service"]
        query["scope"] = params.get("scope") or f"repository:{self.source.repository}:pull"
        sep = "&" if "?" in realm else "?"
        token_url = realm + (sep + urlencode(query) if query else "")
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.credential:
            if self.credential.get("auth_kind") == "basic":
                headers["Authorization"] = self._basic_header()
            elif self.credential.get("auth_kind") == "bearer" and self.credential.get("secret"):
                headers["Authorization"] = "Bearer " + self.credential["secret"]
        try:
            remaining = self._remaining()
            response = self.client.get(
                token_url, headers=headers, timeout=httpx.Timeout(min(30, remaining), read=min(60, remaining)),
            )
        except httpx.HTTPError:
            raise RemoteChannelError("remote_archive_transfer_unknown") from None
        if response.status_code in (401, 403):
            raise RemoteError("remote_registry_access_denied")
        if response.status_code == 429:
            raise RemoteChannelError("remote_artifact_store_unavailable")
        if response.status_code >= 500:
            raise RemoteChannelError("remote_archive_transfer_unknown")
        if response.status_code != 200 or len(response.content) > 65_536:
            raise RemoteChannelError("remote_artifact_store_unavailable")
        try:
            payload = response.json()
        except ValueError:
            raise RemoteChannelError("remote_artifact_store_unavailable") from None
        token = payload.get("token") or payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise RemoteError("remote_registry_access_denied")
        return "Bearer " + token

    @contextmanager
    def _request_stream(self, path: str, *, accept: str | None = None):
        headers = {"Accept-Encoding": "identity"}
        if accept:
            headers["Accept"] = accept
        if self.auth_header:
            headers["Authorization"] = self.auth_header
        elif self.credential and self.credential.get("auth_kind") == "bearer" and self.credential.get("secret"):
            headers["Authorization"] = "Bearer " + self.credential["secret"]

        for attempt in range(2):
            url = self._base_url() + path
            remaining = self._remaining()
            try:
                stream_cm = self.client.stream(
                    "GET", url, headers=headers,
                    timeout=httpx.Timeout(min(30, remaining), read=min(60, remaining)),
                )
                response = stream_cm.__enter__()
            except (httpx.ConnectError, ssl.SSLError):
                if self.scheme == "https" and _is_loopback_host(self.host):
                    self.scheme = "http"
                    continue
                raise RemoteChannelError("remote_archive_transfer_unknown") from None
            except httpx.HTTPError:
                raise RemoteChannelError("remote_archive_transfer_unknown") from None

            try:
                if response.status_code == 401 and attempt == 0:
                    challenge = response.headers.get("www-authenticate", "")
                    stream_cm.__exit__(None, None, None)
                    scheme, params = _parse_www_authenticate(challenge)
                    if scheme == "bearer":
                        self.auth_header = self._exchange_bearer_token(params)
                    elif scheme == "basic":
                        self.auth_header = self._basic_header()
                    else:
                        raise RemoteError("remote_registry_access_denied")
                    headers["Authorization"] = self.auth_header
                    continue

                # 处理跨源重定向（如 S3/CDN 预签名地址），绝不转发 Authorization 头。
                redirects = 0
                while response.status_code in (301, 302, 303, 307, 308):
                    redirects += 1
                    if redirects > 5:
                        raise RemoteError("remote_registry_access_denied")
                    location = response.headers.get("location", "")
                    next_url = urljoin(url, location)
                    _validate_url(next_url)
                    same_origin = (
                        urlsplit(next_url).scheme == urlsplit(url).scheme
                        and urlsplit(next_url).netloc == urlsplit(url).netloc
                    )
                    stream_cm.__exit__(None, None, None)
                    redirect_headers = {"Accept-Encoding": "identity"}
                    if accept:
                        redirect_headers["Accept"] = accept
                    if same_origin and "Authorization" in headers:
                        redirect_headers["Authorization"] = headers["Authorization"]
                    remaining = self._remaining()
                    try:
                        stream_cm = self.client.stream(
                            "GET", next_url, headers=redirect_headers,
                            timeout=httpx.Timeout(min(30, remaining), read=min(60, remaining)),
                        )
                        response = stream_cm.__enter__()
                        url = next_url
                    except httpx.HTTPError:
                        raise RemoteChannelError("remote_archive_transfer_unknown") from None

                if response.status_code in (401, 403):
                    raise RemoteError("remote_registry_access_denied")
                if response.status_code in (404, 429):
                    raise RemoteChannelError("remote_artifact_store_unavailable")
                if response.status_code >= 500:
                    raise RemoteChannelError("remote_archive_transfer_unknown")
                if response.status_code != 200:
                    raise RemoteChannelError("remote_artifact_store_unavailable")
                yield response
                return
            finally:
                try:
                    stream_cm.__exit__(None, None, None)
                except Exception:
                    pass
        raise RemoteError("remote_registry_access_denied")

    def read_manifest(self, limit: int) -> bytes:
        path = f"/v2/{self.source.repository}/manifests/{self.source.manifest_digest}"
        with self._request_stream(path, accept=_ACCEPT_MANIFEST) as response:
            data = bytearray()
            for chunk in response.iter_bytes():
                self._remaining()
                if len(data) + len(chunk) > limit:
                    raise RemoteError("remote_archive_bound_exceeded")
                data.extend(chunk)
        raw = bytes(data)
        if "sha256:" + hashlib.sha256(raw).hexdigest() != self.source.manifest_digest:
            raise RemoteError("remote_archive_content_mismatch")
        return raw

    def download_blob_bytes(self, digest: str, expected_size: int) -> bytes:
        buf = io.BytesIO()
        self.download_blob_to(digest, expected_size, buf)
        return buf.getvalue()

    def download_blob_to(self, digest: str, expected_size: int, output) -> None:
        path = f"/v2/{self.source.repository}/blobs/{digest}"
        hasher = hashlib.sha256()
        written = 0
        with self._request_stream(path) as response:
            for chunk in response.iter_bytes():
                self._remaining()
                written += len(chunk)
                if written > expected_size:
                    raise RemoteError("remote_archive_content_mismatch")
                hasher.update(chunk)
                output.write(chunk)
        if written != expected_size or "sha256:" + hasher.hexdigest() != digest:
            raise RemoteError("remote_archive_content_mismatch")


def _write_tar_bytes(output, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mode = 0o444
    info.mtime = 0
    output.write(info.tobuf(format=tarfile.USTAR_FORMAT))
    output.write(data)
    padding = (-len(data)) % tarfile.BLOCKSIZE
    if padding:
        output.write(bytes(padding))


def _write_tar_dir(output, name: str) -> None:
    info = tarfile.TarInfo(name=name.rstrip("/") + "/")
    info.type = tarfile.DIRTYPE
    info.size = 0
    info.mode = 0o755
    info.mtime = 0
    output.write(info.tobuf(format=tarfile.USTAR_FORMAT))


def _restore_with_layout(source, artifact, client: _OciRegistryClient, manifest: bytes, output):
    data = json.loads(manifest.decode("utf-8"))
    if data.get("config", {}).get("digest") != source.config_digest:
        raise RemoteError("remote_archive_content_mismatch")
    sizes = {item["digest"]: item["size"] for item in (data["config"], *data["layers"])}
    decoder = zlib.decompressobj()
    layout = io.BytesIO(decoder.decompress(base64.b64decode(source.archive_layout, validate=True), _MAX_LAYOUT))
    if not decoder.eof or decoder.unused_data:
        raise RemoteError("remote_archive_content_mismatch")
    output.seek(0)
    output.truncate()
    while header := layout.read(tarfile.BLOCKSIZE):
        entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        padding = -entry.size % tarfile.BLOCKSIZE
        if entry.size < 0 or output.tell() + entry.size + padding + 3 * tarfile.BLOCKSIZE > artifact.archive_bytes:
            raise RemoteError("remote_archive_content_mismatch")
        output.write(header)
        if entry.name in _INLINE:
            output.write(layout.read(entry.size))
        elif entry.isdir() and entry.size == 0:
            continue
        elif entry.name == "blobs/sha256/" + source.manifest_digest[7:]:
            if entry.size != len(manifest):
                raise RemoteError("remote_archive_content_mismatch")
            output.write(manifest)
        else:
            match = re.fullmatch(r"blobs/sha256/([a-f0-9]{64})", entry.name)
            if not match or sizes.pop("sha256:" + match[1], None) != entry.size:
                raise RemoteError("remote_archive_content_mismatch")
            client.download_blob_to("sha256:" + match[1], entry.size, output)
        output.write(bytes(padding))
    while output.tell() < artifact.archive_bytes:
        output.write(bytes(min(artifact.archive_bytes - output.tell(), 65536)))
    output.flush()
    return archive_receipts.verify_archive(output, artifact)


def _assemble_oci_tar(source, artifact, client: _OciRegistryClient, manifest: bytes, output):
    limits = ArtifactLimits()
    data = json.loads(manifest.decode("utf-8"))
    if (
        not isinstance(data, dict)
        or data.get("config", {}).get("digest") != source.config_digest
        or not isinstance(data.get("layers"), list)
        or len(data["layers"]) > limits.max_layers
    ):
        raise RemoteError("remote_archive_content_mismatch")
    config_desc = data["config"]
    layers_desc = data["layers"]
    total_bytes = len(manifest) + int(config_desc["size"]) + sum(int(item["size"]) for item in layers_desc)
    if total_bytes > source.max_bytes:
        raise RemoteError("remote_archive_bound_exceeded")
    config_bytes = client.download_blob_bytes(config_desc["digest"], int(config_desc["size"]))
    config_json = json.loads(config_bytes.decode("utf-8"))
    expected_arch = _PLATFORM_ARCH.get(source.platform)
    if config_json.get("os") != "linux" or config_json.get("architecture") != expected_arch:
        raise RemoteError("remote_archive_content_mismatch")

    manifest_media = data.get("mediaType") or OCI_MANIFEST
    index_obj = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [{
            "mediaType": manifest_media,
            "digest": source.manifest_digest,
            "size": len(manifest),
            "platform": {"os": "linux", "architecture": expected_arch},
        }],
    }
    output.seek(0)
    output.truncate()
    _write_tar_bytes(output, "oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
    _write_tar_bytes(output, "index.json", json.dumps(index_obj, separators=(",", ":")).encode("utf-8"))
    _write_tar_dir(output, "blobs")
    _write_tar_dir(output, "blobs/sha256")
    _write_tar_bytes(output, "blobs/sha256/" + source.manifest_digest[7:], manifest)
    _write_tar_bytes(output, "blobs/sha256/" + source.config_digest[7:], config_bytes)

    seen_blobs = {source.manifest_digest, source.config_digest}
    for layer in layers_desc:
        digest = layer["digest"]
        size = int(layer["size"])
        if digest in seen_blobs:
            continue
        seen_blobs.add(digest)
        info = tarfile.TarInfo(name="blobs/sha256/" + digest[7:])
        info.size = size
        info.mode = 0o444
        info.mtime = 0
        output.write(info.tobuf(format=tarfile.USTAR_FORMAT))
        client.download_blob_to(digest, size, output)
        padding = (-size) % tarfile.BLOCKSIZE
        if padding:
            output.write(bytes(padding))
    output.write(bytes(tarfile.BLOCKSIZE * 2))
    output.flush()
    return archive_receipts.verify_registry_archive(output, artifact, source)


def prepare_bounded(
    channel,
    docker,
    deployment,
    directory,
    *,
    resources,
    work_deadline,
    previous_completion,
    registry_credentials: dict[str, dict] | None = None,
):
    request = {
        "deployment": deployment.model_dump(mode="json"),
        "directory": str(directory),
        "work_deadline": work_deadline,
        "previous_completion": previous_completion,
        "registry_credentials": registry_credentials or {},
        "channel": channel.transfer_configuration(),
        "docker": {"directory": str(docker.directory), "endpoint": docker.endpoint},
        "resources": {
            "mount_root": str(resources.mount),
            "cgroup_path": str(resources.group),
            "cgroup_parent": resources.parent,
            "daemon_pid_file": str(resources.daemon_pid_file),
        },
    }
    facts = deadline.run(work_deadline, request)
    if time.monotonic() >= work_deadline:
        raise RemoteError("remote_archive_deadline_exceeded")
    if facts != {item.role: item.archive_digest for item in deployment.manifest.artifacts}:
        raise RemoteError("remote_archive_supervisor_unresolved")
    return facts


def _try_reuse_local_image(docker, expected, tag, layers, *, platform):
    try:
        if not archive_receipts.matches_image(docker, expected, expected, layers, platform=platform):
            return False
    except RemoteError:
        return False
    docker.command("image", "tag", expected, tag, supervised=True)
    if not archive_receipts.matches_image(docker, tag, expected, layers, platform=platform):
        raise RemoteError("remote_loaded_image_identity_mismatch")
    return True


def _publish_archive(directory_fd, name):
    os.replace(name + ".part", name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    os.fsync(directory_fd)


def _remove_stale_part(directory_fd, part):
    try:
        info = os.lstat(part, dir_fd=directory_fd)
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise RemoteError("remote_archive_file_not_private")
    os.unlink(part, dir_fd=directory_fd)


def _download_registry(source, artifact, credential, directory_fd, *, work_deadline, budget):
    if source.credential_id is not None:
        if not credential or credential.get("registry_host") != source.registry_host:
            raise RemoteError("remote_registry_access_denied")
    name = artifact.storage_id + ".tar"
    part = name + ".part"
    _remove_stale_part(directory_fd, part)
    created = False
    client = _OciRegistryClient(source, credential, work_deadline=work_deadline)
    try:
        with new_file(directory_fd, part) as output:
            created = True
            limits = ArtifactLimits()
            manifest = client.read_manifest(min(limits.max_json_bytes, source.max_bytes))
            if source.archive_layout is not None:
                descriptors, layers = _restore_with_layout(source, artifact, client, manifest, output)
            else:
                descriptors, layers = _assemble_oci_tar(source, artifact, client, manifest, output)
            sizes = _measure_layers(output, descriptors, layers, budget)
    except BaseException:
        if created:
            try:
                os.unlink(part, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        raise
    finally:
        client.close()
    _publish_archive(directory_fd, name)
    return descriptors, layers, sizes


def _download_with_resume(channel, operation, artifact, directory_fd, *, check_resources, work_deadline, budget):
    name = artifact.storage_id + ".tar"
    part = name + ".part"
    descriptor = os.open(part, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    with os.fdopen(descriptor, "r+b") as output:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise RemoteError("remote_archive_file_not_private")
        if info.st_size >= artifact.archive_bytes:
            output.truncate(0)
        for attempt, delay in enumerate(_TRANSFER_DELAYS):
            offset = os.fstat(descriptor).st_size
            if offset == artifact.archive_bytes:
                break
            if delay:
                if time.monotonic() + delay >= work_deadline:
                    raise RemoteError("remote_archive_deadline_exceeded")
                time.sleep(delay)
            if check_resources()["available_bytes"] < artifact.archive_bytes - offset:
                raise RemoteError("remote_archive_space_insufficient")
            output.seek(offset)
            try:
                channel.download(operation, artifact, output, resume_offset=offset, work_deadline=work_deadline)
            except RemoteChannelError as error:
                if error.code != "remote_archive_transfer_unknown" or attempt == len(_TRANSFER_DELAYS) - 1:
                    raise
                continue
            finally:
                # Retry only from bytes confirmed on disk, even when transport raises.
                output.flush()
                os.fsync(descriptor)
            break
        evidence = _verified_archive(output, artifact, budget)
    _publish_archive(directory_fd, name)
    return evidence


@contextmanager
def _node_archive(root, artifact):
    # Runner 和 Remote Agent 可以属于不同用户。逐级打开目录，只读访问获批编号下的普通文件。
    flags = os.O_PATH | os.O_NOFOLLOW
    with ExitStack() as stack:
        directory = None
        for part in ("/", *_absolute_parts(root)):
            directory = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            stack.callback(os.close, directory)
        stored = os.open(artifact.storage_id, flags | os.O_DIRECTORY, dir_fd=directory)
        stack.callback(os.close, stored)
        pinned = os.open("archive.oci.tar", flags, dir_fd=stored)
        stack.callback(os.close, pinned)
        info = os.fstat(pinned)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != artifact.archive_bytes:
            raise RemoteError("remote_archive_content_mismatch")
        if any(os.access(f"/proc/self/fd/{fd}", os.W_OK, effective_ids=True) for fd in (directory, stored, pinned)):
            raise RemoteError("remote_node_archive_writable")
        with open(f"/proc/self/fd/{pinned}", "rb") as source:
            yield source
            if file_shape(info) != file_shape(os.fstat(pinned)):
                raise RemoteError("remote_archive_content_mismatch")


def _copy_archive(source_file, directory_fd, artifact, budget, work_deadline):
    name = artifact.storage_id + ".tar"
    part = name + ".part"
    created = False
    try:
        with source_file as source:
            descriptor = os.open(part, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
            created = True
            with os.fdopen(descriptor, "w+b") as output:
                remaining = artifact.archive_bytes
                while remaining:
                    if time.monotonic() >= work_deadline:
                        raise RemoteError("remote_archive_deadline_exceeded")
                    block = source.read(min(65536, remaining))
                    if not block:
                        raise RemoteError("remote_archive_content_mismatch")
                    output.write(block)
                    remaining -= len(block)
                output.flush()
                evidence = _verified_archive(output, artifact, budget)
                os.fsync(descriptor)
    except _UNUSABLE_ARCHIVE:
        if created:
            os.unlink(part, dir_fd=directory_fd)
        raise
    _publish_archive(directory_fd, name)
    return evidence


def _verified_archive(stream, artifact, budget):
    descriptors, layers = archive_receipts.verify_archive(stream, artifact)
    return descriptors, layers, _measure_layers(stream, descriptors, layers, budget)


def _measure_layers(stream, descriptors, layers, budget):
    sizes, total = [], 0
    stream.seek(0)
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for descriptor, expected in zip(descriptors, layers):
            size = descriptor.size_bytes
            if descriptor.media_type in _GZIP_LAYER_MEDIA_TYPES:
                size, digest = 0, hashlib.sha256()
                with _layer(archive, descriptor) as source:
                    while block := source.read(65536):
                        size += len(block)
                        if total + size > budget:
                            raise RemoteError("remote_unpack_bound_exceeded")
                        digest.update(block)
                if "sha256:" + digest.hexdigest() != expected:
                    raise RemoteError("remote_archive_content_mismatch")
            total += size
            if total > budget:
                raise RemoteError("remote_unpack_bound_exceeded")
            sizes.append(size)
    return sizes


def _prepare_archive(
    channel,
    operation,
    artifact,
    directory_fd,
    previous_fd,
    *,
    node_root,
    registry_source,
    registry_credential,
    check_resources,
    work_deadline,
    budget,
):
    if registry_source is not None:
        required_bytes = min(registry_source.max_bytes, artifact.archive_bytes)
        if check_resources()["available_bytes"] < required_bytes:
            raise RemoteError("remote_archive_space_insufficient")
        return _download_registry(
            registry_source, artifact, registry_credential, directory_fd,
            work_deadline=work_deadline, budget=budget,
        ), False
    name = artifact.storage_id + ".tar"
    try:
        with archive_receipts.private_file(directory_fd, name, artifact.archive_bytes) as stream:
            return _verified_archive(stream, artifact, budget), True
    except _UNUSABLE_ARCHIVE:
        pass
    if previous_fd is not None and check_resources()["available_bytes"] >= artifact.archive_bytes:
        previous = archive_receipts.private_file(previous_fd, name, artifact.archive_bytes)
        try:
            return _copy_archive(previous, directory_fd, artifact, budget, work_deadline), True
        except _UNUSABLE_ARCHIVE:
            pass
    if node_root is not None:
        if check_resources()["available_bytes"] < artifact.archive_bytes:
            raise RemoteError("remote_archive_space_insufficient")
        source = _node_archive(node_root, artifact)
        return _copy_archive(source, directory_fd, artifact, budget, work_deadline), True
    return _download_with_resume(
        channel, operation, artifact, directory_fd,
        check_resources=check_resources, work_deadline=work_deadline, budget=budget,
    ), False


def _previous_matches_service(previous_completion, artifact, mode, route_store_id, route_runner_id) -> bool:
    if previous_completion is None:
        return False
    if previous_completion.get("archives", {}).get(artifact.role) != artifact.archive_digest:
        return False
    prev_routes = previous_completion.get("artifact_routes")
    if isinstance(prev_routes, dict):
        prev_route = prev_routes.get(artifact.role)
        if not isinstance(prev_route, dict):
            return False
        return (
            prev_route.get("mode") == mode
            and prev_route.get("archive_store_id") == route_store_id
            and prev_route.get("runner_id") == route_runner_id
            and prev_route.get("storage_id") == artifact.storage_id
            and prev_route.get("archive_digest") == artifact.archive_digest
        )
    if mode == "node_local":
        return route_store_id is not None and previous_completion.get("archive_store_id") == route_store_id
    if mode == "hub_pull":
        return previous_completion.get("archive_store_id") is None
    return False


def prepare(
    channel,
    docker,
    deployment,
    directory,
    *,
    check_resources,
    work_deadline,
    previous_completion=None,
    node_root=None,
    archive_store_id=None,
    node_runner_id=None,
    registry_credentials: dict[str, dict] | None = None,
):
    artifacts = list(deployment.manifest.artifacts)
    sources_by_role = {src.role: src for src in getattr(deployment.plan, "registry_sources", ())}
    routes_by_role = archive_receipts.planned_artifact_routes(deployment)
    expected_runner_id = node_runner_id if node_runner_id is not None else os.environ.get("CLOUDHELM_ARCHIVE_RUNNER_ID")
    manifest_store_id = getattr(deployment.manifest, "archive_store_id", None)
    manifest_runner_id = getattr(deployment.manifest, "node_runner_id", None)

    service_bindings: dict[str, tuple[str, str | None, str | None]] = {}
    for artifact in artifacts:
        if artifact.storage_id != "oci-" + artifact.archive_digest.removeprefix("sha256:"):
            raise RemoteError("remote_archive_content_mismatch")
        mode, route_store_id, route_runner_id = archive_receipts.service_route_binding(
            deployment, artifact, routes_by_role, sources_by_role,
        )
        if mode == "node_local":
            if not node_root:
                raise RemoteError("remote_artifact_store_unavailable")
            if not route_store_id or archive_store_id != route_store_id:
                raise RemoteError("remote_archive_store_mismatch")
            if expected_runner_id is not None and route_runner_id is not None and expected_runner_id != route_runner_id:
                raise RemoteError("remote_archive_store_mismatch")
            if (
                manifest_store_id is not None
                and route_store_id == manifest_store_id
                and manifest_runner_id is not None
                and route_runner_id is not None
                and route_runner_id != manifest_runner_id
            ):
                raise RemoteError("remote_archive_store_mismatch")
        elif mode == "hub_pull":
            if route_store_id is not None or route_runner_id is not None:
                raise RemoteError("remote_archive_store_mismatch")
        service_bindings[artifact.role] = (mode, route_store_id, route_runner_id)

    if sources_by_role:
        # 先拉取并校验所有外部 Registry 源，避免鉴权失败前修改本机标签。
        artifacts = sorted(artifacts, key=lambda item: item.role not in sources_by_role)
    platform = getattr(deployment.plan, "platform", "linux/amd64")
    budget = deployment.plan.configuration.resources.disk_bytes
    tags = archive_receipts.local_tags(deployment)
    manifest_identity = deployment.plan.docker_identity_kind == "oci_manifest"
    pending, unpacked = [], []
    operation = deployment.operation_id
    creds = registry_credentials or {}

    with archive_receipts.operation_directory(operation, directory) as directory_fd, ExitStack() as stack:
        previous_fd = None
        if previous_completion is not None:
            previous_operation = previous_completion.get("operation_id")
            if isinstance(previous_operation, str) and previous_operation:
                try:
                    previous_fd = stack.enter_context(archive_receipts.operation_directory(
                        previous_operation, directory.parent / previous_operation))
                    archive_receipts.verify_receipt(previous_fd, previous_completion)
                except (OSError, ArtifactContentError, RemoteError):
                    previous_fd = None
        shared = {}
        for artifact in artifacts:
            if artifact.storage_id in shared:
                continue
            mode, route_store_id, route_runner_id = service_bindings[artifact.role]
            source = sources_by_role.get(artifact.role) if mode == "registry" else None
            cred = creds.get(source.credential_id) if (source is not None and source.credential_id) else None
            matches_previous = previous_fd is not None and _previous_matches_service(
                previous_completion, artifact, mode, route_store_id, route_runner_id,
            )
            (descriptors, layers, sizes), existing = _prepare_archive(
                channel, operation, artifact, directory_fd, previous_fd if matches_previous else None,
                node_root=node_root if mode == "node_local" else None,
                registry_source=source, registry_credential=cred,
                check_resources=check_resources, work_deadline=work_deadline,
                budget=budget - sum(unpacked),
            )
            expected = artifact.manifest_digest if manifest_identity else artifact.config_digest
            tag = tags[artifact.role]
            shared[artifact.storage_id] = (artifact, tag, expected, layers)
            if existing:
                check_resources()
                if _try_reuse_local_image(docker, expected, tag, layers, platform=platform):
                    continue
            pending.append((artifact, source, descriptors, layers, expected, tag, sizes))
            unpacked.append(sum(sizes))

        if pending:
            required = sum(unpacked) + max(unpacked) + sum(item[0].archive_bytes for item in pending)
            if required > check_resources()["available_bytes"]:
                raise RemoteError("remote_load_coexistence_space_insufficient")
        for artifact, source, descriptors, layers, expected, tag, sizes in pending:
            check_resources()
            limit = max(artifact.archive_bytes, source.max_bytes) if source is not None else artifact.archive_bytes
            with archive_receipts.private_file(directory_fd, artifact.storage_id + ".tar", limit) as stream:
                if manifest_identity:
                    docker.command("image", "load", "--quiet", stdin=stream, timeout=120, supervised=True)
                    docker.command("image", "tag", expected, tag, supervised=True)
                else:
                    _load_classic(docker, directory, artifact, stream, descriptors, sizes, tag)
            if not archive_receipts.matches_image(docker, tag, expected, layers, platform=platform):
                raise RemoteError("remote_loaded_image_identity_mismatch")
        for artifact in artifacts:
            origin, original, expected, layers = shared[artifact.storage_id]
            if origin.role == artifact.role:
                continue
            tag = tags[artifact.role]
            check_resources()
            docker.command("image", "tag", original, tag, supervised=True)
            if not archive_receipts.matches_image(docker, tag, expected, layers, platform=platform):
                raise RemoteError("remote_loaded_image_identity_mismatch")
    return {item.role: item.archive_digest for item in artifacts}


def _load_classic(docker, directory, artifact, stream, descriptors, sizes, tag):
    converted = directory / (artifact.role + ".docker.tar")
    layers = [str(index) + "/layer.tar" for index in range(len(sizes))]
    index = json.dumps([{"Config": "config.json", "RepoTags": [tag], "Layers": layers}], separators=(",", ":")).encode("utf-8")
    descriptor = os.open(converted, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output, tarfile.open(fileobj=output, mode="w|") as target, tarfile.open(fileobj=stream, mode="r:") as source:
        config = source.extractfile("blobs/sha256/" + artifact.config_digest[7:]).read(1024 * 1024 + 1)
        if len(config) > 1024 * 1024:
            raise RemoteError("remote_image_config_too_large")
        _member(target, "manifest.json", len(index), io.BytesIO(index))
        _member(target, "config.json", len(config), io.BytesIO(config))
        for name, layer, size in zip(layers, descriptors, sizes):
            with _layer(source, layer) as blob:
                _member(target, name, size, blob)
    with converted.open("rb") as loaded:
        docker.command("image", "load", "--quiet", stdin=loaded, timeout=120, supervised=True)
    converted.unlink(missing_ok=True)
