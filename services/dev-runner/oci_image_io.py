"""Generic OCI image archive normalization, loading, and export helpers."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tarfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.oci_archive import inspect_oci_archive
from packages.contracts.p1.build_artifacts import (
    ArtifactContent,
    ArtifactLimits,
    MAX_ARCHIVE_BYTES,
    MAX_JSON_BYTES,
    MAX_LAYERS,
    MAX_MEMBERS,
    OCI_CONFIG,
    OCI_LAYER,
    OCI_LAYER_GZIP,
    OCI_MANIFEST,
)

from .artifact_environment_docker import docker, engine
from .toolchain import ProbeFailure

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_LAYERS = {OCI_LAYER, OCI_LAYER_GZIP}

DOCKER_MANIFEST_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_MANIFEST_V2 = "application/vnd.docker.distribution.manifest.v2+json"
DOCKER_CONFIG_V1 = "application/vnd.docker.container.image.v1+json"
DOCKER_LAYER_GZIP = "application/vnd.docker.image.rootfs.diff.tar.gzip"
DOCKER_LAYER = "application/vnd.docker.image.rootfs.diff.tar"

_INDEX_MEDIA_TYPES = {OCI_INDEX, DOCKER_MANIFEST_LIST}
_MANIFEST_MEDIA_TYPES = {OCI_MANIFEST, DOCKER_MANIFEST_V2}
_CONFIG_MEDIA_TYPES = {OCI_CONFIG, DOCKER_CONFIG_V1}
_LAYER_MEDIA_TYPE_MAP = {
    OCI_LAYER: OCI_LAYER,
    OCI_LAYER_GZIP: OCI_LAYER_GZIP,
    DOCKER_LAYER: OCI_LAYER,
    DOCKER_LAYER_GZIP: OCI_LAYER_GZIP,
}
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_IMAGE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,511}$")
_PLATFORM_ARCH = {"linux/amd64": "amd64", "linux/arm64": "arm64"}

MAX_EXPORT_BYTES = MAX_ARCHIVE_BYTES
_OCI_LAYOUT_BYTES = b'{"imageLayoutVersion":"1.0.0"}'


def platform_arch(platform: str) -> str:
    """Convert a supported BuildPlatform string to its OCI architecture name."""
    arch = _PLATFORM_ARCH.get(platform)
    if arch is None:
        raise ProbeFailure("oci_image_platform_unsupported")
    return arch


def open_new_file(path: Path):
    return os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600),
        "wb",
    )


def write_tar_member(target: tarfile.TarFile, name: str, size: int, source) -> None:
    member = tarfile.TarInfo(name)
    member.size = size
    member.mode = 0o400
    member.mtime = 0
    member.uid = 0
    member.gid = 0
    member.uname = ""
    member.gname = ""
    target.addfile(member, source)


# Compatibility aliases used by scripts/p4_delivery_images.py.
_new_file = open_new_file
_tar_member = write_tar_member


def _valid_annotations(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and len(value) <= 128
        and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
    )


def _platform_matches(platform_obj: Any, expected_platform: str) -> bool:
    if not isinstance(platform_obj, dict):
        return False
    arch = platform_arch(expected_platform)
    if platform_obj.get("os") != "linux" or platform_obj.get("architecture") != arch:
        return False
    variant = platform_obj.get("variant")
    if variant is None or variant == "":
        return True
    return arch == "arm64" and variant == "v8"


def _is_attestation_descriptor(descriptor: dict[str, Any]) -> bool:
    annotations = descriptor.get("annotations")
    if isinstance(annotations, dict):
        if annotations.get("vnd.docker.reference.type") == "attestation-manifest":
            return True
        if "io.containerd.manifest.subject" in annotations:
            return True
    platform_obj = descriptor.get("platform")
    if isinstance(platform_obj, dict) and (
        platform_obj.get("os") == "unknown" or platform_obj.get("architecture") == "unknown"
    ):
        return True
    return False


def _load_tar_entries(source: tarfile.TarFile) -> dict[str, tarfile.TarInfo]:
    members = source.getmembers()
    if len(members) > MAX_MEMBERS:
        raise ProbeFailure("oci_archive_members_limit_exceeded")
    entries: dict[str, tarfile.TarInfo] = {}
    for item in members:
        if not item.isfile():
            continue
        name = item.name.removeprefix("./")
        parts = name.split("/")
        if not name or name.startswith("/") or "\\" in name or any(p in {"", ".", ".."} for p in parts):
            continue
        if name in entries:
            raise ProbeFailure("oci_archive_duplicate_member")
        entries[name] = item
    return entries


def _read_json_entry(source: tarfile.TarFile, entry: tarfile.TarInfo, *, expected_digest: str | None = None) -> tuple[bytes, dict[str, Any]]:
    if entry.size < 0 or entry.size > MAX_JSON_BYTES:
        raise ProbeFailure("oci_archive_json_too_large")
    extracted = source.extractfile(entry)
    if extracted is None:
        raise ProbeFailure("oci_archive_member_unreadable")
    with extracted:
        raw = extracted.read(MAX_JSON_BYTES + 1)
    if len(raw) != entry.size:
        raise ProbeFailure("oci_archive_member_size_mismatch")
    if expected_digest is not None and "sha256:" + hashlib.sha256(raw).hexdigest() != expected_digest:
        raise ProbeFailure("oci_archive_blob_digest_mismatch")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise ProbeFailure("oci_archive_json_invalid") from None
    if not isinstance(parsed, dict):
        raise ProbeFailure("oci_archive_json_object_required")
    return raw, parsed


def _read_blob_json(source: tarfile.TarFile, entries: dict[str, tarfile.TarInfo], descriptor: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    digest = descriptor.get("digest")
    size = descriptor.get("size")
    if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
        raise ProbeFailure("oci_archive_descriptor_digest_invalid")
    if type(size) is not int or size < 0 or size > MAX_JSON_BYTES:
        raise ProbeFailure("oci_archive_descriptor_size_invalid")
    entry = entries.get("blobs/sha256/" + digest[7:])
    if entry is None or entry.size != size:
        raise ProbeFailure("oci_archive_blob_missing")
    return _read_json_entry(source, entry, expected_digest=digest)


def _check_blob_present(entries: dict[str, tarfile.TarInfo], digest: str, size: int) -> tuple[str, tarfile.TarInfo]:
    if not _DIGEST_RE.fullmatch(digest) or type(size) is not int or size < 0 or size > MAX_EXPORT_BYTES:
        raise ProbeFailure("oci_archive_blob_descriptor_invalid")
    name = "blobs/sha256/" + digest[7:]
    entry = entries.get(name)
    if entry is None or not entry.isfile() or entry.size != size:
        raise ProbeFailure("oci_archive_blob_missing")
    return name, entry


def _collect_platform_manifests(
    source: tarfile.TarFile,
    entries: dict[str, tarfile.TarInfo],
    index_obj: dict[str, Any],
    *,
    expected_platform: str,
    depth: int,
    found: dict[str, tuple[dict[str, Any], bytes, dict[str, Any], dict[str, Any]]],
) -> None:
    if depth > 4:
        raise ProbeFailure("oci_archive_index_nesting_too_deep")
    manifests = index_obj.get("manifests")
    if not isinstance(manifests, list):
        raise ProbeFailure("oci_archive_index_manifests_invalid")
    for item in manifests:
        if not isinstance(item, dict) or _is_attestation_descriptor(item):
            continue
        media_type = item.get("mediaType")
        if media_type in _INDEX_MEDIA_TYPES:
            _, nested = _read_blob_json(source, entries, item)
            _collect_platform_manifests(
                source, entries, nested, expected_platform=expected_platform, depth=depth + 1, found=found,
            )
            continue
        if media_type not in _MANIFEST_MEDIA_TYPES:
            continue
        if "platform" in item and not _platform_matches(item["platform"], expected_platform):
            continue
        raw_manifest, manifest_obj = _read_blob_json(source, entries, item)
        if manifest_obj.get("schemaVersion") != 2:
            continue
        config_desc = manifest_obj.get("config")
        raw_layers = manifest_obj.get("layers")
        if (
            not isinstance(config_desc, dict)
            or config_desc.get("mediaType") not in _CONFIG_MEDIA_TYPES
            or not isinstance(raw_layers, list)
            or len(raw_layers) > MAX_LAYERS
        ):
            continue
        if any(not isinstance(layer, dict) or layer.get("mediaType") not in _LAYER_MEDIA_TYPE_MAP for layer in raw_layers):
            continue
        _, config_obj = _read_blob_json(source, entries, config_desc)
        if not _platform_matches(config_obj, expected_platform):
            continue
        found.setdefault(item["digest"], (item, raw_manifest, manifest_obj, config_obj))


def _is_strict_oci_descriptor(desc: dict[str, Any], allowed_media_types: set[str]) -> bool:
    if not isinstance(desc, dict) or set(desc) - {"mediaType", "digest", "size", "annotations"}:
        return False
    if desc.get("mediaType") not in allowed_media_types:
        return False
    if not isinstance(desc.get("digest"), str) or not _DIGEST_RE.fullmatch(desc["digest"]):
        return False
    if type(desc.get("size")) is not int or not 0 <= desc["size"] <= MAX_EXPORT_BYTES:
        return False
    if "annotations" in desc and not _valid_annotations(desc["annotations"]):
        return False
    return True


def _has_no_duplicate_json_keys(raw: bytes) -> bool:
    def check_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_key")
            result[key] = value
        return result

    try:
        json.loads(raw.decode("utf-8"), object_pairs_hook=check_pairs)
        return True
    except (UnicodeError, ValueError):
        return False


def _normalize_descriptor(desc: dict[str, Any], target_media_type: str) -> dict[str, Any]:
    digest = desc.get("digest")
    size = desc.get("size")
    if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
        raise ProbeFailure("oci_archive_descriptor_digest_invalid")
    if type(size) is not int or not 0 <= size <= MAX_EXPORT_BYTES:
        raise ProbeFailure("oci_archive_descriptor_size_invalid")
    normalized: dict[str, Any] = {"mediaType": target_media_type, "digest": digest, "size": size}
    if "annotations" in desc and _valid_annotations(desc["annotations"]):
        normalized["annotations"] = dict(desc["annotations"])
    return normalized


def _normalize_manifest_bytes(raw_manifest: bytes, manifest_obj: dict[str, Any]) -> tuple[bytes, dict[str, Any], bool]:
    config_desc = manifest_obj["config"]
    layers_desc = manifest_obj["layers"]
    strict_oci = (
        manifest_obj.get("schemaVersion") == 2
        and manifest_obj.get("mediaType") == OCI_MANIFEST
        and not (set(manifest_obj) - {"schemaVersion", "mediaType", "config", "layers", "annotations"})
        and ("annotations" not in manifest_obj or _valid_annotations(manifest_obj["annotations"]))
        and _is_strict_oci_descriptor(config_desc, {OCI_CONFIG})
        and all(_is_strict_oci_descriptor(layer, OCI_LAYERS) for layer in layers_desc)
        and _has_no_duplicate_json_keys(raw_manifest)
    )
    if strict_oci:
        return raw_manifest, manifest_obj, False

    normalized: dict[str, Any] = {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": _normalize_descriptor(config_desc, OCI_CONFIG),
        "layers": [
            _normalize_descriptor(layer, _LAYER_MEDIA_TYPE_MAP[layer["mediaType"]])
            for layer in layers_desc
        ],
    }
    if "annotations" in manifest_obj and _valid_annotations(manifest_obj["annotations"]):
        normalized["annotations"] = dict(manifest_obj["annotations"])
    encoded = json.dumps(normalized, separators=(",", ":")).encode("utf-8")
    return encoded, normalized, True


def _copy_verified_blob(
    source: tarfile.TarFile,
    target: tarfile.TarFile,
    name: str,
    entry: tarfile.TarInfo,
    expected_digest: str,
) -> None:
    extracted = source.extractfile(entry)
    if extracted is None:
        raise ProbeFailure("oci_archive_blob_unreadable")
    digest = hashlib.sha256()

    class _HashingReader:
        def __init__(self, wrapped):
            self._wrapped = wrapped
            self.read_bytes = 0

        def read(self, size: int = -1) -> bytes:
            chunk = self._wrapped.read(size)
            if chunk:
                self.read_bytes += len(chunk)
                digest.update(chunk)
            return chunk

    reader = _HashingReader(extracted)
    with extracted:
        write_tar_member(target, name, entry.size, reader)
    if reader.read_bytes != entry.size or "sha256:" + digest.hexdigest() != expected_digest:
        raise ProbeFailure("oci_archive_blob_digest_mismatch")


def normalize_oci_archive(
    source_path: Path,
    target_path: Path,
    *,
    expected_platform: str,
) -> dict[str, Any]:
    """Strip Docker extras/attestations/foreign platforms and emit a strict single-manifest OCI tar."""
    arch = platform_arch(expected_platform)
    try:
        with tarfile.open(source_path, "r:") as source:
            entries = _load_tar_entries(source)
            index_entry = entries.get("index.json")
            if index_entry is None:
                raise ProbeFailure("oci_archive_index_missing")
            _, root_index = _read_json_entry(source, index_entry)
            found: dict[str, tuple[dict[str, Any], bytes, dict[str, Any], dict[str, Any]]] = {}
            _collect_platform_manifests(
                source, entries, root_index, expected_platform=expected_platform, depth=0, found=found,
            )
            if not found:
                raise ProbeFailure("oci_archive_platform_manifest_missing")
            if len(found) > 1:
                raise ProbeFailure("oci_archive_platform_manifest_ambiguous")

            _, raw_manifest, manifest_obj, _ = next(iter(found.values()))
            manifest_bytes, normalized_manifest, converted = _normalize_manifest_bytes(raw_manifest, manifest_obj)
            manifest_digest = "sha256:" + hashlib.sha256(manifest_bytes).hexdigest()
            manifest_desc = {
                "mediaType": OCI_MANIFEST,
                "digest": manifest_digest,
                "size": len(manifest_bytes),
                "platform": {"os": "linux", "architecture": arch},
            }
            index_bytes = json.dumps(
                {"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": [manifest_desc]},
                separators=(",", ":"),
            ).encode("utf-8")

            blobs_to_copy = [normalized_manifest["config"], *normalized_manifest["layers"]]
            blob_entries = [_check_blob_present(entries, item["digest"], item["size"]) for item in blobs_to_copy]

            with open_new_file(target_path) as output:
                with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as target:
                    write_tar_member(target, "oci-layout", len(_OCI_LAYOUT_BYTES), io.BytesIO(_OCI_LAYOUT_BYTES))
                    write_tar_member(target, "index.json", len(index_bytes), io.BytesIO(index_bytes))
                    written: set[str] = set()
                    manifest_blob_name = "blobs/sha256/" + manifest_digest[7:]
                    write_tar_member(target, manifest_blob_name, len(manifest_bytes), io.BytesIO(manifest_bytes))
                    written.add(manifest_blob_name)
                    for item, (blob_name, entry) in zip(blobs_to_copy, blob_entries, strict=True):
                        if blob_name in written:
                            continue
                        _copy_verified_blob(source, target, blob_name, entry, item["digest"])
                        written.add(blob_name)
                output.flush()
                os.fsync(output.fileno())

        with target_path.open("rb") as verify_stream:
            receipt = inspect_oci_archive(
                verify_stream,
                ArtifactLimits(max_archive_bytes=MAX_EXPORT_BYTES),
                expected_platform=expected_platform,
            )
    except ArtifactContentError as error:
        target_path.unlink(missing_ok=True)
        raise ProbeFailure("oci_archive_normalization_invalid", detail=str(error)) from None
    except BaseException:
        target_path.unlink(missing_ok=True)
        raise

    return {
        "platform": receipt.platform,
        "archive_digest": receipt.archive_digest,
        "archive_bytes": receipt.archive_bytes,
        "manifest_digest": receipt.manifest.digest,
        "manifest_size": receipt.manifest.size_bytes,
        "config_digest": receipt.config.digest,
        "config_size": receipt.config.size_bytes,
        "layer_digests": [layer.digest for layer in receipt.layers],
        "media_types_converted": converted,
    }


def filtered_export(
    source_path: Path,
    target_path: Path,
    manifest: dict[str, Any],
    *,
    platform: str = "linux/amd64",
) -> None:
    """Keep only one pinned OCI manifest graph from a Docker save tar."""
    arch = platform_arch(platform)
    try:
        with tarfile.open(source_path, "r:") as source, open_new_file(target_path) as output:
            entries = _load_tar_entries(source)
            manifest_name, manifest_entry = _check_blob_present(entries, manifest["digest"], manifest["size"])
            _, manifest_obj = _read_json_entry(source, manifest_entry, expected_digest=manifest["digest"])
            if manifest_obj.get("schemaVersion") != 2 or manifest_obj.get("mediaType") != OCI_MANIFEST:
                raise ProbeFailure("oci_archive_manifest_invalid")
            config = manifest_obj.get("config")
            layers = manifest_obj.get("layers", [])
            if (
                not _is_strict_oci_descriptor(config, {OCI_CONFIG})
                or not isinstance(layers, list)
                or len(layers) > MAX_LAYERS
                or not all(_is_strict_oci_descriptor(layer, OCI_LAYERS) for layer in layers)
            ):
                raise ProbeFailure("oci_archive_manifest_descriptors_invalid")
            index_bytes = json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": OCI_INDEX,
                    "manifests": [
                        {
                            "mediaType": OCI_MANIFEST,
                            "digest": manifest["digest"],
                            "size": manifest["size"],
                            "platform": {"os": "linux", "architecture": arch},
                        }
                    ],
                },
                separators=(",", ":"),
            ).encode("utf-8")
            with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as target:
                write_tar_member(target, "oci-layout", len(_OCI_LAYOUT_BYTES), io.BytesIO(_OCI_LAYOUT_BYTES))
                write_tar_member(target, "index.json", len(index_bytes), io.BytesIO(index_bytes))
                written: set[str] = set()
                for descriptor in (manifest, config, *layers):
                    blob_name, entry = _check_blob_present(entries, descriptor["digest"], descriptor["size"])
                    if blob_name in written:
                        continue
                    _copy_verified_blob(source, target, blob_name, entry, descriptor["digest"])
                    written.add(blob_name)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        target_path.unlink(missing_ok=True)
        raise


_filtered_export = filtered_export


def load_oci_archive(store: ArtifactStore, receipt: ArtifactContent) -> dict[str, Any]:
    """Load a verified OCI archive into the active Docker daemon and confirm its identity."""
    arch = platform_arch(receipt.platform)
    with store.open_archive(receipt.storage_id) as stream:
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            extracted = archive.extractfile("blobs/sha256/" + receipt.config.digest[7:])
            if extracted is None:
                raise ProbeFailure("artifact_environment_loaded_image_identity_mismatch")
            with extracted as configuration:
                expected = json.load(configuration)
        stream.seek(0)
        docker("image", "load", "--quiet", stdin=stream, timeout=180)
    actual = engine("GET", "/images/" + receipt.manifest.digest + "/json")
    keys = (
        "User", "Cmd", "Entrypoint", "WorkingDir", "Env",
        "ExposedPorts", "Labels", "Volumes", "Healthcheck", "StopSignal",
    )
    actual_cfg = actual.get("Config") or {}
    expected_cfg = expected.get("config") or {}
    actual_layers = (actual.get("RootFS") or {}).get("Layers") or []
    expected_layers = (expected.get("rootfs") or {}).get("diff_ids") or []
    if (
        actual.get("Id") != receipt.manifest.digest
        or actual.get("Os") != "linux"
        or actual.get("Architecture") != arch
        or (actual.get("Descriptor") or {}).get("digest") != receipt.manifest.digest
        or actual_layers != expected_layers
        or any((actual_cfg.get(key) or None) != (expected_cfg.get(key) or None) for key in keys)
    ):
        raise ProbeFailure("artifact_environment_loaded_image_identity_mismatch")
    return {
        "archive_digest": receipt.archive_digest,
        "manifest_digest": receipt.manifest.digest,
        "config_digest": receipt.config.digest,
        "oci_config_image_id": receipt.image_id,
        "actual_image_id": actual["Id"],
        "docker_identity_kind": "oci_manifest",
        "rootfs_diff_ids_and_runtime_configuration_verified": True,
        "platform": receipt.platform,
    }


def _inspect_local_image(client, image_ref: str, *, platform: str) -> dict[str, Any] | None:
    arch = platform_arch(platform)
    result = client.run("image", "inspect", f"--platform={platform}", image_ref, "--format", "{{json .}}", required=False)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        info = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(info, dict) or info.get("Os") != "linux" or info.get("Architecture") != arch:
        return None
    return info


def _verify_pinned_digest(client, image_ref: str, platform_info: dict[str, Any]) -> None:
    if "@" not in image_ref:
        return
    expected_digest = image_ref.rsplit("@", 1)[1]
    if not _DIGEST_RE.fullmatch(expected_digest):
        raise ProbeFailure("oci_image_reference_digest_invalid")
    observed: set[str] = set()
    for candidate in (platform_info.get("Id"), (platform_info.get("Descriptor") or {}).get("digest")):
        if isinstance(candidate, str):
            observed.add(candidate)
    for repo_digest in platform_info.get("RepoDigests") or ():
        if isinstance(repo_digest, str) and "@" in repo_digest:
            observed.add(repo_digest.rsplit("@", 1)[1])
    if expected_digest not in observed:
        top = client.run("image", "inspect", image_ref, "--format", "{{json .}}", required=False)
        if top.returncode == 0 and top.stdout.strip():
            try:
                top_info = json.loads(top.stdout)
                if isinstance(top_info, dict):
                    for candidate in (top_info.get("Id"), (top_info.get("Descriptor") or {}).get("digest")):
                        if isinstance(candidate, str):
                            observed.add(candidate)
            except ValueError:
                pass
    if expected_digest not in observed:
        raise ProbeFailure("oci_image_digest_mismatch")


def export_image_as_oci(
    client,
    image_ref: str,
    *,
    platform: str,
    store: ArtifactStore,
    directory: Path,
    before_side_effect=None,
    offline: bool = False,
) -> ArtifactContent:
    """Ensure an image exists for platform, export as normalized OCI tar, and publish to ArtifactStore."""
    if not isinstance(image_ref, str) or not _IMAGE_REF_RE.fullmatch(image_ref) or image_ref.startswith("-"):
        raise ProbeFailure("oci_image_reference_invalid")
    platform_arch(platform)
    gate = before_side_effect or (lambda: None)

    info = _inspect_local_image(client, image_ref, platform=platform)
    if info is None:
        if offline:
            raise ProbeFailure("engineering_offline_image_missing")
        gate()
        client.run("pull", f"--platform={platform}", image_ref, timeout=300)
        info = _inspect_local_image(client, image_ref, platform=platform)
        if info is None:
            raise ProbeFailure("oci_image_platform_unavailable_after_pull")
    _verify_pinned_digest(client, image_ref, info)

    token = uuid4().hex[:12]
    raw_tar = directory / f"image-export-{token}-raw.tar"
    oci_tar = directory / f"image-export-{token}-oci.tar"
    try:
        gate()
        client.run("image", "save", f"--platform={platform}", "-o", str(raw_tar), image_ref, timeout=180)
        if not raw_tar.exists() or not 0 < raw_tar.stat().st_size <= MAX_EXPORT_BYTES:
            raise ProbeFailure("oci_image_export_bound_exceeded")
        normalize_oci_archive(raw_tar, oci_tar, expected_platform=platform)
        gate()
        receipt = store.publish(oci_tar)
        if receipt.platform != platform:
            raise ProbeFailure("oci_image_platform_mismatch")
        return receipt
    finally:
        raw_tar.unlink(missing_ok=True)
        oci_tar.unlink(missing_ok=True)
