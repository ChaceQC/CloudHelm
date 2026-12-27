"""Check the original build journal and verified OCI output without executing work."""

from __future__ import annotations

import json
import os

from modules.common.safe_paths import PrivateRoot, exists_at, read_regular
from packages.contracts.common.references import EngineeringRef
from packages.contracts.releases.build_records import BuildExecutionArtifact, BuildExecutionObservation
from packages.contracts.releases.build_requests import BuildDefinition
from packages.contracts.workspaces.git import content_digest

from .artifact_environment_docker import engine
from modules.builds.toolchain import ProbeFailure
from .engineering_build_attempt import MAX_JOURNAL_BYTES, read_attempt_intent, try_lock_intent
from .oci_image_io import platform_arch

UNKNOWN_OBSERVATION = "observation-unknown.json"
FINAL_OBSERVATION = "observation.json"
UNIVERSAL_BUILD_METHOD = EngineeringRef(
    kind="method",
    object_id="universal-container-build",
    revision="universal-container-build-r1",
    authority="runner",
    digest_algorithm="sha256",
    digest=content_digest(
        b"universal-container-build-r1: universal compose container build, "
        b"rootless buildkit and image oci export, multi-arch archive verification, "
        b"exporter/load identities and builder stop reconciliation"
    ),
)


def build_method(definition: BuildDefinition) -> EngineeringRef:
    del definition
    return UNIVERSAL_BUILD_METHOD


def build_steps(definition: BuildDefinition) -> tuple[tuple[str, str], ...]:
    """直接按 Compose 中声明的真实服务名关联构建日志与制品。"""
    return tuple((role, role) for role in definition.output_roles)


def read_result(root_fd):
    if not exists_at(root_fd, "result.json"):
        return None
    result = json.loads(read_regular(root_fd, "result.json", MAX_JOURNAL_BYTES))
    closure = result["closure"]
    if (
        closure not in {"closed_unstarted", "ended_reconciled", "safely_stopped", "unknown"}
        or (closure == "ended_reconciled") != (result["exit_code"] is not None)
    ):
        raise ProbeFailure("engineering_build_closed_observation_mismatch")
    return result


def read_observations(root_fd, intent):
    record, identity = intent.record, intent.resource.identity
    values = []
    for name in (UNKNOWN_OBSERVATION, FINAL_OBSERVATION):
        if not exists_at(root_fd, name):
            values.append(None)
            continue
        value = BuildExecutionObservation.model_validate_json(read_regular(root_fd, name, MAX_JOURNAL_BYTES))
        if (
            value.operation_id != record.operation_id
            or value.request_digest != record.request_digest
            or value.build_input_digest != record.build_input_digest
            or value.executor_instance_id != identity.executor_instance_id
            or value.executor_generation != identity.resource_generation
        ):
            raise ProbeFailure("engineering_build_closed_observation_mismatch")
        values.append(value)
    unknown, final = values
    if unknown is not None and (
        unknown.closure != "unknown"
        or unknown.artifacts
        or unknown.previous_observation_id is not None
    ):
        raise ProbeFailure("engineering_build_closed_observation_mismatch")
    if final is not None and (
        final.closure in {"unknown", "running"}
        or (final.exit_code == 0 and not record.fixed_inputs.definition.matches_services(final.artifacts))
        or final.previous_observation_id != (unknown.observation_id if unknown is not None else None)
        or (unknown is not None and final.observed_at < unknown.observed_at)
    ):
        raise ProbeFailure("engineering_build_closed_observation_mismatch")
    return unknown, final


def check_previous_builds(storage, record, registered):
    """允许并发构建同时运行，仅在发现已失联残留的未结案记录时要求核对。"""
    parent = storage.archive_root / "build-operations"
    if not parent.exists():
        return
    for directory in parent.iterdir():
        if directory.name == record.command_id or not directory.is_dir():
            continue
        root = PrivateRoot(directory)
        try:
            with root.exclusive():
                intent = read_attempt_intent(root.fd)
                if intent is None:
                    continue
                lease = try_lock_intent(root.fd)
                if lease is None:
                    continue
                os.close(lease)
                _, final = read_observations(root.fd, intent)
                if intent.record.command_id != directory.name or final is None:
                    raise ProbeFailure("engineering_previous_build_requires_reconciliation")
                if final.method_ref == build_method(intent.record.fixed_inputs.definition):
                    result = read_result(root.fd)
                    if result is not None and (result["closure"], result["exit_code"]) == (final.closure, final.exit_code):
                        continue
            if not registered(intent.record, final):
                raise ProbeFailure("engineering_previous_build_requires_reconciliation")
        finally:
            root.close()


