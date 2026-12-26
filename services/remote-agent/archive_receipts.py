"""Durable archive completion and read-only original-operation reconciliation."""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from modules.artifacts.content_files import _directory, regular_at
from modules.artifacts.oci_archive import inspect_oci_archive
from packages.contracts.releases.artifacts import ArtifactLimits, artifact_content_ref
from .ledger import RemoteError


_RECEIPT = "artifact-prepare-completed.json"
_MAX_RECEIPT = 65536
_PLATFORM_OS_ARCH = {
    "linux/amd64": ("linux", "amd64"),
    "linux/arm64": ("linux", "arm64"),
}


@dataclass(frozen=True)
class LayerDescriptor:
    media_type: str
    digest: str
    size_bytes: int


def local_tags(deployment) -> dict[str, str]:
    plan = deployment.plan
    prepare = plan.step_inputs.get("artifact_prepare") or {}
    update = plan.step_inputs.get("service_update") or {}
    declared = prepare.get("local_tags") or update.get("local_tags")
    if isinstance(declared, dict) and set(declared) == {item.role for item in deployment.manifest.artifacts}:
        return dict(declared)
    namespace = plan.binding.namespace
    return {
        item.role: f"cloudhelm/{namespace}/{item.role}:{item.config_digest[7:]}"
        for item in deployment.manifest.artifacts
    }


@contextmanager
def operation_directory(operation, directory):
    if (not operation or operation in {".", ".."} or "/" in operation or "\\" in operation
            or "\0" in operation or Path(directory).name != operation):
        raise RemoteError("remote_archive_directory_invalid")
    # Opens every component with O_NOFOLLOW and checks the existing private final directory.
    # Unlike private_directory this never creates a missing directory.
    descriptor = _directory(str(directory))
    try:
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def private_file(directory_fd, name, limit):
    # regular_at pins the inode before opening it for I/O, rejects symlinks,
    # special files and hardlinks, and detects file changes across the read.
    with regular_at(directory_fd, name, limit) as stream:
        if os.fstat(stream.fileno()).st_mode & 0o077:
            raise RemoteError("remote_archive_file_not_private")
        yield stream
        if os.fstat(stream.fileno()).st_mode & 0o077:
            raise RemoteError("remote_archive_file_not_private")


def planned_artifact_routes(deployment) -> dict:
    """核对计划中逐服务的制品读取路径与清单制品身份是否一致。"""
    raw_routes = getattr(deployment.plan, "artifact_routes", ()) or ()
    if not raw_routes:
        return {}
    artifacts_by_role = {item.role: item for item in deployment.manifest.artifacts}
    routes_by_role = {}
    for route in raw_routes:
        if route.role in routes_by_role:
            raise RemoteError("remote_archive_store_mismatch")
        artifact = artifacts_by_role.get(route.role)
        if artifact is None:
            raise RemoteError("remote_archive_content_mismatch")
        expected_storage = "oci-" + route.archive_digest.removeprefix("sha256:")
        if (
            route.storage_id != expected_storage
            or route.storage_id != artifact.storage_id
            or route.archive_digest != artifact.archive_digest
            or route.platform != artifact.platform
        ):
            raise RemoteError("remote_archive_content_mismatch")
        if route.mode == "node_local":
            if not route.archive_store_id:
                raise RemoteError("remote_archive_store_mismatch")
        elif route.mode == "hub_pull":
            if route.archive_store_id is not None or route.runner_id is not None:
                raise RemoteError("remote_archive_store_mismatch")
        else:
            raise RemoteError("remote_archive_store_mismatch")
        routes_by_role[route.role] = route
    return routes_by_role


def service_route_binding(
    deployment,
    artifact,
    routes_by_role: dict,
    registry_roles,
) -> tuple[str, str | None, str | None]:
    """返回单个服务的读取模式、归档库 ID 和写入方 Runner ID。"""
    if artifact.role in registry_roles:
        return "registry", None, None
    if routes_by_role:
        route = routes_by_role.get(artifact.role)
        if route is None:
            raise RemoteError("remote_archive_store_mismatch")
        return route.mode, route.archive_store_id, route.runner_id
    manifest_store_id = getattr(deployment.manifest, "archive_store_id", None)
    if manifest_store_id is not None:
        return "node_local", manifest_store_id, getattr(deployment.manifest, "node_runner_id", None)
    return "hub_pull", None, None


