"""按项目、目标安装和平台登记构建节点及归档库的读写双方。"""

from dataclasses import dataclass
import os
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from database.readiness import require_maintenance_role
from modules.delivery.deployment_tables import delivery_archive_stores, delivery_targets, project_build_bindings
from modules.delivery.errors import BuildBoundaryError
from modules.delivery.target_facts import (
    lock_target_execution, read_target, stopped_binding_operations, target_reconciliation_pending,
)
from modules.execution.registry import read_runner
from modules.execution.tables import resource_runners
from packages.contracts.deployments.records import ReleaseManifest
from packages.contracts.execution.protocol import DEVELOPMENT_BACKEND
from packages.contracts.releases.build_requests import BuildPlatform

DESTINATION_ENV = "CLOUDHELM_BUILD_ARTIFACT_DESTINATION"
ArtifactDestination = Literal["node", "hub"]


@dataclass(frozen=True)
class ResolvedBuildTarget:
    runner_id: str
    platform: BuildPlatform
    target_id: str
    installation_id: str
    artifact_destination: ArtifactDestination
    archive_store_id: str | None


def target_build_required() -> bool:
    return os.environ.get("CLOUDHELM_TARGET_BUILD_REQUIRED") == "1"


def register_build_binding(uow, project_id, *, target_id, installation_id, runner_id, archive_store_id=None):
    """维护端核对节点上报后登记。重复登记必须一致，换机时保留旧库和原操作。"""
    db = uow.connection
    require_maintenance_role(db)
    lock_target_execution(db, installation_id)
    target = read_target(db, project_id, target_id, installation_id)
    if target_reconciliation_pending(db, installation_id):
        raise BuildBoundaryError("target_executor_reconciliation_pending")
    stopped_binding_operations(db, installation_id)
    runner = read_runner(uow, runner_id)
    if runner.backend != DEVELOPMENT_BACKEND or runner.platform != target.platform:
        raise BuildBoundaryError("target_build_runner_unavailable")
    if runner.physical_host_id != target.physical_host_id:
        raise BuildBoundaryError("target_build_host_mismatch")
    if archive_store_id is not None:
        store = delivery_archive_stores.c
        if not db.scalar(select(store.archive_store_id).where(
            store.archive_store_id == archive_store_id, store.physical_host_id == target.physical_host_id,
            store.runner_id == runner_id,
        )):
            raise BuildBoundaryError("target_build_archive_store_mismatch")
    key = dict(project_id=project_id, installation_id=installation_id, platform=target.platform)
    values = dict(**key, target_id=target_id, runner_id=runner_id, archive_store_id=archive_store_id)
    db.execute(insert(project_build_bindings).values(**values).on_conflict_do_nothing())
    current = db.execute(select(project_build_bindings).filter_by(**key)).mappings().one()
    if current != values:
        raise BuildBoundaryError("target_build_binding_conflict")


def resolve_build_runner(
    project_id: str,
    *,
    connection=None,
    installation_id: str | None = None,
    platform: BuildPlatform | None = None,
) -> ResolvedBuildTarget | None:
    destination = os.environ.get(DESTINATION_ENV, "").strip()
    required = target_build_required()
    if destination not in ("", "node", "hub") or (required and destination == "hub"):
        raise BuildBoundaryError("target_build_destination_invalid")
    local = not required and not installation_id and destination != "node"
    if connection is None:
        if local:
            return None
        raise BuildBoundaryError("target_build_binding_missing")

    binding = project_build_bindings.c
    target, store = delivery_targets.c, delivery_archive_stores.c
    runner = resource_runners.c.registration_json
    query = (
        select(project_build_bindings, target.physical_host_id, runner["physical_host_id"].astext.label("runner_host"),
               runner["archive_store_id"].astext.label("writer_store"),
               store.physical_host_id.label("store_host"), store.runner_id.label("writer"))
        .select_from(project_build_bindings)
        .join(delivery_targets)
        .join(resource_runners, resource_runners.c.executor_instance_id == binding.runner_id)
        .outerjoin(delivery_archive_stores, store.archive_store_id == binding.archive_store_id)
        .where(binding.project_id == project_id, binding.installation_id == target.installation_id)
    )
    if installation_id is not None:
        query = query.where(binding.installation_id == installation_id)
    if platform is not None:
        query = query.where(binding.platform == platform)
    rows = connection.execute(query.limit(2)).mappings().all()
    if not rows:
        if local and not connection.scalar(select(binding.project_id).where(binding.project_id == project_id).limit(1)):
            return None
        raise BuildBoundaryError("target_build_binding_missing")
    if len(rows) != 1:
        raise BuildBoundaryError("target_build_binding_ambiguous")
    row = rows[0]
    if row["runner_host"] != row["physical_host_id"]:
        raise BuildBoundaryError("target_build_host_mismatch")
    archive = row["archive_store_id"]
    if archive is None:
        if required or destination == "node":
            raise BuildBoundaryError("target_build_archive_store_missing")
    else:
        # 指定了节点归档库的项目不能因 Worker 的全局配置而把镜像传到 Hub。
        if destination == "hub":
            raise BuildBoundaryError("target_build_destination_invalid")
        if (row["store_host"] != row["physical_host_id"] or row["writer"] != row["runner_id"]
                or row["writer_store"] != archive):
            raise BuildBoundaryError("target_build_archive_store_mismatch")
    return ResolvedBuildTarget(runner_id=row["runner_id"], platform=row["platform"],
        target_id=row["target_id"], installation_id=row["installation_id"],
        artifact_destination="node" if archive is not None else "hub", archive_store_id=archive)


def required_build_runner(
    project_id: str,
    *,
    connection=None,
    installation_id: str | None = None,
    platform: BuildPlatform | None = None,
) -> str | None:
    resolved = resolve_build_runner(project_id, connection=connection, installation_id=installation_id, platform=platform)
    return resolved.runner_id if resolved else None


def check_target_archive(
    manifest: ReleaseManifest,
    *,
    connection=None,
    installation_id: str | None = None,
) -> None:
    if manifest.node_runner_id is None:
        if target_build_required():
            raise BuildBoundaryError("target_build_node_archive_required")
        return
    resolved = resolve_build_runner(manifest.project_id, connection=connection, installation_id=installation_id,
                                    platform=manifest.definition.platform)
    if resolved is None or resolved.runner_id != manifest.node_runner_id:
        raise BuildBoundaryError("target_build_runner_mismatch")
    if resolved.archive_store_id is None or resolved.archive_store_id != manifest.archive_store_id:
        raise BuildBoundaryError("target_build_archive_store_mismatch")
