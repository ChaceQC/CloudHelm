"""按成员内容备份节点的 OCI 归档，保留 tar 原始字节和镜像身份。"""

import hashlib
from pathlib import Path
import re
import shutil
import tarfile
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field

from modules.artifacts.content_files import source_archive
from modules.artifacts.content_store import ArtifactStore
from packages.contracts.p0.decision_common import Digest
from packages.contracts.p1.build_artifacts import ArtifactContent


class _Member(BaseModel):
    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")
    header: bytes = Field(min_length=tarfile.BLOCKSIZE, max_length=tarfile.BLOCKSIZE)
    digest: Digest | None


class _Archive(BaseModel):
    receipt: ArtifactContent
    members: list[_Member]


def pack(source: Path, target: Path, storage_ids: list[str] | None = None) -> None:
    """从已停写的制品库读取调用方核定的归档，省略清单时备份整库。"""
    archives, blobs = target / "archives", target / "sha256"
    archives.mkdir(mode=0o700)
    blobs.mkdir(mode=0o700)
    with ArtifactStore(source) as store:
        selected = {path.name for path in source.iterdir()} if storage_ids is None else set(storage_ids)
        for storage_id in sorted(selected):
            receipt = store.query(storage_id)
            members = []
            with store.open_archive(storage_id) as raw, tarfile.open(fileobj=raw, mode="r:") as archive:
                for entry in archive:
                    raw.seek(entry.offset)
                    header = raw.read(tarfile.BLOCKSIZE)
                    if entry.isdir():
                        members.append(_Member(header=header, digest=None))
                        continue
                    with archive.extractfile(entry) as data:
                        # open_archive 已逐一核对 blobs/sha256 下的内容与文件名。
                        if entry.name in {"oci-layout", "index.json"}:
                            digest = hashlib.file_digest(data, "sha256").hexdigest()
                            data.seek(0)
                        else:
                            digest = entry.name.removeprefix("blobs/sha256/")
                        members.append(_Member(header=header, digest="sha256:" + digest))
                        blob = blobs / digest
                        if not blob.exists():
                            with blob.open("xb") as output:
                                shutil.copyfileobj(data, output)
            record = _Archive(receipt=receipt, members=members)
            (archives / f"{receipt.storage_id}.json").write_text(record.model_dump_json(), encoding="utf-8")


def unpack(source: Path, target: Path) -> None:
    """上层已核对备份清单。逐个还原到空的私有制品库，发布时核对原摘要。"""
    with ArtifactStore(target) as store:
        for path in sorted((source / "archives").iterdir()):
            if not re.fullmatch(r"oci-[0-9a-f]{64}\.json", path.name):
                raise ValueError("OCI 归档记录的文件名无效。")
            with source_archive(path, store.limits.max_archive_bytes) as data:
                record = _Archive.model_validate_json(data.read())
            receipt = record.receipt
            if path.stem != receipt.storage_id:
                raise ValueError("OCI 归档记录与文件名不符。")
            with NamedTemporaryFile(dir=target) as raw:
                for member in record.members:
                    raw.write(member.header)
                    if member.digest:
                        blob = source / "sha256" / member.digest.removeprefix("sha256:")
                        with source_archive(blob, receipt.archive_bytes) as data:
                            shutil.copyfileobj(data, raw)
                        raw.write(bytes(-raw.tell() % tarfile.BLOCKSIZE))
                # ArtifactStore 只接收填充和尾部全为零的 tar，按原长度补齐尾部。
                if raw.tell() + 2 * tarfile.BLOCKSIZE > receipt.archive_bytes:
                    raise ValueError("OCI 归档长度与记录不符。")
                raw.truncate(receipt.archive_bytes)
                raw.flush()
                if store.publish(raw.name, expected_archive_digest=receipt.archive_digest) != receipt:
                    raise ValueError("还原的 OCI 镜像与原制品记录不符。")