def completion_record(deployment):
    steps = [step for step in deployment.plan.steps
             if step.step_id == "artifact_prepare" and step.kind == "artifact_prepare"]
    artifacts = deployment.manifest.artifacts
    facts = {item.role: item.archive_digest for item in artifacts}
    if len(steps) != 1 or len(facts) != len(artifacts) or not facts:
        raise RemoteError("remote_archive_completion_binding_invalid")
    routes_by_role = planned_artifact_routes(deployment)
    result = {"operation_id": deployment.operation_id, "plan_digest": deployment.plan_digest,
        "input_digest": steps[0].input_digest, "archives": facts}
    if routes_by_role:
        result["artifact_routes"] = {
            role: {
                "mode": route.mode,
                "location_id": route.location_id,
                "archive_store_id": route.archive_store_id,
                "runner_id": route.runner_id,
                "storage_id": route.storage_id,
                "archive_digest": route.archive_digest,
            }
            for role, route in sorted(routes_by_role.items())
        }
        node_stores = {
            route.archive_store_id for route in routes_by_role.values() if route.mode == "node_local"
        }
        if len(node_stores) == 1 and all(route.mode == "node_local" for route in routes_by_role.values()):
            result["archive_store_id"] = next(iter(node_stores))
    elif getattr(deployment.manifest, "archive_store_id", None) is not None:
        result["archive_store_id"] = deployment.manifest.archive_store_id
    return result


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def verify_receipt(directory_fd, completion):
    with private_file(directory_fd, _RECEIPT, _MAX_RECEIPT) as stream:
        if stream.read(_MAX_RECEIPT + 1) != _encoded(completion):
            raise RemoteError("remote_archive_completion_binding_invalid")


