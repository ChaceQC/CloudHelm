"""统一的制品内容核验与多副本位置登记操作。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import re
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.uow import require_transaction
from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.tables import artifact_contents, artifact_locations
from modules.delivery.deployment_tables import delivery_archive_stores
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    ArtifactLocationRecord,
    artifact_content_ref,
)

ArtifactError = ArtifactContentError

_SUPPORTED_PLATFORMS = frozenset({"linux/amd64", "linux/arm64"})
_SOURCE_KINDS = frozenset({"build", "registry_download"})
_STORE_KINDS = frozenset({"hub", "node_archive_store"})
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _require_identifier(value: object, code: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ArtifactContentError(code)
    return value


def _require_platform(platform: object) -> str:
    if not isinstance(platform, str) or platform not in _SUPPORTED_PLATFORMS:
        raise ArtifactContentError("artifact_platform_unsupported")
    return platform


def _db_now(connection) -> datetime:
    if getattr(connection.dialect, "name", "") == "postgresql":
        now = connection.scalar(select(func.clock_timestamp()))
        if isinstance(now, datetime):
            return now
    return datetime.now(UTC)


def _normalize_content(content: object) -> ArtifactContent:
    if not isinstance(content, ArtifactContent):
        raise ArtifactContentError("artifact_content_invalid")
    try:
        return ArtifactContent.model_validate(content.model_dump(mode="python"))
    except ValidationError:
        raise ArtifactContentError("artifact_content_invalid") from None


def _read_attr_or_key(source: object, key: str) -> tuple[bool, Any]:
    if isinstance(source, Mapping):
        if key in source:
            return True, source[key]
        return False, None
    if hasattr(source, key):
        return True, getattr(source, key)
    return False, None


def _location_id(
    project_id: str,
    archive_digest: str,
    store_kind: str,
    archive_store_id: str | None,
) -> str:
    digest = delivery_digest({
        "project_id": project_id,
        "archive_digest": archive_digest,
        "store_kind": store_kind,
        "archive_store_id": archive_store_id,
    })
    return "artifact-loc-" + digest[7:]


def _location_from_row(row: Mapping[str, Any]) -> ArtifactLocationRecord:
    verified_at = row["last_verified_at"]
    if isinstance(verified_at, datetime) and verified_at.tzinfo is None:
        verified_at = verified_at.replace(tzinfo=UTC)
    return ArtifactLocationRecord(
        location_id=row["location_id"],
        project_id=row["project_id"],
        archive_digest=row["archive_digest"],
        storage_id=row["storage_id"],
        store_kind=row["store_kind"],
        archive_store_id=row["archive_store_id"],
        runner_id=row["runner_id"],
        physical_host_id=row["physical_host_id"],
        status=row["status"],
        last_verified_at=verified_at,
        last_error_code=row["last_error_code"],
    )


def _merge_metadata(existing: object, incoming: Mapping[str, Any] | None) -> dict[str, Any]:
    merged: dict[str, Any] = dict(existing) if isinstance(existing, Mapping) else {}
    if not incoming:
        return merged
    for key, value in incoming.items():
        if key == "registry_references":
            refs = [item for item in merged.get("registry_references", ()) if isinstance(item, str)]
            for item in value or ():
                if isinstance(item, str) and item not in refs:
                    refs.append(item)
            merged["registry_references"] = refs
        elif key == "registry_verified":
            merged["registry_verified"] = bool(merged.get("registry_verified") or value)
        else:
            merged[key] = value
    return merged


def verify_local_artifact_content(
    store: ArtifactStore,
    storage_id: str,
    *,
    expected_platform: str,
    expected_digest: str | None = None,
) -> ArtifactContent:
    """重新读取本地归档文件，核对平台与归档摘要。"""
    if not isinstance(store, ArtifactStore):
        raise ArtifactContentError("artifact_store_required")
    platform = _require_platform(expected_platform)
    if expected_digest is not None and (
        not isinstance(expected_digest, str) or not _DIGEST_RE.fullmatch(expected_digest)
    ):
        raise ArtifactContentError("artifact_expected_digest_invalid")
    content = store.query(storage_id, expected_platform=platform)
    if content.platform != platform:
        raise ArtifactContentError("artifact_platform_mismatch")
    if expected_digest is not None and content.archive_digest != expected_digest:
        raise ArtifactContentError("artifact_expected_digest_mismatch")
    return content


def verify_node_artifact_content(
    archive_store_id: str,
    runner_id: str,
    record: Any,
    *,
    expected_platform: str,
) -> ArtifactContent:
    """核对节点上报记录中的平台、归档摘要、清单、配置和各层描述符。"""
    store_id = _require_identifier(archive_store_id, "artifact_node_identity_invalid")
    expected_runner = _require_identifier(runner_id, "artifact_node_identity_invalid")
    platform = _require_platform(expected_platform)

    has_store, reported_store = _read_attr_or_key(record, "archive_store_id")
    if has_store and reported_store is not None and reported_store != store_id:
        raise ArtifactContentError("artifact_node_identity_mismatch")
    for runner_key in ("runner_id", "executor_instance_id"):
        has_runner, reported_runner = _read_attr_or_key(record, runner_key)
        if has_runner and reported_runner is not None and reported_runner != expected_runner:
            raise ArtifactContentError("artifact_node_identity_mismatch")

    has_nested, nested_content = _read_attr_or_key(record, "content")
    raw_content = nested_content if has_nested and nested_content is not None else record
    if isinstance(raw_content, ArtifactContent):
        content = _normalize_content(raw_content)
    elif isinstance(raw_content, Mapping):
        try:
            content = ArtifactContent.model_validate(raw_content)
        except ValidationError:
            raise ArtifactContentError("artifact_node_content_invalid") from None
    elif hasattr(raw_content, "model_dump"):
        try:
            content = ArtifactContent.model_validate(raw_content.model_dump(mode="python"))
        except ValidationError:
            raise ArtifactContentError("artifact_node_content_invalid") from None
    else:
        raise ArtifactContentError("artifact_node_content_invalid")

    if content.platform != platform:
        raise ArtifactContentError("artifact_platform_mismatch")

    # 若节点外层记录附带了摘要或内容引用字段，必须与解析后的完整内容严格一致。
    expected_fields = {
        "storage_id": content.storage_id,
        "archive_digest": content.archive_digest,
        "archive_bytes": content.archive_bytes,
        "platform": content.platform,
        "manifest_digest": content.manifest.digest,
        "config_digest": content.config.digest,
        "image_id": content.image_id,
    }
    for key, expected_value in expected_fields.items():
        present, reported_value = _read_attr_or_key(record, key)
        if present and reported_value is not None and reported_value != expected_value:
            raise ArtifactContentError("artifact_node_content_mismatch")

    has_ref, reported_ref = _read_attr_or_key(record, "content_ref")
    if has_ref and reported_ref is not None:
        expected_ref = artifact_content_ref(content)
        if isinstance(reported_ref, Mapping):
            if dict(reported_ref) != expected_ref.model_dump(mode="json"):
                raise ArtifactContentError("artifact_node_content_mismatch")
        elif reported_ref != expected_ref:
            raise ArtifactContentError("artifact_node_content_mismatch")

    return content


def register_artifact_content_in_uow(
    uow,
    project_id: str,
    content: ArtifactContent,
    *,
    source_kind: str = "build",
    source_operation_id: str | None = None,
) -> ArtifactContent:
    """在同一事务内幂等写入制品内容；若已有同摘要内容，校验一致后直接复用。"""
    db = uow.connection
    require_transaction(db)
    pid = _require_identifier(project_id, "artifact_project_invalid")
    if source_kind not in _SOURCE_KINDS:
        raise ArtifactContentError("artifact_source_kind_invalid")
    if source_operation_id is not None:
        _require_identifier(source_operation_id, "artifact_source_operation_invalid")
    normalized = _normalize_content(content)

    content_json = normalized.model_dump(mode="json")
    layers_json = [item.model_dump(mode="json") for item in normalized.layers]
    content_digest = artifact_content_ref(normalized).digest
    values = {
        "project_id": pid,
        "archive_digest": normalized.archive_digest,
        "storage_id": normalized.storage_id,
        "platform": normalized.platform,
        "size_bytes": normalized.archive_bytes,
        "manifest_digest": normalized.manifest.digest,
        "config_digest": normalized.config.digest,
        "image_id": normalized.image_id,
        "layers_json": layers_json,
        "content_json": content_json,
        "content_digest": content_digest,
        "source_kind": source_kind,
        "source_operation_id": source_operation_id,
        "created_at": _db_now(db),
    }

    if getattr(db.dialect, "name", "") == "postgresql":
        db.execute(pg_insert(artifact_contents).values(**values).on_conflict_do_nothing())
    else:
        existing_check = db.execute(
            select(artifact_contents.c.archive_digest).where(
                artifact_contents.c.project_id == pid,
                artifact_contents.c.archive_digest == normalized.archive_digest,
            )
        ).first()
        if existing_check is None:
            db.execute(insert(artifact_contents).values(**values))

    row = db.execute(
        select(artifact_contents).where(
            artifact_contents.c.project_id == pid,
            artifact_contents.c.archive_digest == normalized.archive_digest,
        )
    ).mappings().one_or_none()
    if row is None:
        raise ArtifactContentError("artifact_content_conflict")

    if (
        row["storage_id"] != normalized.storage_id
        or row["platform"] != normalized.platform
        or row["size_bytes"] != normalized.archive_bytes
        or row["manifest_digest"] != normalized.manifest.digest
        or row["config_digest"] != normalized.config.digest
        or row["image_id"] != normalized.image_id
        or row["layers_json"] != layers_json
        or row["content_json"] != content_json
        or row["content_digest"] != content_digest
    ):
        raise ArtifactContentError("artifact_content_conflict")
    return normalized


def register_artifact_location_in_uow(
    uow,
    project_id: str,
    content: ArtifactContent,
    *,
    store_kind: str,
    archive_store_id: str | None = None,
    runner_id: str | None = None,
    physical_host_id: str | None = None,
    source_kind: str = "build",
    source_operation_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> ArtifactLocationRecord:
    """在同一事务内幂等登记制品内容和存放位置，重新核验通过时恢复已损坏位置。"""
    db = uow.connection
    require_transaction(db)
    pid = _require_identifier(project_id, "artifact_project_invalid")
    if store_kind not in _STORE_KINDS:
        raise ArtifactContentError("artifact_store_kind_invalid")

    resolved_store_id: str | None = None
    resolved_runner_id: str | None = None
    resolved_host_id: str | None = physical_host_id
    if store_kind == "hub":
        if archive_store_id is not None or runner_id is not None:
            raise ArtifactContentError("artifact_location_scope_invalid")
    else:
        resolved_store_id = _require_identifier(archive_store_id, "artifact_location_scope_invalid")
        store_row = db.execute(
            select(
                delivery_archive_stores.c.archive_store_id,
                delivery_archive_stores.c.physical_host_id,
                delivery_archive_stores.c.runner_id,
            ).where(delivery_archive_stores.c.archive_store_id == resolved_store_id)
        ).mappings().one_or_none()
        if store_row is None:
            raise ArtifactContentError("artifact_archive_store_not_found")
        if runner_id is not None and runner_id != store_row["runner_id"]:
            raise ArtifactContentError("artifact_location_runner_mismatch")
        if physical_host_id is not None and physical_host_id != store_row["physical_host_id"]:
            raise ArtifactContentError("artifact_location_host_mismatch")
        resolved_runner_id = store_row["runner_id"]
        resolved_host_id = store_row["physical_host_id"]

    normalized = register_artifact_content_in_uow(
        uow,
        pid,
        content,
        source_kind=source_kind,
        source_operation_id=source_operation_id,
    )
    now = _db_now(db)
    loc_id = _location_id(pid, normalized.archive_digest, store_kind, resolved_store_id)
    clean_metadata = _merge_metadata({}, metadata)

    scope_filter = (
        and_(
            artifact_locations.c.project_id == pid,
            artifact_locations.c.archive_digest == normalized.archive_digest,
            artifact_locations.c.store_kind == "hub",
        )
        if store_kind == "hub"
        else and_(
            artifact_locations.c.project_id == pid,
            artifact_locations.c.archive_digest == normalized.archive_digest,
            artifact_locations.c.store_kind == "node_archive_store",
            artifact_locations.c.archive_store_id == resolved_store_id,
        )
    )

    insert_values = {
        "location_id": loc_id,
        "project_id": pid,
        "archive_digest": normalized.archive_digest,
        "storage_id": normalized.storage_id,
        "store_kind": store_kind,
        "archive_store_id": resolved_store_id,
        "runner_id": resolved_runner_id,
        "physical_host_id": resolved_host_id,
        "status": "verified",
        "last_verified_at": now,
        "last_error_code": None,
        "metadata_json": clean_metadata,
        "created_at": now,
        "updated_at": now,
    }
    inserted = False
    if getattr(db.dialect, "name", "") == "postgresql":
        result = db.execute(pg_insert(artifact_locations).values(**insert_values).on_conflict_do_nothing())
        inserted = result.rowcount == 1
    else:
        existing_check = db.execute(select(artifact_locations.c.location_id).where(scope_filter)).first()
        if existing_check is None:
            db.execute(insert(artifact_locations).values(**insert_values))
            inserted = True

    row = db.execute(select(artifact_locations).where(scope_filter)).mappings().one()
    if not inserted:
        merged_metadata = _merge_metadata(row["metadata_json"], metadata)
        if row["status"] in ("verified", "corrupted"):
            db.execute(
                update(artifact_locations)
                .where(artifact_locations.c.location_id == row["location_id"])
                .values(
                    runner_id=resolved_runner_id,
                    physical_host_id=resolved_host_id,
                    status="verified",
                    last_verified_at=now,
                    last_error_code=None,
                    metadata_json=merged_metadata,
                    updated_at=now,
                )
            )
        elif merged_metadata != (row["metadata_json"] or {}):
            db.execute(
                update(artifact_locations)
                .where(artifact_locations.c.location_id == row["location_id"])
                .values(metadata_json=merged_metadata, updated_at=now)
            )
        row = db.execute(
            select(artifact_locations).where(artifact_locations.c.location_id == row["location_id"])
        ).mappings().one()
    return _location_from_row(row)


def mark_artifact_location_corrupted_in_uow(
    uow,
    project_id: str,
    location_id: str,
    *,
    error_code: str,
) -> ArtifactLocationRecord:
    """将已发现损坏的制品副本标记为 corrupted，阻止后续部署继续使用该副本。"""
    db = uow.connection
    require_transaction(db)
    pid = _require_identifier(project_id, "artifact_project_invalid")
    lid = _require_identifier(location_id, "artifact_location_invalid")
    code = _require_identifier(error_code, "artifact_error_code_invalid")

    stmt = select(artifact_locations).where(
        artifact_locations.c.project_id == pid,
        artifact_locations.c.location_id == lid,
    )
    if getattr(db.dialect, "name", "") == "postgresql":
        stmt = stmt.with_for_update()
    row = db.execute(stmt).mappings().one_or_none()
    if row is None:
        raise ArtifactContentError("artifact_location_not_found")

    now = _db_now(db)
    db.execute(
        update(artifact_locations)
        .where(artifact_locations.c.location_id == lid, artifact_locations.c.project_id == pid)
        .values(status="corrupted", last_error_code=code, updated_at=now)
    )
    updated = db.execute(
        select(artifact_locations).where(
            artifact_locations.c.project_id == pid,
            artifact_locations.c.location_id == lid,
        )
    ).mappings().one()
    return _location_from_row(updated)


def verify_and_disable_corrupted_hub_location(
    uow,
    project_id: str,
    store: ArtifactStore,
    location: ArtifactLocationRecord,
) -> bool:
    """校验 Hub 盘面上的制品归档；文件缺失或被篡改时标为 corrupted 并返回 False。"""
    db = uow.connection
    require_transaction(db)
    pid = _require_identifier(project_id, "artifact_project_invalid")
    if not isinstance(location, ArtifactLocationRecord):
        raise ArtifactContentError("artifact_location_invalid")
    if location.project_id != pid or location.store_kind != "hub":
        raise ArtifactContentError("artifact_location_scope_invalid")

    content_row = db.execute(
        select(artifact_contents).where(
            artifact_contents.c.project_id == pid,
            artifact_contents.c.archive_digest == location.archive_digest,
        )
    ).mappings().one_or_none()
    if content_row is None:
        mark_artifact_location_corrupted_in_uow(
            uow, pid, location.location_id, error_code="artifact_not_registered",
        )
        return False

    expected = ArtifactContent.model_validate(content_row["content_json"])
    try:
        actual = verify_local_artifact_content(
            store,
            location.storage_id,
            expected_platform=expected.platform,
            expected_digest=expected.archive_digest,
        )
        if actual != expected:
            raise ArtifactContentError("artifact_receipt_mismatch")
    except ArtifactContentError as error:
        mark_artifact_location_corrupted_in_uow(
            uow, pid, location.location_id, error_code=error.code,
        )
        return False

    now = _db_now(db)
    current = db.execute(
        select(artifact_locations.c.status).where(
            artifact_locations.c.project_id == pid,
            artifact_locations.c.location_id == location.location_id,
        )
    ).scalar_one_or_none()
    if current is None:
        raise ArtifactContentError("artifact_location_not_found")
    if current in ("verified", "corrupted"):
        db.execute(
            update(artifact_locations)
            .where(
                artifact_locations.c.project_id == pid,
                artifact_locations.c.location_id == location.location_id,
            )
            .values(status="verified", last_verified_at=now, last_error_code=None, updated_at=now)
        )
    return True


def register_build_artifacts_in_uow(
    uow,
    record,
    verified,
) -> tuple[ArtifactLocationRecord, ...]:
    """构建内容登记回调：把一次构建核验出的全部唯一制品内容和对应位置写入目录。"""
    contents = tuple(getattr(verified, "contents", ()) or ())
    if not contents:
        return ()
    archive_store_id = getattr(verified, "archive_store_id", None)
    runner_id = getattr(verified, "runner_id", None)
    store_kind = "node_archive_store" if archive_store_id is not None else "hub"
    registered: list[ArtifactLocationRecord] = []
    seen_digests: set[str] = set()
    for content in contents:
        if content.archive_digest in seen_digests:
            continue
        seen_digests.add(content.archive_digest)
        registered.append(
            register_artifact_location_in_uow(
                uow,
                record.project_id,
                content,
                store_kind=store_kind,
                archive_store_id=archive_store_id,
                runner_id=runner_id if store_kind == "node_archive_store" else None,
                source_kind="build",
                source_operation_id=record.operation_id,
            )
        )
    return tuple(registered)
