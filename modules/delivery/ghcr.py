"""单个 OCI 归档获批后才能推送。拉取时按原始字节重建并校验归档。"""

import base64
import io
import json
import re
import tarfile
import tempfile
import zlib
from typing import BinaryIO

from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.oci_archive import inspect_oci_archive
from modules.delivery.ghcr_registry import GhcrCredential, GhcrError, Registry
from packages.contracts.p1.build_artifacts import ArtifactContent, ArtifactLimits
from packages.contracts.p1.build_records import BuildArtifactRecord, build_artifact_record
from packages.contracts.p1.ghcr import GhcrImage, GhcrUploadApproval
from packages.contracts.p1.workspace_git import content_digest

_LIMITS = ArtifactLimits()
_MAX_LAYOUT = 1024 * 1024
_INLINE = ("oci-layout", "index.json")


def _check_archive(stream: BinaryIO, artifact: BuildArtifactRecord):
    try:
        content = inspect_oci_archive(stream, _LIMITS)
    except ArtifactContentError:
        raise GhcrError("ghcr_archive_invalid") from None
    if build_artifact_record(artifact.role, content) != artifact:
        raise GhcrError("ghcr_artifact_mismatch")
    return content


def _archive_layout(stream: BinaryIO) -> str:
    # 保留原 tar 头，避免重新编码时改变权限、时间、成员顺序或 index.json 的空白。
    raw = bytearray()
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for entry in archive:
            size = tarfile.BLOCKSIZE + (entry.size if entry.name in _INLINE else 0)
            if len(raw) + size > _MAX_LAYOUT:
                raise GhcrError("ghcr_layout_too_large")
            stream.seek(entry.offset)
            raw.extend(stream.read(size))
    stream.seek(0)
    return base64.b64encode(zlib.compress(raw)).decode("ascii")


def ghcr_image_from_archive(stream: BinaryIO, *, project_id: str, repository: str,
                            artifact: BuildArtifactRecord, pull_identity: str, max_bytes: int) -> GhcrImage:
    """准备待批准的引用，只读本机归档，不连接 Registry。"""
    _check_archive(stream, artifact)
    return GhcrImage(project_id=project_id, repository=repository, artifact=artifact,
                     pull_identity=pull_identity, max_bytes=max_bytes, archive_layout=_archive_layout(stream))


def push_ghcr_image(approval: GhcrUploadApproval, push: GhcrCredential, stream: BinaryIO) -> None:
    """仅接收制品库已停止写入的文件。上传响应丢失后由拉取作业查原摘要。"""
    image = approval.image
    content = _check_archive(stream, image.artifact)
    if _archive_layout(stream) != image.archive_layout:
        raise GhcrError("ghcr_layout_mismatch")
    registry = Registry(image, push, push_identity=approval.push_identity)
    stored = registry.read_manifest(_LIMITS.max_json_bytes)
    if stored is not None:
        if content_digest(stored) != content.manifest.digest:
            raise GhcrError("ghcr_manifest_mismatch")
        return
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        for item in dict.fromkeys((content.config, *content.layers)):
            with archive.extractfile("blobs/sha256/" + item.digest[7:]) as source:
                registry.upload_blob(item, source)
        with archive.extractfile("blobs/sha256/" + content.manifest.digest[7:]) as source:
            registry.upload_manifest(source.read(), content.manifest.digest)


def _restore(image: GhcrImage, registry: Registry, manifest: bytes, output: BinaryIO):
    artifact = image.artifact
    if content_digest(manifest) != artifact.manifest_digest:
        raise GhcrError("ghcr_manifest_mismatch")
    data = json.loads(manifest)
    if data["config"]["digest"] != artifact.config_digest:
        raise GhcrError("ghcr_config_mismatch")
    sizes = {item["digest"]: item["size"] for item in (data["config"], *data["layers"])}
    decoder = zlib.decompressobj()
    layout = io.BytesIO(decoder.decompress(base64.b64decode(image.archive_layout, validate=True), _MAX_LAYOUT))
    if not decoder.eof or decoder.unused_data:
        raise GhcrError("ghcr_layout_invalid")
    output.seek(0)
    output.truncate()
    while header := layout.read(tarfile.BLOCKSIZE):
        entry = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        padding = -entry.size % tarfile.BLOCKSIZE
        if entry.size < 0 or output.tell() + entry.size + padding + 3 * tarfile.BLOCKSIZE > artifact.archive_bytes:
            raise GhcrError("ghcr_layout_invalid")
        output.write(header)
        if entry.name in _INLINE:
            output.write(layout.read(entry.size))
        elif entry.isdir() and entry.size == 0:
            continue
        elif entry.name == "blobs/sha256/" + artifact.manifest_digest[7:]:
            if entry.size != len(manifest):
                raise GhcrError("ghcr_manifest_mismatch")
            output.write(manifest)
        else:
            match = re.fullmatch(r"blobs/sha256/([a-f0-9]{64})", entry.name)
            if not match or sizes.pop("sha256:" + match[1], None) != entry.size:
                raise GhcrError("ghcr_blob_not_approved")
            registry.download_blob("sha256:" + match[1], entry.size, output)
        output.write(bytes(padding))
    while output.tell() < artifact.archive_bytes:
        output.write(bytes(min(artifact.archive_bytes - output.tell(), 65536)))
    return _check_archive(output, artifact)


def download_ghcr_image(image: GhcrImage, pull: GhcrCredential, output: BinaryIO) -> ArtifactContent:
    """写入调用方独占的可读写临时文件，返回已核对的归档信息供导入使用。"""
    registry = Registry(image, pull)
    manifest = registry.read_manifest(min(_LIMITS.max_json_bytes, image.artifact.archive_bytes))
    if manifest is None:
        raise GhcrError("ghcr_manifest_missing")
    try:
        return _restore(image, registry, manifest, output)
    except (KeyError, TypeError, ValueError, RecursionError, tarfile.TarError, zlib.error):
        raise GhcrError("ghcr_archive_invalid") from None


def verify_ghcr_image(image: GhcrImage, pull: GhcrCredential) -> bool:
    """只查询原清单和它引用的内容。仅清单返回 404 时报告未找到。"""
    with tempfile.TemporaryFile() as output:
        try:
            download_ghcr_image(image, pull, output)
        except GhcrError as error:
            if error.code == "ghcr_manifest_missing":
                return False
            raise
    return True
