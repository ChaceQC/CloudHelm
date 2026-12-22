"""桌面 L3 只向当前项目的目标机发送源码，镜像保留在构建节点。"""

import os

from modules.delivery.errors import BuildBoundaryError
from packages.contracts.p1.delivery_records import ReleaseManifest

RUNNER_ENV = "CLOUDHELM_INDEPENDENT_BUILD_RUNNER_ID"
DESTINATION_ENV = "CLOUDHELM_BUILD_ARTIFACT_DESTINATION"
INSTALLATION_ENV = "CLOUDHELM_BUILD_TARGET_INSTALLATION_ID"


def target_build_required() -> bool:
    return os.environ.get("CLOUDHELM_TARGET_BUILD_REQUIRED") == "1"


def required_build_runner(project_id: str) -> str | None:
    if not target_build_required():
        return None
    project = os.environ.get("CLOUDHELM_BUILD_TARGET_PROJECT_ID")
    runner = os.environ.get(RUNNER_ENV)
    if not project or not runner or not os.environ.get(INSTALLATION_ENV):
        raise BuildBoundaryError("target_build_not_configured")
    if os.environ.get(DESTINATION_ENV) != "node":
        raise BuildBoundaryError("target_build_destination_invalid")
    if project != project_id:
        raise BuildBoundaryError("target_build_project_mismatch")
    return runner


def check_target_archive(manifest: ReleaseManifest) -> None:
    runner = required_build_runner(manifest.project_id)
    if runner is None:
        return
    if manifest.node_runner_id is None:
        raise BuildBoundaryError("target_build_node_archive_required")
    if manifest.node_runner_id != runner:
        raise BuildBoundaryError("target_build_runner_mismatch")


def check_target_installation(installation_id: str) -> None:
    configured = os.environ.get(INSTALLATION_ENV)
    if target_build_required() and configured and installation_id != configured:
        raise BuildBoundaryError("target_build_installation_mismatch")
