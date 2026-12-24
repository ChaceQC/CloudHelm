"""按项目目标绑定解析独立构建 Runner，移除单项目环境变量锁。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from typing import Literal

from sqlalchemy import select

from modules.delivery.deployment_tables import delivery_targets, environment_bindings
from modules.delivery.errors import BuildBoundaryError
from modules.execution.tables import resource_runner_credentials, resource_runners
from packages.contracts.p1.build_requests import BuildPlatform
from packages.contracts.p1.delivery_records import EnvironmentBinding, ReleaseManifest, TargetRegistration
from packages.contracts.p1.resource_protocol import DEVELOPMENT_BACKEND, RunnerRegistration

RUNNER_ENV = "CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID"
DESTINATION_ENV = "CLOUDHELM_BUILD_ARTIFACT_DESTINATION"
ArtifactDestination = Literal["node", "hub"]


@dataclass(frozen=True)
class ResolvedBuildTarget:
    runner_id: str
    platform: BuildPlatform = "linux/amd64"
    target_id: str | None = None
    installation_id: str | None = None
    artifact_destination: ArtifactDestination = "node"


def target_build_required() -> bool:
    return os.environ.get("CLOUDHELM_TARGET_BUILD_REQUIRED") == "1"


def _configured_destination() -> ArtifactDestination:
    raw = os.environ.get(DESTINATION_ENV, "node").strip() or "node"
    if raw not in {"node", "hub"}:
        raise BuildBoundaryError("target_build_destination_invalid")
    return raw


def _installation_tag(installation_id: str) -> str:
    return "l3-" + hashlib.sha256(installation_id.encode("utf-8")).hexdigest()[:12]


def _runner_matches_target(runner: RunnerRegistration, target: TargetRegistration) -> bool:
    tag = _installation_tag(target.installation_id)
    return (
        runner.executor_instance_id == f"{tag}-builder"
        or runner.executor_instance_id.startswith(tag + "-")
        or runner.host_resource_pool_id.startswith(tag + "-")
        or runner.physical_host_id == target.installation_id
        or target.installation_id in runner.executor_instance_id
        or target.installation_id in runner.host_resource_pool_id
    )


def _project_targets(
    connection,
    project_id: str,
    *,
    installation_id: str | None = None,
) -> tuple[TargetRegistration, ...]:
    query = select(delivery_targets.c.registration_json).where(delivery_targets.c.project_id == project_id)
    if installation_id is not None:
        query = query.where(delivery_targets.c.installation_id == installation_id)
    targets = [TargetRegistration.model_validate(item) for item in connection.scalars(query).all()]
    if not targets:
        return ()
    bound_rows = connection.scalars(
        select(environment_bindings.c.value_json).where(environment_bindings.c.project_id == project_id)
    ).all()
    bound_installations = {EnvironmentBinding.model_validate(item).installation_id for item in bound_rows}
    targets.sort(key=lambda item: (item.installation_id not in bound_installations, item.target_id, item.installation_id))
    return tuple(targets)


def _development_runners(connection) -> tuple[tuple[RunnerRegistration, bool], ...]:
    enrolled_pools = set(
        connection.scalars(
            select(resource_runner_credentials.c.host_resource_pool_id).where(
                resource_runner_credentials.c.revoked.is_(False),
            )
        ).all()
    )
    rows = connection.scalars(select(resource_runners.c.registration_json)).all()
    runners: list[tuple[RunnerRegistration, bool]] = []
    for raw in rows:
        runner = RunnerRegistration.model_validate(raw)
        if runner.backend == DEVELOPMENT_BACKEND:
            runners.append((runner, runner.host_resource_pool_id in enrolled_pools))
    runners.sort(key=lambda item: (not item[1], item[0].executor_instance_id))
    return tuple(runners)


def resolve_build_runner(
    project_id: str,
    *,
    connection=None,
    installation_id: str | None = None,
    platform: BuildPlatform | None = None,
) -> ResolvedBuildTarget | None:
    destination = _configured_destination()
    env_runner = os.environ.get(RUNNER_ENV, "").strip() or None
    if connection is None:
        if env_runner is None:
            return None
        return ResolvedBuildTarget(
            runner_id=env_runner,
            platform=platform or "linux/amd64",
            installation_id=installation_id,
            artifact_destination=destination,
        )

    targets = _project_targets(connection, project_id, installation_id=installation_id)
    runners = _development_runners(connection)

    for target in targets:
        if platform is not None and target.platform != platform:
            continue
        for runner, _ in runners:
            if runner.platform != target.platform:
                continue
            if _runner_matches_target(runner, target):
                return ResolvedBuildTarget(
                    runner_id=runner.executor_instance_id,
                    platform=runner.platform,
                    target_id=target.target_id,
                    installation_id=target.installation_id,
                    artifact_destination=destination,
                )

    if env_runner is not None:
        matched = next((runner for runner, _ in runners if runner.executor_instance_id == env_runner), None)
        if matched is not None:
            if platform is not None and matched.platform != platform:
                return None
            paired = next((item for item in targets if item.platform == matched.platform), None)
            return ResolvedBuildTarget(
                runner_id=matched.executor_instance_id,
                platform=matched.platform,
                target_id=paired.target_id if paired is not None else None,
                installation_id=paired.installation_id if paired is not None else installation_id,
                artifact_destination=destination,
            )
        paired = next((item for item in targets if platform is None or item.platform == platform), None)
        return ResolvedBuildTarget(
            runner_id=env_runner,
            platform=platform or (paired.platform if paired is not None else "linux/amd64"),
            target_id=paired.target_id if paired is not None else None,
            installation_id=paired.installation_id if paired is not None else installation_id,
            artifact_destination=destination,
        )

    enrolled = [runner for runner, is_enrolled in runners if is_enrolled]
    if platform is not None:
        enrolled = [runner for runner in enrolled if runner.platform == platform]
    elif targets:
        target_platforms = {target.platform for target in targets}
        enrolled = [runner for runner in enrolled if runner.platform in target_platforms]
    if len(enrolled) == 1:
        runner = enrolled[0]
        paired = next((item for item in targets if item.platform == runner.platform), None)
        return ResolvedBuildTarget(
            runner_id=runner.executor_instance_id,
            platform=runner.platform,
            target_id=paired.target_id if paired is not None else None,
            installation_id=paired.installation_id if paired is not None else installation_id,
            artifact_destination=destination,
        )
    return None


def required_build_runner(
    project_id: str,
    *,
    connection=None,
    installation_id: str | None = None,
    platform: BuildPlatform | None = None,
) -> str | None:
    if not target_build_required():
        return None
    if _configured_destination() != "node":
        raise BuildBoundaryError("target_build_destination_invalid")
    resolved = resolve_build_runner(
        project_id,
        connection=connection,
        installation_id=installation_id,
        platform=platform,
    )
    if resolved is None:
        raise BuildBoundaryError("target_build_not_configured")
    return resolved.runner_id


def check_target_archive(
    manifest: ReleaseManifest,
    *,
    connection=None,
    installation_id: str | None = None,
) -> None:
    runner = required_build_runner(
        manifest.project_id,
        connection=connection,
        installation_id=installation_id,
        platform=manifest.definition.platform,
    )
    if runner is None:
        return
    if manifest.node_runner_id is None:
        raise BuildBoundaryError("target_build_node_archive_required")
    if manifest.node_runner_id != runner:
        raise BuildBoundaryError("target_build_runner_mismatch")


def check_target_installation(
    installation_id: str,
    *,
    project_id: str | None = None,
    connection=None,
    node_runner_id: str | None = None,
) -> None:
    if not target_build_required() or connection is None or project_id is None:
        return
    targets = _project_targets(connection, project_id, installation_id=installation_id)
    if not targets:
        raise BuildBoundaryError("target_build_installation_mismatch")
    if node_runner_id is not None:
        resolved = resolve_build_runner(
            project_id,
            connection=connection,
            installation_id=installation_id,
        )
        if resolved is not None and resolved.runner_id != node_runner_id:
            raise BuildBoundaryError("target_build_installation_mismatch")