def _verify_service_artifact(
    root_fd,
    role: str,
    loaded: object,
    store,
    definition: BuildDefinition,
    expected_arch: str,
) -> tuple[str, str, BuildExecutionArtifact]:
    report = json.loads(read_regular(root_fd, f"{role}.json", MAX_JOURNAL_BYTES))
    kind = report.get("kind")
    if kind not in {"build", "image"}:
        raise ProbeFailure("engineering_build_export_or_stop_unverified")
    if "role" in report and report["role"] != role:
        raise ProbeFailure("engineering_build_artifact_roles_mismatch")
    artifact_payload = report.get("artifact")
    if not isinstance(artifact_payload, dict) or not isinstance(artifact_payload.get("storage_id"), str):
        raise ProbeFailure("engineering_build_retained_artifact_mismatch")
    receipt = store.query(artifact_payload["storage_id"])
    if receipt.model_dump(mode="json") != artifact_payload:
        raise ProbeFailure("engineering_build_retained_artifact_mismatch")
    if receipt.platform != definition.platform:
        raise ProbeFailure("engineering_build_loaded_image_mismatch")
    if kind == "build":
        output = report.get("output") or {}
        if (
            not report.get("all_required_verified")
            or report.get("stop", {}).get("confirmation", {}).get("status") != "verified"
            or output.get("exporter_manifest_digest") != receipt.manifest.digest
            or output.get("exporter_config_digest") != receipt.config.digest
        ):
            raise ProbeFailure("engineering_build_export_or_stop_unverified")
    elif not isinstance(report.get("image_ref"), str) or not report["image_ref"].strip():
        raise ProbeFailure("engineering_build_export_or_stop_unverified")

    if not isinstance(loaded, dict) or loaded.get("docker_identity_kind") != "oci_manifest":
        raise ProbeFailure("engineering_build_loader_identity_unsupported")
    actual = engine("GET", "/images/" + receipt.manifest.digest + "/json")
    if (
        actual.get("Id") != receipt.manifest.digest
        or actual.get("Os") != "linux"
        or actual.get("Architecture") != expected_arch
        or actual.get("Descriptor", {}).get("digest") != receipt.manifest.digest
        or loaded.get("actual_image_id") != receipt.manifest.digest
        or loaded.get("platform") != receipt.platform
        or loaded.get("archive_digest") != receipt.archive_digest
        or loaded.get("manifest_digest") != receipt.manifest.digest
        or loaded.get("config_digest") != receipt.config.digest
    ):
        raise ProbeFailure("engineering_build_loaded_image_mismatch")
    artifact = BuildExecutionArtifact(
        role=role,
        storage_id=receipt.storage_id,
        manifest_digest=receipt.manifest.digest,
        config_digest=receipt.config.digest,
        loaded_image_id=actual["Id"],
        docker_identity_kind="oci_manifest",
        platform=receipt.platform,
    )
    return kind, receipt.storage_id, artifact


def verify_build_artifacts(root_fd, result, store, definition: BuildDefinition):
    output_roles = definition.output_roles
    role_set = set(output_roles)
    loaded_map = result.get("loaded")
    invoked = result.get("invoked")
    if (
        not isinstance(loaded_map, dict)
        or set(loaded_map) != role_set
        or not isinstance(invoked, list)
        or len(set(invoked)) != len(invoked)
        or not set(invoked).issubset(role_set)
    ):
        raise ProbeFailure("engineering_build_artifact_roles_mismatch")

    expected_arch = platform_arch(definition.platform)
    invoked_set = set(invoked)
    build_roles: set[str] = set()
    invoked_storage_ids: set[str] = set()
    build_storage_ids: dict[str, str] = {}
    artifacts = []

    for role in output_roles:
        kind, storage_id, artifact = _verify_service_artifact(
            root_fd,
            role,
            loaded_map[role],
            store,
            definition,
            expected_arch,
        )
        if kind == "build":
            build_roles.add(role)
            build_storage_ids[role] = storage_id
            if role in invoked_set:
                invoked_storage_ids.add(storage_id)
        artifacts.append(artifact)

    if not invoked_set.issubset(build_roles):
        raise ProbeFailure("engineering_build_artifact_roles_mismatch")
    if any(storage_id not in invoked_storage_ids for storage_id in build_storage_ids.values()):
        raise ProbeFailure("engineering_build_artifact_roles_mismatch")
    return tuple(artifacts)
