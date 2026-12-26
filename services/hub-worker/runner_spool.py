"""Hub-side hand-over files for an independent Runner, inside the bounded engineering storage.

The Worker stages the fixed source of an offered build. The executor channel, a
separate process of the same service account, reads that frame and takes in the
archives the Runner returns. Callers authenticate and authorize; names come from
the original BuildRun and a content digest, never from a request path.
"""

import hashlib
import io
import os
import re
from contextlib import contextmanager
from importlib import import_module
from uuid import uuid4

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.workspaces.safe_paths import PrivateRoot, exists_at, read_regular, write_new_file
from packages.contracts.nodes.runner_channel import MAX_SOURCE_HEADER_BYTES
from packages.contracts.releases.artifacts import ArtifactLimits
from packages.contracts.workspaces.git import MAX_SOURCE_BYTES

SOURCE = "source.frame"
MAX_FRAME_BYTES = 8 + MAX_SOURCE_HEADER_BYTES + MAX_SOURCE_BYTES


def _directory(storage, command_id, *, create):
    if not isinstance(command_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,159}", command_id):
        raise ValueError("runner_spool_identity_invalid")
    path = storage.archive_root / "runner-channel" / command_id
    if create:
        private_directory = import_module("services.dev-runner.toolchain").private_directory
        private_directory(path.parent)
        private_directory(path)
    return path


class RunnerSpool:
    def __init__(self, registry):
        self.registry = registry

    def write_source(self, storage, record, frame: bytes) -> None:
        """Worker side, under its own pin: stage the frame once; a different one is refused."""
        if type(frame) is not bytes or not 8 < len(frame) <= MAX_FRAME_BYTES:
            raise ValueError("runner_source_frame_invalid")
        root = PrivateRoot(_directory(storage, record.command_id, create=True))
        try:
            with root.exclusive() as directory:
                if not exists_at(directory, SOURCE):
                    stage = "stage-" + uuid4().hex
                    try:
                        write_new_file(directory, stage, frame)
                        os.rename(stage, SOURCE, src_dir_fd=directory, dst_dir_fd=directory)
                        os.fsync(directory)
                    finally:
                        if exists_at(directory, stage):
                            os.unlink(stage, dir_fd=directory)
                if read_regular(directory, SOURCE, len(frame)) != frame:
                    raise ValueError("runner_source_spool_conflict")
        finally:
            root.close()

    @contextmanager
    def open_source(self, command_id):
        """Channel side: the whole staged frame at offset zero; FileNotFoundError when absent.

        The frame is read under a storage pin and handed out detached, so a caller
        may consume it from another thread after the pin was returned.
        """
        with self.registry.pin() as storage:
            path = _directory(storage, command_id, create=False)
            if not (path / SOURCE).is_file():
                raise FileNotFoundError(SOURCE)
            root = PrivateRoot(path)
            try:
                frame = read_regular(root.fd, SOURCE, MAX_FRAME_BYTES)
            finally:
                root.close()
        with io.BytesIO(frame) as stream:
            yield stream

    def publish_artifact(self, command_id, storage_id, chunks) -> None:
        """Channel side: take one returned archive into the Hub store under its own digest."""
        if not isinstance(storage_id, str) or not re.fullmatch(r"oci-[0-9a-f]{64}", storage_id):
            raise ValueError("runner_artifact_rejected")
        with self.registry.pin() as storage:
            directory = _directory(storage, command_id, create=True)
            # The staged copy and the store's own copy exist together until publication.
            limit = min(ArtifactLimits().max_archive_bytes, storage.observe().allocatable_bytes // 2)
            staged, digest, size = directory / ("upload-" + uuid4().hex), hashlib.sha256(), 0
            try:
                descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(descriptor, "wb") as target:
                    for block in chunks:
                        size += len(block)
                        if size > limit:
                            raise ValueError("runner_artifact_rejected")
                        digest.update(block)
                        target.write(block)
                    target.flush()
                    os.fsync(target.fileno())
                if "oci-" + digest.hexdigest() != storage_id:
                    raise ValueError("runner_artifact_rejected")
                with self._store(storage, create=True) as store:
                    receipt = store.publish(staged, expected_archive_digest="sha256:" + digest.hexdigest())
                if receipt.storage_id != storage_id:
                    raise ValueError("runner_artifact_rejected")
            except ArtifactContentError as error:
                if error.code == "artifact_storage_unavailable":
                    raise OSError("runner_artifact_store_unavailable") from None
                raise ValueError("runner_artifact_rejected") from None
            finally:
                staged.unlink(missing_ok=True)

    def artifact_present(self, storage_id) -> bool:
        with self.registry.pin() as storage:
            if not (storage.archive_root / "artifacts").is_dir():
                return False
            with self._store(storage) as store:
                try:
                    store.query(storage_id)
                except ArtifactContentError as error:
                    if error.code != "artifact_not_found":
                        raise
                    return False
                return True

    def discard(self, storage, command_id) -> None:
        """Worker side, after the dispatch is closed: drop the frame and unfinished intake."""
        path = _directory(storage, command_id, create=False)
        if not path.is_dir():
            return
        root = PrivateRoot(path)
        try:
            with root.exclusive() as directory:
                for name in os.listdir(directory):
                    if name == SOURCE or name.startswith(("stage-", "upload-")):
                        os.unlink(name, dir_fd=directory)
        finally:
            root.close()
        try:
            path.rmdir()
        except OSError:
            pass  # Anything else in the directory was not created by this spool.

    @staticmethod
    @contextmanager
    def _store(storage, *, create=False):
        root = storage.archive_root / "artifacts"
        if create:
            import_module("services.dev-runner.toolchain").private_directory(root)
        store = ArtifactStore(root)
        try:
            yield store
        finally:
            store.close()
