"""把构建定义里的源 Compose 和实测镜像归档编译成发布规格。"""

import hashlib

import rfc8785

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose_compiler import compile_source_compose_to_release
from packages.contracts.p1.build_records import build_digest
from packages.contracts.p1.delivery_records import COMPOSE_ARCHIVE_VARIANTS
from packages.contracts.p1.project_descriptor import ProjectDescriptor
from packages.contracts.p1.workspace_git import content_digest

PARAMETER_CONTRACT_RECIPE = "compose-archive-r1"


def build_variant(definition):
    return COMPOSE_ARCHIVE_VARIANTS[definition.platform]


def build_runtime(definition, artifacts):
    """按构建时锁定的源文件和实测镜像编译，供验收、试跑与发布共用。"""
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
    return compile_release_runtime(definition.compose_source, artifacts, descriptor=descriptor)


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
        compose_source_text, built_images, default_network=default_network, descriptor=descriptor,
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


def delivery_digest(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return "sha256:" + hashlib.sha256(rfc8785.dumps(value)).hexdigest()


def variant_digest(record):
    definition = record.fixed_inputs.definition
    return content_digest((build_variant(definition) + ":" + build_digest(definition)).encode("utf-8"))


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
