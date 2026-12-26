"""制品内容校验、持久化登记与多副本读取路径查询模块。"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from modules.artifacts.content_store import ArtifactStore
    from modules.artifacts.errors import ArtifactContentError
    from modules.artifacts.locations import (
        check_planned_artifact_routes,
        list_artifact_locations,
        resolve_artifact_delivery_routes,
        verify_registry_artifacts_registered,
    )
    from modules.artifacts.oci_archive import inspect_oci_archive
    from modules.artifacts.registry_store import (
        ArtifactError,
        mark_artifact_location_corrupted_in_uow,
        register_artifact_content_in_uow,
        register_artifact_location_in_uow,
        register_build_artifacts_in_uow,
        verify_and_disable_corrupted_hub_location,
        verify_local_artifact_content,
        verify_node_artifact_content,
    )
    from modules.artifacts.tables import artifact_contents, artifact_locations

_EXPORTS: dict[str, tuple[str, str]] = {
    "ArtifactContentError": ("modules.artifacts.errors", "ArtifactContentError"),
    "ArtifactError": ("modules.artifacts.registry_store", "ArtifactError"),
    "ArtifactStore": ("modules.artifacts.content_store", "ArtifactStore"),
    "artifact_contents": ("modules.artifacts.tables", "artifact_contents"),
    "artifact_locations": ("modules.artifacts.tables", "artifact_locations"),
    "check_planned_artifact_routes": ("modules.artifacts.locations", "check_planned_artifact_routes"),
    "inspect_oci_archive": ("modules.artifacts.oci_archive", "inspect_oci_archive"),
    "list_artifact_locations": ("modules.artifacts.locations", "list_artifact_locations"),
    "mark_artifact_location_corrupted_in_uow": (
        "modules.artifacts.registry_store",
        "mark_artifact_location_corrupted_in_uow",
    ),
    "register_artifact_content_in_uow": (
        "modules.artifacts.registry_store",
        "register_artifact_content_in_uow",
    ),
    "register_artifact_location_in_uow": (
        "modules.artifacts.registry_store",
        "register_artifact_location_in_uow",
    ),
    "register_build_artifacts_in_uow": (
        "modules.artifacts.registry_store",
        "register_build_artifacts_in_uow",
    ),
    "resolve_artifact_delivery_routes": (
        "modules.artifacts.locations",
        "resolve_artifact_delivery_routes",
    ),
    "verify_and_disable_corrupted_hub_location": (
        "modules.artifacts.registry_store",
        "verify_and_disable_corrupted_hub_location",
    ),
    "verify_local_artifact_content": (
        "modules.artifacts.registry_store",
        "verify_local_artifact_content",
    ),
    "verify_node_artifact_content": (
        "modules.artifacts.registry_store",
        "verify_node_artifact_content",
    ),
    "verify_registry_artifacts_registered": (
        "modules.artifacts.locations",
        "verify_registry_artifacts_registered",
    ),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
