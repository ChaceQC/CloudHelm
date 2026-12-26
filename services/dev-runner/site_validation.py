"""从本次构建的无库服务归档启动隔离实例，持续核对镜像、配置挂载与 HTTP 检查。"""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
from pathlib import Path
import secrets
import shutil
from time import monotonic, sleep

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.node_runtime import verify_node_runtime
from modules.delivery.release_recipe import delivery_digest
from modules.delivery.release_validation import validation_config_file_content
from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.nodes.runner_checks import NodeRuntime
from packages.contracts.releases.build_records import build_artifact_record

from .artifact_environment_docker import engine
from .candidate_preview_docker import CandidatePreviewDocker
from .candidate_preview_journal import write
from .oci_image_io import load_oci_archive as load
from .toolchain import ProbeFailure

_URL_SECRET_SUFFIXES = ("_URL", "_URI", "_DSN")


def _synthesize_env_secret(key: str, services: dict) -> str:
    upper = key.upper()
    if upper.endswith(_URL_SECRET_SUFFIXES):
        for role, spec in services.items():
            image_lower = spec.image.lower()
            if ("REDIS" in upper or "VALKEY" in upper or "CACHE" in upper) and (
                "redis" in image_lower or "valkey" in image_lower
            ):
                return f"redis://{role}:6379/0"
        return f"https://validation.internal/{secrets.token_hex(12)}"
    return secrets.token_urlsafe(24)


def _validation_runtime_env(plan) -> dict[str, dict[str, str]]:
    """把部署计划中所有 secret:// 环境变量引用替换为一次性内存占位明文。"""
    services = plan.normalized_spec.services
    secret_cache: dict[str, str] = {}
    runtime_env: dict[str, dict[str, str]] = {}
    for role, spec in services.items():
        overrides: dict[str, str] = {}
        for key, value in spec.environment.items():
            if isinstance(value, str) and value.startswith("secret://"):
                plaintext = secret_cache.get(value)
                if plaintext is None:
                    plaintext = _synthesize_env_secret(key, services)
                    secret_cache[value] = plaintext
                overrides[key] = plaintext
        if overrides:
            runtime_env[role] = overrides
    return runtime_env


def _validation_secret_files(plan) -> dict[str, list[dict]]:
    """把计划中的 secret_file_mounts 转换为内存一次性占位文件挂载列表。"""
    secret_cache: dict[str, bytes] = {}
    grouped: dict[str, list[dict]] = {}
    for role, mounts in plan.normalized_spec.secret_file_mounts.items():
        items: list[dict] = []
        for mount in mounts:
            content = secret_cache.get(mount.secret_ref)
            if content is None:
                content = (secrets.token_hex(24) + "\n").encode("utf-8")
                secret_cache[mount.secret_ref] = content
            items.append({
                "target": mount.target,
                "content": content,
                "mode": mount.mode,
            })
        if items:
            grouped[role] = items
    return grouped


def _validation_config_files(plan) -> dict[str, list[dict]]:
    """合并 Compose 内联 configs 与环境 config_file_mounts 挂载列表。"""
    inline = plan.normalized_spec.configs or {}
    grouped: dict[str, list[dict]] = {}
    for role, spec in plan.normalized_spec.services.items():
        items: list[dict] = []
        for mount in (spec.configs or ()):
            obj = inline.get(mount.source)
            if obj is not None:
                items.append({
                    "target": mount.target,
                    "content": obj.content_utf8.encode("utf-8"),
                    "mode": mount.mode,
                })
        if items:
            grouped[role] = items
    for role, mounts in plan.normalized_spec.config_file_mounts.items():
        items = grouped.setdefault(role, [])
        for mount in mounts:
            raw = validation_config_file_content(mount.slot, mount.target).encode("utf-8")
            actual_sha = "sha256:" + hashlib.sha256(raw).hexdigest()
            if mount.file_version_id.startswith("validation-") and actual_sha != mount.content_sha256:
                raise TaskBoundaryError("release_validation_input_mismatch")
            items.append({
                "target": mount.target,
                "content": raw,
                "mode": mount.mode,
            })
    return grouped


