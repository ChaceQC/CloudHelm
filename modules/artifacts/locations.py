"""按项目、目标安装和平台查询可读制品副本，并在坏副本出现时自动切换。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, select

from modules.artifacts.content_store import ArtifactStore
from modules.artifacts.errors import ArtifactContentError
from modules.artifacts.registry_store import verify_local_artifact_content
from modules.artifacts.tables import artifact_contents, artifact_locations
from modules.delivery.deployment_tables import (
    delivery_archive_stores,
    delivery_targets,
    project_build_bindings,
)
from modules.execution.tables import resource_runners
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    ArtifactDeliveryResolution,
    ArtifactDeliveryRoute,
    ArtifactLocationRecord,
    MissingArtifactLocation,
)


@dataclass(frozen=True)
class _ReadableNodeStore:
    archive_store_id: str
    runner_id: str
    physical_host_id: str


def _row_to_location(row: Mapping[str, Any]) -> ArtifactLocationRecord:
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


def _readable_node_stores(
    connection,
    *,
    project_id: str,
    installation_id: str,
    target_platform: str,
) -> dict[str, _ReadableNodeStore]:
    """根据项目构建绑定、目标安装和归档库记录，找出目标安装有权只读的同机归档库。"""
    binding = project_build_bindings.c
    target = delivery_targets.c
    store = delivery_archive_stores.c
    runner = resource_runners.c

    rows = connection.execute(
        select(
            binding.archive_store_id,
            binding.runner_id,
            target.physical_host_id.label("target_host"),
            store.physical_host_id.label("store_host"),
            store.runner_id.label("store_runner_id"),
            runner.registration_json.label("runner_registration"),
        )
        .select_from(project_build_bindings)
        .join(
            delivery_targets,
            and_(
                target.project_id == binding.project_id,
                target.target_id == binding.target_id,
                target.installation_id == binding.installation_id,
            ),
        )
        .join(delivery_archive_stores, store.archive_store_id == binding.archive_store_id)
        .outerjoin(resource_runners, runner.executor_instance_id == binding.runner_id)
        .where(
            binding.project_id == project_id,
            binding.installation_id == installation_id,
            binding.platform == target_platform,
            binding.archive_store_id.is_not(None),
        )
    ).mappings().all()

    readable: dict[str, _ReadableNodeStore] = {}
    for row in rows:
        store_id = row["archive_store_id"]
        target_host = row["target_host"]
        if not store_id or row["store_host"] != target_host or row["store_runner_id"] != row["runner_id"]:
            continue
        reg = row["runner_registration"]
        if isinstance(reg, Mapping):
            runner_host = reg.get("physical_host_id")
            if runner_host is not None and runner_host != target_host:
                continue
            runner_store = reg.get("archive_store_id")
            if runner_store is not None and runner_store != store_id:
                continue
        readable[store_id] = _ReadableNodeStore(
            archive_store_id=store_id,
            runner_id=row["runner_id"],
            physical_host_id=target_host,
        )
    return readable


def _matches_node_store(location: ArtifactLocationRecord, readable: dict[str, _ReadableNodeStore]) -> _ReadableNodeStore | None:
    if location.store_kind != "node_archive_store" or location.archive_store_id is None:
        return None
    candidate = readable.get(location.archive_store_id)
    if candidate is None:
        return None
    if location.runner_id is not None and location.runner_id != candidate.runner_id:
        return None
    if location.physical_host_id is not None and location.physical_host_id != candidate.physical_host_id:
        return None
    return candidate


def _content_matches_artifact(content_row: Mapping[str, Any], artifact: Any, target_platform: str) -> str | None:
    if content_row["platform"] != target_platform:
        return "artifact_platform_mismatch"
    if content_row["storage_id"] != artifact.storage_id:
        return "artifact_content_mismatch"
    expected_checks = (
        ("archive_bytes", "size_bytes"),
        ("manifest_digest", "manifest_digest"),
        ("config_digest", "config_digest"),
        ("image_id", "image_id"),
    )
    for attr_name, col_name in expected_checks:
        if hasattr(artifact, attr_name):
            attr_value = getattr(artifact, attr_name)
            if attr_value is not None and content_row[col_name] != attr_value:
                return "artifact_content_mismatch"
    return None


def list_artifact_locations(
    connection,
    project_id: str,
    archive_digest: str,
    *,
    only_verified: bool = True,
) -> tuple[ArtifactLocationRecord, ...]:
    """查询项目下某份制品的存放位置，同机归档库排在 Hub 之前。"""
    stmt = select(artifact_locations).where(
        artifact_locations.c.project_id == project_id,
        artifact_locations.c.archive_digest == archive_digest,
    )
    if only_verified:
        stmt = stmt.where(artifact_locations.c.status == "verified")
    rows = connection.execute(stmt).mappings().all()
    records = [_row_to_location(row) for row in rows]
    records.sort(
        key=lambda item: (
            0 if item.store_kind == "node_archive_store" else 1,
            -item.last_verified_at.timestamp(),
            item.location_id,
        )
    )
    return tuple(records)


def resolve_artifact_delivery_routes(
    connection,
    project_id: str,
    artifacts: Iterable[Any],
    *,
    installation_id: str,
    target_platform: str,
    hub_store: ArtifactStore | None = None,
) -> ArtifactDeliveryResolution:
    """按项目、目标安装和平台为每个服务挑选可读制品副本，坏副本自动跳过切换。"""
    readable = _readable_node_stores(
        connection,
        project_id=project_id,
        installation_id=installation_id,
        target_platform=target_platform,
    )
    routes: list[ArtifactDeliveryRoute] = []
    missing: list[MissingArtifactLocation] = []

    for artifact in sorted(artifacts, key=lambda item: item.role):
        role = artifact.role
        storage_id = artifact.storage_id
        archive_digest = artifact.archive_digest
        if artifact.platform != target_platform:
            missing.append(MissingArtifactLocation(
                role=role,
                archive_digest=archive_digest,
                storage_id=storage_id,
                reason="artifact_platform_mismatch",
            ))
            continue

        content_row = connection.execute(
            select(artifact_contents).where(
                artifact_contents.c.project_id == project_id,
                artifact_contents.c.archive_digest == archive_digest,
            )
        ).mappings().one_or_none()
        if content_row is None:
            missing.append(MissingArtifactLocation(
                role=role,
                archive_digest=archive_digest,
                storage_id=storage_id,
                reason="artifact_not_registered",
            ))
            continue

        mismatch_reason = _content_matches_artifact(content_row, artifact, target_platform)
        if mismatch_reason is not None:
            missing.append(MissingArtifactLocation(
                role=role,
                archive_digest=archive_digest,
                storage_id=storage_id,
                reason=mismatch_reason,
            ))
            continue

        all_locations = list_artifact_locations(
            connection, project_id, archive_digest, only_verified=False,
        )
        selected: ArtifactDeliveryRoute | None = None
        saw_corrupted = False
        saw_disabled = False

        # 优先尝试目标安装同机有权只读的节点归档库副本。
        for loc in all_locations:
            node_store = _matches_node_store(loc, readable)
            if node_store is None:
                continue
            if loc.status == "verified":
                selected = ArtifactDeliveryRoute(
                    role=role,
                    storage_id=storage_id,
                    archive_digest=archive_digest,
                    platform=target_platform,
                    location_id=loc.location_id,
                    mode="node_local",
                    archive_store_id=node_store.archive_store_id,
                    runner_id=node_store.runner_id,
                )
                break
            if loc.status == "corrupted":
                saw_corrupted = True
            elif loc.status == "disabled":
                saw_disabled = True

        # 同机无可用副本时自动回退到已验证的 Hub 副本。
        if selected is None:
            expected_content = (
                ArtifactContent.model_validate(content_row["content_json"])
                if hub_store is not None
                else None
            )
            for loc in all_locations:
                if loc.store_kind != "hub":
                    continue
                if loc.status == "corrupted":
                    saw_corrupted = True
                    continue
                if loc.status == "disabled":
                    saw_disabled = True
                    continue
                if hub_store is not None:
                    try:
                        actual = verify_local_artifact_content(
                            hub_store,
                            loc.storage_id,
                            expected_platform=target_platform,
                            expected_digest=loc.archive_digest,
                        )
                        if actual != expected_content:
                            raise ArtifactContentError("artifact_receipt_mismatch")
                    except ArtifactContentError:
                        saw_corrupted = True
                        continue
                selected = ArtifactDeliveryRoute(
                    role=role,
                    storage_id=storage_id,
                    archive_digest=archive_digest,
                    platform=target_platform,
                    location_id=loc.location_id,
                    mode="hub_pull",
                    archive_store_id=None,
                    runner_id=None,
                )
                break

        if selected is not None:
            routes.append(selected)
        else:
            if saw_corrupted:
                reason = "artifact_location_corrupted"
            elif saw_disabled:
                reason = "artifact_location_disabled"
            elif not all_locations:
                reason = "artifact_location_missing"
            else:
                reason = "artifact_location_unavailable"
            missing.append(MissingArtifactLocation(
                role=role,
                archive_digest=archive_digest,
                storage_id=storage_id,
                reason=reason,
            ))

    return ArtifactDeliveryResolution(routes=tuple(routes), missing=tuple(missing))


def check_planned_artifact_routes(
    connection,
    project_id: str,
    planned_routes: tuple[ArtifactDeliveryRoute, ...],
    *,
    installation_id: str,
    target_platform: str,
    expected_artifacts: Iterable[Any] | None = None,
    hub_store: ArtifactStore | None = None,
) -> tuple[bool, str | None]:
    """核对已规划的制品读取路径是否仍有效可达；失效时要求重新规划并审批。"""
    if expected_artifacts is not None:
        expected_list = tuple(expected_artifacts)
        expected_by_role = {item.role: item for item in expected_list}
        planned_by_role = {route.role: route for route in planned_routes}
        if len(planned_by_role) != len(planned_routes) or set(planned_by_role) != set(expected_by_role):
            return False, "artifact_route_replan_required"
        for role, artifact in expected_by_role.items():
            route = planned_by_role[role]
            if route.platform != target_platform or artifact.platform != target_platform:
                return False, "artifact_platform_mismatch"
            if route.storage_id != artifact.storage_id or route.archive_digest != artifact.archive_digest:
                return False, "artifact_route_replan_required"

    if not planned_routes:
        return True, None

    readable = _readable_node_stores(
        connection,
        project_id=project_id,
        installation_id=installation_id,
        target_platform=target_platform,
    )
    for route in planned_routes:
        if route.platform != target_platform:
            return False, "artifact_platform_mismatch"
        content_row = connection.execute(
            select(artifact_contents).where(
                artifact_contents.c.project_id == project_id,
                artifact_contents.c.archive_digest == route.archive_digest,
            )
        ).mappings().one_or_none()
        if content_row is None:
            return False, "artifact_not_registered"
        if content_row["platform"] != target_platform:
            return False, "artifact_platform_mismatch"
        if content_row["storage_id"] != route.storage_id:
            return False, "artifact_content_mismatch"

        loc_row = connection.execute(
            select(artifact_locations).where(
                artifact_locations.c.project_id == project_id,
                artifact_locations.c.location_id == route.location_id,
            )
        ).mappings().one_or_none()
        if loc_row is None:
            return False, "artifact_route_replan_required"
        loc = _row_to_location(loc_row)
        if loc.archive_digest != route.archive_digest or loc.storage_id != route.storage_id:
            return False, "artifact_route_replan_required"
        if loc.status == "corrupted":
            return False, "artifact_location_corrupted"
        if loc.status == "disabled":
            return False, "artifact_location_disabled"
        if loc.status != "verified":
            return False, "artifact_route_replan_required"

        if route.mode == "node_local":
            node_store = _matches_node_store(loc, readable)
            if (
                node_store is None
                or loc.archive_store_id != route.archive_store_id
                or node_store.runner_id != route.runner_id
            ):
                return False, "artifact_route_replan_required"
        elif route.mode == "hub_pull":
            if loc.store_kind != "hub" or route.archive_store_id is not None or route.runner_id is not None:
                return False, "artifact_route_replan_required"
            if hub_store is not None:
                expected_content = ArtifactContent.model_validate(content_row["content_json"])
                try:
                    actual = verify_local_artifact_content(
                        hub_store,
                        loc.storage_id,
                        expected_platform=target_platform,
                        expected_digest=loc.archive_digest,
                    )
                    if actual != expected_content:
                        raise ArtifactContentError("artifact_receipt_mismatch")
                except ArtifactContentError:
                    return False, "artifact_location_corrupted"
        else:
            return False, "artifact_route_replan_required"
    return True, None


def verify_registry_artifacts_registered(
    connection,
    project_id: str,
    registry_sources: Iterable[Any],
    *,
    artifacts: Iterable[Any] | None = None,
) -> tuple[bool, tuple[str, ...]]:
    """检查计划中的镜像仓库来源是否都已通过拉回校验并登记为当前项目的有效制品。"""
    sources = tuple(registry_sources)
    if not sources:
        return True, ()

    artifacts_by_role = {item.role: item for item in artifacts} if artifacts is not None else {}
    unverified: list[str] = []

    for source in sources:
        artifact = artifacts_by_role.get(source.role)
        stmt = select(artifact_contents).where(
            artifact_contents.c.project_id == project_id,
            artifact_contents.c.platform == source.platform,
            artifact_contents.c.manifest_digest == source.manifest_digest,
            artifact_contents.c.config_digest == source.config_digest,
        )
        if artifact is not None:
            stmt = stmt.where(artifact_contents.c.archive_digest == artifact.archive_digest)
        rows = connection.execute(stmt).mappings().all()
        if not rows:
            unverified.append(f"{source.role}:{source.manifest_digest}")
            continue

        verified = False
        for row in rows:
            if row["source_kind"] == "registry_download":
                verified = True
                break
            loc_rows = connection.execute(
                select(artifact_locations.c.metadata_json, artifact_locations.c.status).where(
                    artifact_locations.c.project_id == project_id,
                    artifact_locations.c.archive_digest == row["archive_digest"],
                )
            ).mappings().all()
            for loc_row in loc_rows:
                meta = loc_row["metadata_json"]
                if not isinstance(meta, Mapping) or not meta.get("registry_verified"):
                    continue
                refs = meta.get("registry_references")
                if isinstance(refs, list) and refs:
                    if source.reference in refs:
                        verified = True
                        break
                elif meta.get("manifest_digest") in (None, source.manifest_digest):
                    verified = True
                    break
            if verified:
                break

        if not verified:
            unverified.append(f"{source.role}:{source.manifest_digest}")

    return not unverified, tuple(unverified)
