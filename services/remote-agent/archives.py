"""Verify real OCI bytes, measure unpacked layers, then load the registered identity mode."""

import gzip
import hashlib
import io
import json
import os
import stat
import tarfile
import time
import zlib
from contextlib import ExitStack, contextmanager

from pydantic import TypeAdapter, ValidationError

from modules.artifacts.content_files import _absolute_parts, file_shape, new_file
from modules.artifacts.errors import ArtifactContentError
from modules.delivery.ghcr import GhcrCredential, GhcrError, download_ghcr_image
from packages.contracts.p1.build_artifacts import OCI_LAYER_GZIP
from . import archive_receipts, deadline
from .channel import RemoteChannelError, read_private
from .ledger import RemoteError


_TRANSFER_DELAYS = (0, 0.1, 0.2)
_UNUSABLE_ARCHIVE = (OSError, EOFError, ArtifactContentError, RemoteError, tarfile.TarError, zlib.error)


def _member(archive, name, size, stream):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mode = size, 0o400
    archive.addfile(entry, stream)


@contextmanager
def _layer(archive, descriptor):
    with archive.extractfile("blobs/sha256/" + descriptor.digest[7:]) as raw:
        if descriptor.media_type == OCI_LAYER_GZIP:
            with gzip.GzipFile(fileobj=raw) as layer:
                yield layer
        else:
            yield raw


def prepare_bounded(channel, docker, deployment, directory, *, resources, work_deadline, previous_completion):
    request = {"deployment": deployment.model_dump(mode="json"), "directory": str(directory),
        "work_deadline": work_deadline, "previous_completion": previous_completion,
        "channel": channel.transfer_configuration(),
        "docker": {"directory": str(docker.directory), "endpoint": docker.endpoint},
        "resources": {"mount_root": str(resources.mount), "cgroup_path": str(resources.group),
            "cgroup_parent": resources.parent, "daemon_pid_file": str(resources.daemon_pid_file)}}
    facts = deadline.run(work_deadline, request)
    if time.monotonic() >= work_deadline:
        raise RemoteError("remote_archive_deadline_exceeded")
    if facts != {item.role: item.archive_digest for item in deployment.manifest.artifacts}:
        raise RemoteError("remote_archive_supervisor_unresolved")
    return facts


def _try_reuse_local_image(docker, expected, tag, layers):
    try:
        if not archive_receipts.matches_image(docker, expected, expected, layers):
            return False
    except RemoteError:
        return False
    docker.command("image", "tag", expected, tag, supervised=True)
    if not archive_receipts.matches_image(docker, tag, expected, layers):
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


