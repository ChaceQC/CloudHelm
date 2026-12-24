"""根据候选构建定义解析通用多入口预览配置或产物核验摘要。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.queries import read_build_intent
from packages.contracts.p0.engineering_contracts import EngineeringRef
from packages.contracts.p1.project_descriptor import (
    PreviewMode,
    ProjectCommandSpec,
    ProjectMigrationConfig,
    ProjectPreviewEntry,
    ProjectPreviewResourceLimit,
)
from packages.contracts.p1.resource_protocol import canonical_digest

ARTIFACT_REVIEW_DATASET = {
    "profile": "artifact-review-r1",
    "mode": "artifact_review",
    "production_data": False,
}


@dataclass(frozen=True)
class PreviewProfile:
    mode: PreviewMode
    entry_service: str | None
    container_port: int | None
    health_path: str
    docs_path: str | None
    test_config_ref: EngineeringRef
    dataset_ref: EngineeringRef
    entries: tuple[ProjectPreviewEntry, ...] = ()
    has_migrations: bool = False
    migration_config: ProjectMigrationConfig | None = None
    resources: dict[str, ProjectPreviewResourceLimit] = field(default_factory=dict)
    default_resources: ProjectPreviewResourceLimit | None = None
    env_binding_id: str | None = None
    parameters: dict[str, str] = field(default_factory=dict)
    seed_command: ProjectCommandSpec | None = None


def _ref(kind: Literal["environment_config", "artifact"], name: str, payload: dict) -> EngineeringRef:
    return EngineeringRef(
        kind=kind,
        object_id=name,
        revision="1",
        authority="workspaces",
        digest=canonical_digest(payload),
        digest_algorithm="sha256",
    )


def describe_preview_profile(connection, candidate) -> PreviewProfile:
    _, build = read_build_intent(connection, candidate.build_operation_id)
    definition = build.fixed_inputs.definition
    declared = definition.preview
    migration_config = definition.migration_config
    has_migrations = migration_config is not None or bool(getattr(definition, "has_migrations", False))

    if declared.mode == "none":
        config_payload = {
            "profile": "artifact-review-r1",
            "mode": "none",
            "services": list(definition.output_roles),
            "compose_digest": definition.compose.digest,
        }
        return PreviewProfile(
            mode="none",
            entry_service=None,
            container_port=None,
            health_path="/",
            docs_path=None,
            entries=(),
            has_migrations=has_migrations,
            migration_config=migration_config,
            test_config_ref=_ref("environment_config", "artifact-review-config-r1", config_payload),
            dataset_ref=_ref("artifact", "artifact-review-dataset-r1", ARTIFACT_REVIEW_DATASET),
        )

    entries = declared.all_entries()
    role_set = set(definition.output_roles)
    if not entries or any(entry.service not in role_set for entry in entries):
        raise TaskBoundaryError("preview_profile_not_supported")

    primary = entries[0]
    config_payload: dict[str, object] = {
        "profile": f"{declared.mode}-candidate-preview-r1",
        "mode": declared.mode,
        "services": list(definition.output_roles),
        "entry_service": primary.service,
        "container_port": primary.container_port,
        "health_path": primary.health_path,
        "docs_path": primary.docs_path,
        "entries": [entry.model_dump(mode="json") for entry in entries],
        "compose_digest": definition.compose.digest,
        "host_ports": (),
    }
    if declared.resources:
        config_payload["resources"] = {
            role: limit.model_dump(mode="json")
            for role, limit in sorted(declared.resources.items())
        }
    if declared.default_resources is not None:
        config_payload["default_resources"] = declared.default_resources.model_dump(mode="json")
    if declared.env_binding_id is not None:
        config_payload["env_binding_id"] = declared.env_binding_id
    if declared.parameters:
        config_payload["parameter_keys"] = sorted(declared.parameters)
    if migration_config is not None:
        config_payload["migration"] = {
            "service": migration_config.service,
            "command": list(migration_config.command),
            "version_command": list(migration_config.version_command) if migration_config.version_command else None,
            "database_service": migration_config.database_service,
        }
    if declared.seed_command is not None:
        config_payload["seed_command"] = declared.seed_command.model_dump(mode="json")

    dataset_payload: dict[str, object] = {
        "profile": "candidate-preview-dataset-r2",
        "has_migrations": has_migrations,
        "has_seed_command": declared.seed_command is not None,
        "production_data": False,
    }
    if migration_config is not None:
        dataset_payload["migration_service"] = migration_config.service
        dataset_payload["database_service"] = migration_config.database_service
    if declared.seed_command is not None:
        dataset_payload["seed_command_id"] = declared.seed_command.id
        dataset_payload["seed_command_digest"] = canonical_digest(declared.seed_command.model_dump(mode="json"))

    return PreviewProfile(
        mode=declared.mode,
        entry_service=primary.service,
        container_port=primary.container_port,
        health_path=primary.health_path,
        docs_path=primary.docs_path,
        entries=entries,
        has_migrations=has_migrations,
        migration_config=migration_config,
        resources=dict(declared.resources),
        default_resources=declared.default_resources,
        env_binding_id=declared.env_binding_id,
        parameters=dict(declared.parameters),
        seed_command=declared.seed_command,
        test_config_ref=_ref("environment_config", "candidate-preview-config-r2", config_payload),
        dataset_ref=_ref("artifact", "candidate-preview-dataset-r2", dataset_payload),
    )


def resolve_preview_profile(connection, candidate) -> PreviewProfile:
    profile = describe_preview_profile(connection, candidate)
    if profile.mode == "none":
        raise TaskBoundaryError("preview_not_applicable")
    return profile
