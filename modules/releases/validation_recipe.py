"""将构建锁定的源 Compose 和实测镜像归档编译为发布规格与配置清单。"""

from __future__ import annotations

import hashlib

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose_compiler import compile_source_compose_to_release
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import COMPOSE_ARCHIVE_VARIANTS
from packages.contracts.projects.descriptor import ProjectDescriptor
from packages.contracts.releases.build_records import compute_variant_digest

PARAMETER_CONTRACT_RECIPE = "compose-archive-r1"


def build_variant(definition):
    return COMPOSE_ARCHIVE_VARIANTS[definition.platform]


def validation_secret_digest(secret_ref: str) -> str:
    return "sha256:" + hashlib.sha256(secret_ref.encode("utf-8")).hexdigest()


def artifacts_digest(artifacts) -> str:
    return delivery_digest([
        item.model_dump(mode="json")
        for item in sorted(artifacts, key=lambda item: item.role)
    ])


def config_manifest_digest(config_manifest) -> str:
    return delivery_digest([item.model_dump(mode="json") for item in config_manifest])


def compile_release_bundle(
    definition,
    artifacts,
    *,
    default_network: str = "application",
):
    """按构建锁定的源 Compose 和镜像归档编译发布规格与逐服务配置清单。"""
    if not definition.matches_services(artifacts):
        raise TaskBoundaryError("release_artifact_roles_incomplete")
    descriptor = ProjectDescriptor(
        compose_path=definition.compose.path,
        entry_service=definition.entry_service,
        services=definition.services,
        preview=definition.preview,
        acceptance=definition.acceptance,
        migrations=definition.migration_config,
    )
    built_images = {item.role: f"cloudhelm-{item.role}@{item.manifest_digest}" for item in artifacts}
    result = compile_source_compose_to_release(
        definition.compose_source,
        built_images,
        default_network=default_network,
        descriptor=descriptor,
    )
    if result.release.services.keys() != built_images.keys() or any(
        result.release.services[role].image != image for role, image in built_images.items()
    ):
        raise TaskBoundaryError("release_runtime_image_mismatch")
    return result


def build_runtime(definition, artifacts):
    """按构建时锁定的源文件和实测镜像编译，供验收、试跑与发布共用。"""
    return compile_release_bundle(definition, artifacts).release


def compile_release_runtime(
    compose_source_text: str,
    artifacts,
    *,
    default_network: str = "application",
    descriptor: ProjectDescriptor | None = None,
):
    """把源 Compose 编译成固定镜像摘要的发布规格。"""
    built_images = {item.role: f"cloudhelm-{item.role}@{item.manifest_digest}" for item in artifacts}
    result = compile_source_compose_to_release(
        compose_source_text,
        built_images,
        default_network=default_network,
        descriptor=descriptor,
    )
    if result.release.services.keys() != built_images.keys() or any(
        result.release.services[role].image != image for role, image in built_images.items()
    ):
        raise TaskBoundaryError("release_runtime_image_mismatch")
    return result.release


def parameter_contract_digest(runtime, *, variant: str | None = None):
    return delivery_digest({
        "recipe": variant or PARAMETER_CONTRACT_RECIPE,
        "parameters": {key: slot.model_dump(mode="json") for key, slot in runtime.parameter_contract.items()},
        "secrets": {key: slot.model_dump(mode="json") for key, slot in runtime.secret_reference_contract.items()},
        "config_files": {key: slot.model_dump(mode="json") for key, slot in runtime.config_file_contract.items()},
    })


def variant_digest(record):
    if getattr(record, "variant_digest", None) is not None:
        return record.variant_digest
    fixed = record.fixed_inputs
    return compute_variant_digest(fixed.definition, getattr(fixed, "build_args", None))


def runtime_verification_digest(record, artifacts, configuration, *, runtime=None):
    definition = record.fixed_inputs.definition
    runtime = runtime or build_runtime(definition, artifacts)
    return delivery_digest({
        "recipe": build_variant(definition),
        "build_operation_id": record.operation_id,
        "build_input_digest": record.build_input_digest,
        "artifacts": [item.model_dump(mode="json") for item in sorted(artifacts, key=lambda item: item.role)],
        "runtime_digest": runtime.release_digest,
        "test_configuration": configuration.model_dump(mode="json"),
    })
