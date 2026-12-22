"""Hub 和开发 Runner 按同一份构建、配置和预留资源计算发布前验证步骤。"""

from types import SimpleNamespace

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import make_steps, plan_steps
from modules.delivery.release_recipe import build_runtime, delivery_digest, parameter_contract_digest
from packages.contracts.p1.delivery_records import (
    EnvironmentBinding, EnvironmentConfigRevision, EnvironmentState, ObservedService,
)
from packages.contracts.p1.runner_checks import NodeRuntime


def runtime_recipe(operation_id, build, configuration, resources):
    artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
    definition = build.record.fixed_inputs.definition
    runtime = build_runtime(definition, artifacts)
    normalized = bind_environment_config(runtime, configuration)
    binding = EnvironmentBinding(binding_id=operation_id, project_id=build.record.project_id,
        environment_id=operation_id, target_id=resources.identity.executor_instance_id,
        installation_id=operation_id, namespace="ch-" + operation_id)
    config = EnvironmentConfigRevision(binding_id=operation_id, revision=1, configuration=configuration,
        parameter_contract_digest=parameter_contract_digest(runtime), resources=resources.hard_limits)
    manifest = SimpleNamespace(artifacts=artifacts, definition=definition, runtime=runtime)
    plan = SimpleNamespace(binding=binding, normalized_spec=normalized, configuration=config,
        expected_state=EnvironmentState(environment_revision=0), docker_identity_kind="oci_manifest",
        release_id=runtime.release_id)
    if definition.database_mode == "none":
        artifact, = artifacts
        plan.steps, plan.step_inputs = make_steps({
            "artifact_prepare": {"artifacts": [artifact.model_dump(mode="json")]},
            "runtime_input_check": {"spec_digest": normalized.plan_digest, "configuration": delivery_digest(config)},
            "service_update": {"expected_loaded_image_ids": {artifact.role: artifact.manifest_digest}},
            "health_verify": {"window_seconds": 30, "required_services": [artifact.role], "path": "/"},
        }, plan.expected_state)
    else:
        plan.steps, plan.step_inputs = plan_steps(manifest, binding, config, normalized, plan.expected_state, plan)
    digest = delivery_digest({"operation_id": operation_id, "build_input_digest": build.record.build_input_digest,
        "configuration": delivery_digest(config), "steps": plan.step_inputs})
    return SimpleNamespace(operation_id=operation_id, manifest=manifest, plan=plan, plan_digest=digest)


def verify_node_runtime(deployment, result: NodeRuntime) -> None:
    plan, artifacts = deployment.plan, deployment.manifest.artifacts
    if (result.step_input_digests != {step.step_id: step.input_digest for step in plan.steps}
            or result.archive_digests != {item.role: item.archive_digest for item in artifacts}
            or result.configuration_digest != delivery_digest(plan.configuration)):
        raise TaskBoundaryError("release_validation_input_mismatch")
    health = plan.step_inputs["health_verify"]
    checks = ("schema_integrity", "data_integrity", "application_probe") if "database_migrate" in plan.step_inputs else ()
    if result.database_postchecks != checks:
        raise TaskBoundaryError("release_validation_migration_unconfirmed")
    config_id = plan.configuration.configuration.config_revision_id
    images = plan.step_inputs["service_update"]["expected_loaded_image_ids"]
    expected = EnvironmentState(environment_revision=plan.expected_state.environment_revision + 1, release_id=plan.release_id,
        config_revision_id=config_id, database_revision=health.get("database_revision"),
        services={item.role: ObservedService(operation_id=deployment.operation_id, release_id=plan.release_id,
            config_revision_id=config_id, state="running", docker_identity_kind=plan.docker_identity_kind,
            manifest_digest=item.manifest_digest, config_digest=item.config_digest,
            loaded_image_id=images[item.role]) for item in artifacts})
    if result.state != expected:
        raise TaskBoundaryError("release_validation_service_unconfirmed")
    duration = result.health_finished_at - result.health_started_at
    if result.health_samples < 2 or duration.total_seconds() < health["window_seconds"]:
        raise TaskBoundaryError("release_validation_health_incomplete")