def _download_ghcr(image, directory_fd, budget):
    try:
        path = os.environ["CLOUDHELM_GHCR_PULL_CREDENTIAL_FILE"]
        credential = TypeAdapter(GhcrCredential).validate_json(read_private(path))
    except (KeyError, OSError, RemoteError, ValidationError):
        raise RemoteError("remote_ghcr_access_denied") from None

    name = image.artifact.storage_id + ".tar"
    part = name + ".part"
    _remove_stale_part(directory_fd, part)
    created = False
    try:
        with new_file(directory_fd, part) as output:
            created = True
            content = download_ghcr_image(image, credential, output)
            layers = archive_receipts.image_layers(output, content)
            sizes = _measure_layers(output, content.layers, layers, budget)
    except BaseException as error:
        if created:
            try:
                os.unlink(part, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        if isinstance(error, GhcrError):
            if error.code in {"ghcr_credential_mismatch", "ghcr_access_denied", "ghcr_location_rejected"}:
                raise RemoteError("remote_ghcr_access_denied") from None
            if error.code == "ghcr_transfer_unknown":
                raise RemoteChannelError("remote_archive_transfer_unknown") from None
            if error.code in {"ghcr_rate_limited", "ghcr_manifest_missing", "ghcr_token_unavailable",
                              "ghcr_manifest_unavailable", "ghcr_blob_unavailable"}:
                raise RemoteChannelError("remote_artifact_store_unavailable") from None
            raise RemoteError("remote_archive_content_mismatch") from None
        raise
    _publish_archive(directory_fd, name)
    return content.layers, layers, sizes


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
            if descriptor.media_type == OCI_LAYER_GZIP:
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


def _prepare_archive(channel, operation, artifact, directory_fd, previous_fd, *, node_root, node_only, ghcr_image,
                     check_resources, work_deadline, budget):
    if ghcr_image and artifact.role == ghcr_image.role:
        if check_resources()["available_bytes"] < artifact.archive_bytes:
            raise RemoteError("remote_archive_space_insufficient")
        return _download_ghcr(ghcr_image, directory_fd, budget), False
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
    if node_only:
        raise RemoteError("remote_artifact_store_unavailable")
    return _download_with_resume(channel, operation, artifact, directory_fd,
        check_resources=check_resources, work_deadline=work_deadline, budget=budget), False


def prepare(channel, docker, deployment, directory, *, check_resources, work_deadline, previous_completion=None,
            node_root=None):
    artifacts = deployment.manifest.artifacts
    approval = getattr(deployment.plan, "ghcr_approval", None)
    if approval:
        # 先验证获批的镜像，再处理其他角色，避免拒绝拉取时已修改本机镜像标签。
        artifacts = sorted(artifacts, key=lambda item: item.role != approval.image.role)
    budget = deployment.plan.configuration.resources.disk_bytes
    local_tags = deployment.plan.step_inputs["artifact_prepare"]["local_tags"]
    manifest_identity = deployment.plan.docker_identity_kind == "oci_manifest"
    pending, unpacked = [], []
    operation = deployment.operation_id
    with archive_receipts.operation_directory(operation, directory) as directory_fd, ExitStack() as stack:
        previous_fd = None
        if previous_completion is not None:
            previous_operation = previous_completion["operation_id"]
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
            matches_previous = previous_fd is not None and (
                previous_completion["archives"].get(artifact.role) == artifact.archive_digest)
            (descriptors, layers, sizes), existing = _prepare_archive(
                channel, operation, artifact, directory_fd, previous_fd if matches_previous else None,
                node_root=node_root, node_only=getattr(deployment.manifest, "node_runner_id", None) is not None,
                check_resources=check_resources, ghcr_image=approval.image if approval else None,
                work_deadline=work_deadline, budget=budget - sum(unpacked))
            expected = artifact.manifest_digest if manifest_identity else artifact.config_digest
            tag = local_tags[artifact.role]
            shared[artifact.storage_id] = (artifact, tag, expected, layers)
            if existing:
                check_resources()
                if _try_reuse_local_image(docker, expected, tag, layers):
                    continue
            pending.append((artifact, descriptors, layers, expected, tag, sizes))
            unpacked.append(sum(sizes))

        if pending:
            required = sum(unpacked) + max(unpacked) + sum(item[0].archive_bytes for item in pending)
            if required > check_resources()["available_bytes"]:
                raise RemoteError("remote_load_coexistence_space_insufficient")
        for artifact, descriptors, layers, expected, tag, sizes in pending:
            check_resources()
            with archive_receipts.private_file(directory_fd, artifact.storage_id + ".tar", artifact.archive_bytes) as stream:
                if manifest_identity:
                    docker.command("image", "load", "--quiet", stdin=stream, timeout=120, supervised=True)
                    docker.command("image", "tag", expected, tag, supervised=True)
                else:
                    _load_classic(docker, directory, artifact, stream, descriptors, sizes, tag)
            if not archive_receipts.matches_image(docker, tag, expected, layers):
                raise RemoteError("remote_loaded_image_identity_mismatch")
        for artifact in artifacts:
            source, original, expected, layers = shared[artifact.storage_id]
            if source.role == artifact.role:
                continue
            tag = local_tags[artifact.role]
            check_resources()
            docker.command("image", "tag", original, tag, supervised=True)
            if not archive_receipts.matches_image(docker, tag, expected, layers):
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
    with converted.open("rb") as stream:
        docker.command("image", "load", "--quiet", stdin=stream, timeout=120, supervised=True)
    converted.unlink(missing_ok=True)
