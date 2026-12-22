"""从本次构建的无库服务归档启动隔离实例，持续核对镜像和 HTTP 检查。"""

from datetime import UTC, datetime
from time import monotonic, sleep

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.node_runtime import verify_node_runtime
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.build_records import build_artifact_record
from packages.contracts.p1.delivery_records import EnvironmentState, ObservedService
from packages.contracts.p1.runner_checks import NodeRuntime

from .artifact_environment_images import load
from .candidate_preview_docker import CandidatePreviewDocker
from .candidate_preview_journal import write


def run(deployment, group, store, budget, directory, progress):
    plan = deployment.plan
    artifacts = {item.role: item for item in deployment.manifest.artifacts}
    roles = deployment.manifest.definition.output_roles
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
    if any(image["actual_image_id"] != services[role].image.rsplit("@", 1)[1]
           for role, image in images.items()):
        raise TaskBoundaryError("release_validation_input_mismatch")
    operation = "release-validation-" + deployment.operation_id
    health = plan.step_inputs["health_verify"]
    runtime = CandidatePreviewDocker(operation, deployment.plan_digest, group, directory, artifacts,
        include_sample=False, migration_revision=None, services=services, output_roles=roles,
        probes=health["http_probes"] if len(roles) == 2 else ())
    write(directory / "execution.json", {"binding_digest": deployment.plan_digest, "attempted_roles": [], "stop_facts": {}})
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
        observed = {role: ObservedService(operation_id=deployment.operation_id, release_id=plan.release_id,
            config_revision_id=config, state="running", docker_identity_kind=image["docker_identity_kind"],
            manifest_digest=image["manifest_digest"], config_digest=image["config_digest"],
            loaded_image_id=ready["containers"][role]["image_id"]) for role, image in images.items()}
        result = NodeRuntime(step_input_digests={step.step_id: step.input_digest for step in plan.steps},
            archive_digests={role: image["archive_digest"] for role, image in images.items()},
            configuration_digest=delivery_digest(plan.configuration),
            database_postchecks=(), state=EnvironmentState(environment_revision=1, release_id=plan.release_id,
                config_revision_id=config, services=observed), health_started_at=start,
            health_finished_at=datetime.now(UTC), health_samples=samples)
        verify_node_runtime(deployment, result)
        return dict(result)
    finally:
        runtime.stop()
        progress("cleanup")