def record_completed(deployment, directory, facts):
    """Called inside the supervised worker after all physical preparation returned success."""
    expected = completion_record(deployment)
    if facts != expected["archives"]:
        raise RemoteError("remote_archive_completion_binding_invalid")
    data = _encoded(expected)
    if len(data) > _MAX_RECEIPT:
        raise RemoteError("remote_archive_completion_binding_invalid")
    try:
        with operation_directory(deployment.operation_id, directory) as directory_fd:
            temporary = ".artifact-prepare-" + uuid4().hex + ".tmp"
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 0o600, dir_fd=directory_fd)
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            # Publish only fully fsynced bytes; a leftover second link is rejected
            # by the reader if the parent crashes before removing the temporary link.
            os.link(temporary, _RECEIPT, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
            os.unlink(temporary, dir_fd=directory_fd)
            os.fsync(directory_fd)
    except (OSError, ValueError) as error:
        raise RemoteError("remote_archive_receipt_unresolved") from error


def verify_archive(stream, artifact):
    limits = ArtifactLimits()
    content = inspect_oci_archive(stream, limits, expected_platform=artifact.platform)
    if (content.storage_id != artifact.storage_id or content.archive_digest != artifact.archive_digest
            or content.archive_bytes != artifact.archive_bytes or content.platform != artifact.platform
            or content.manifest.digest != artifact.manifest_digest or content.config.digest != artifact.config_digest
            or content.image_id != artifact.image_id or artifact_content_ref(content) != artifact.content_ref):
        raise RemoteError("remote_archive_content_mismatch")
    return content.layers, image_layers(stream, content)


def verify_registry_archive(stream, artifact, source):
    """校验无原始 archive_layout 时从容器 Registry 直接拉取组装的 OCI 归档。"""
    if source.archive_layout is not None:
        return verify_archive(stream, artifact)
    limits = ArtifactLimits()
    expected_os, expected_arch = _PLATFORM_OS_ARCH.get(source.platform, (None, None))
    if expected_os is None:
        raise RemoteError("remote_archive_content_mismatch")
    stream.seek(0)
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        def _read_blob(digest: str, max_bytes: int) -> bytes:
            member = archive.extractfile("blobs/sha256/" + digest.removeprefix("sha256:"))
            if member is None:
                raise RemoteError("remote_archive_content_mismatch")
            raw = member.read(max_bytes + 1)
            if len(raw) > max_bytes or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
                raise RemoteError("remote_archive_content_mismatch")
            return raw

        manifest_raw = _read_blob(source.manifest_digest, limits.max_json_bytes)
        manifest = json.loads(manifest_raw.decode("utf-8"))
        if (
            not isinstance(manifest, dict)
            or manifest.get("config", {}).get("digest") != source.config_digest
            or source.manifest_digest != artifact.manifest_digest
            or source.config_digest != artifact.config_digest
            or source.platform != artifact.platform
        ):
            raise RemoteError("remote_archive_content_mismatch")
        config_raw = _read_blob(source.config_digest, limits.max_json_bytes)
        config = json.loads(config_raw.decode("utf-8"))
        if (
            not isinstance(config, dict)
            or config.get("os") != expected_os
            or config.get("architecture") != expected_arch
        ):
            raise RemoteError("remote_archive_content_mismatch")
        diff_ids = (config.get("rootfs") or {}).get("diff_ids")
        raw_layers = manifest.get("layers")
        if not isinstance(diff_ids, list) or not isinstance(raw_layers, list) or len(diff_ids) != len(raw_layers):
            raise RemoteError("remote_archive_content_mismatch")
        descriptors = []
        for layer in raw_layers:
            digest = layer["digest"]
            size = layer["size"]
            member = archive.extractfile("blobs/sha256/" + digest.removeprefix("sha256:"))
            if member is None:
                raise RemoteError("remote_archive_content_mismatch")
            hasher, total = hashlib.sha256(), 0
            while block := member.read(65536):
                total += len(block)
                if total > size:
                    raise RemoteError("remote_archive_content_mismatch")
                hasher.update(block)
            if total != size or "sha256:" + hasher.hexdigest() != digest:
                raise RemoteError("remote_archive_content_mismatch")
            descriptors.append(LayerDescriptor(media_type=layer["mediaType"], digest=digest, size_bytes=size))
    stream.seek(0)
    return tuple(descriptors), diff_ids


def image_layers(stream, content):
    limits = ArtifactLimits()
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        with archive.extractfile("blobs/sha256/" + content.config.digest[7:]) as source:
            raw = source.read(limits.max_json_bytes + 1)
    if (len(raw) > limits.max_json_bytes
            or "sha256:" + hashlib.sha256(raw).hexdigest() != content.config.digest):
        raise RemoteError("remote_archive_content_mismatch")
    return json.loads(raw)["rootfs"]["diff_ids"]


def matches_image(docker, reference, expected, layers, *, platform="linux/amd64"):
    expected_os, expected_arch = _PLATFORM_OS_ARCH.get(platform, (None, None))
    if expected_os is None:
        return False
    actual = docker.api("GET", "/images/" + quote(reference, safe="") + "/json")
    return (
        isinstance(actual, dict)
        and actual.get("Id") == expected
        and actual.get("Os") == expected_os
        and actual.get("Architecture") == expected_arch
        and (actual.get("RootFS") or {}).get("Layers") == layers
    )


def query_completed(docker, deployment, directory):
    """Only observe the original operation; absence or ambiguity always remains unknown."""
    try:
        completion = completion_record(deployment)
        sources = {src.role: src for src in getattr(deployment.plan, "registry_sources", ())}
        platform = getattr(deployment.plan, "platform", "linux/amd64")
        with operation_directory(deployment.operation_id, directory) as directory_fd:
            verify_receipt(directory_fd, completion)
            tags = local_tags(deployment)
            if set(tags) != set(completion["archives"]):
                return {"status": "unknown"}
            for artifact in deployment.manifest.artifacts:
                source = sources.get(artifact.role)
                limit = max(artifact.archive_bytes, source.max_bytes) if source is not None else artifact.archive_bytes
                with private_file(directory_fd, artifact.storage_id + ".tar", limit) as stream:
                    if source is not None and source.archive_layout is None:
                        _, layers = verify_registry_archive(stream, artifact, source)
                    else:
                        _, layers = verify_archive(stream, artifact)
                expected = (artifact.manifest_digest if deployment.plan.docker_identity_kind == "oci_manifest"
                            else artifact.config_digest)
                if not matches_image(docker, tags[artifact.role], expected, layers, platform=platform):
                    return {"status": "unknown"}
            return {"status": "succeeded", "archives": completion["archives"]}
    except Exception:
        # Do not disclose paths, daemon output or file content in a reconciliation result.
        return {"status": "unknown"}