def _cleanup_declared_resources(plan, operation_id: str, runtime_operation: str, directory: Path) -> None:
    """清理挂载目录以及与本次校验匹配的声明卷和网络。"""
    for sub in ("mounted", "volumes"):
        path = directory / sub
        if path.exists() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
    namespace = plan.binding.namespace
    expected_ops = {operation_id, runtime_operation}
    declared_networks = {f"{namespace}-{name}" for name in plan.normalized_spec.networks}
    declared_volumes = {f"{namespace}-{name}" for name in plan.normalized_spec.volumes}
    if declared_networks:
        try:
            networks = engine("GET", "/networks") or []
        except ProbeFailure:
            networks = []
        for item in networks:
            if item.get("Name") not in declared_networks:
                continue
            labels = item.get("Labels") or {}
            if labels.get("cloudhelm.operation") in expected_ops or labels.get("cloudhelm.operation_id") in expected_ops:
                target_id = item.get("Id") or item["Name"]
                engine("DELETE", "/networks/" + target_id, expected=(204, 404))
    if declared_volumes:
        try:
            payload = engine("GET", "/volumes") or {}
            volumes = payload.get("Volumes") or []
        except ProbeFailure:
            volumes = []
        for item in volumes:
            if item.get("Name") not in declared_volumes:
                continue
            labels = item.get("Labels") or {}
            if labels.get("cloudhelm.operation") in expected_ops or labels.get("cloudhelm.operation_id") in expected_ops:
                engine("DELETE", "/volumes/" + item["Name"], expected=(204, 404))


def run(deployment, group, store, budget, directory, progress):
    plan = deployment.plan
    definition = deployment.manifest.definition
    artifacts = {item.role: item for item in deployment.manifest.artifacts}
    roles = definition.output_roles
    services = plan.normalized_spec.services

    def gate():
        budget.verify(plan.configuration.resources)

    progress("artifact_prepare")
    receipts, loaded = {}, {}
    for role, artifact in artifacts.items():
        if artifact.storage_id not in receipts:
            gate()
            receipts[artifact.storage_id] = store.query(artifact.storage_id)
        if build_artifact_record(role, receipts[artifact.storage_id]) != artifact:
            raise TaskBoundaryError("release_validation_input_mismatch")
    for key, receipt in receipts.items():
        gate()
        loaded[key] = load(store, receipt)
    images = {role: loaded[artifact.storage_id] for role, artifact in artifacts.items()}
    progress("runtime_input_check")
    if any(
        image["actual_image_id"] != services[role].image.rsplit("@", 1)[1]
        for role, image in images.items()
    ):
        raise TaskBoundaryError("release_validation_input_mismatch")
    operation = "release-validation-" + deployment.operation_id
    health = plan.step_inputs["health_verify"]
    probes = tuple(health.get("http_probes") or ())
    preview_entries = definition.preview.all_entries() if definition.preview.mode != "none" else ()
    runtime_env = _validation_runtime_env(plan)
    secret_files = _validation_secret_files(plan)
    config_files = _validation_config_files(plan)
    runtime = CandidatePreviewDocker(
        operation,
        deployment.plan_digest,
        group,
        directory,
        artifacts,
        services=services,
        output_roles=roles,
        preview_entries=preview_entries,
        runtime_env=runtime_env or None,
        secret_files=secret_files or None,
        config_files=config_files or None,
        network_mode="validation",
        http_probes=probes,
    )
    write(
        directory / "execution.json",
        {"binding_digest": deployment.plan_digest, "attempted_roles": [], "stop_facts": {}},
    )
    try:
        progress("service_update")
        runtime.prepare(gate)
        ready = runtime.wait_ready(gate)
        progress("health_verify")
        start, clock, samples = datetime.now(UTC), monotonic(), 1
        while monotonic() - clock < health["window_seconds"]:
            sleep(2)
            gate()
            if runtime.observe() != ready:
                raise TaskBoundaryError("release_validation_service_unconfirmed")
            samples += 1
        config = plan.configuration.configuration.config_revision_id
        observed = {
            role: ObservedService(
                operation_id=deployment.operation_id,
                release_id=plan.release_id,
                config_revision_id=config,
                state="running",
                docker_identity_kind=image["docker_identity_kind"],
                manifest_digest=image["manifest_digest"],
                config_digest=image["config_digest"],
                loaded_image_id=ready["containers"][role]["image_id"],
            )
            for role, image in images.items()
        }
        result = NodeRuntime(
            step_input_digests={step.step_id: step.input_digest for step in plan.steps},
            archive_digests={role: image["archive_digest"] for role, image in images.items()},
            configuration_digest=delivery_digest(plan.configuration),
            database_postchecks=(),
            state=EnvironmentState(
                environment_revision=1,
                release_id=plan.release_id,
                config_revision_id=config,
                services=observed,
            ),
            health_started_at=start,
            health_finished_at=datetime.now(UTC),
            health_samples=samples,
        )
        verify_node_runtime(deployment, result)
        return dict(result)
    finally:
        try:
            runtime.stop()
        finally:
            _cleanup_declared_resources(plan, deployment.operation_id, operation, directory)
            progress("cleanup")
