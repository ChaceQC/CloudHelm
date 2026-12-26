"""Hub 和开发 Runner 按同一份构建、配置和预留资源计算发布前验证步骤。"""

import hashlib
from types import SimpleNamespace

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.releases.validation_recipe import build_runtime, parameter_contract_digest
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import (
    EnvironmentBinding,
    EnvironmentConfigRevision,
    EnvironmentState,
    ObservedService,
)
from packages.contracts.nodes.runner_checks import NodeRuntime


def validation_secret_digest(secret_ref: str) -> str:
    return "sha256:" + hashlib.sha256(secret_ref.encode("utf-8")).hexdigest()


def runtime_recipe(operation_id, build, configuration, resources):
    artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
    definition = build.record.fixed_inputs.definition
    runtime = build_runtime(definition, artifacts)
    normalized = bind_environment_config(runtime, configuration)
    binding = EnvironmentBinding(
        binding_id=operation_id,
        project_id=build.record.project_id,
        environment_id=operation_id,
        target_id=resources.identity.executor_instance_id,
        installation_id=operation_id,
        namespace="ch-" + operation_id,
    )
    secret_digests = {
        slot_name: validation_secret_digest(secret_ref)
        for slot_name, secret_ref in sorted(configuration.secret_refs.items())
    }
    config = EnvironmentConfigRevision(
        binding_id=operation_id,
        revision=1,
        configuration=configuration,
        secret_digests=secret_digests,
        parameter_contract_digest=parameter_contract_digest(runtime),
        resources=resources.hard_limits,
    )
    manifest = SimpleNamespace(
        project_id=build.record.project_id,
        release_id=runtime.release_id,
        node_runner_id=None,
        artifacts=artifacts,
        definition=definition,
        runtime=runtime,
    )
    plan = SimpleNamespace(
        binding=binding,
        normalized_spec=normalized,
        configuration=config,
        expected_state=EnvironmentState(environment_revision=0),
        platform=definition.platform,
        docker_identity_kind="oci_manifest",
        release_id=runtime.release_id,
    )
    plan.steps, plan.step_inputs = plan_steps(manifest, binding, config, normalized, plan.expected_state, plan)
    digest = delivery_digest({
        "operation_id": operation_id,
        "build_input_digest": build.record.build_input_digest,
        "configuration": delivery_digest(config),
        "steps": plan.step_inputs,
    })
    return SimpleNamespace(operation_id=operation_id, manifest=manifest, plan=plan, plan_digest=digest)


def _check_database_postchecks(plan, result: NodeRuntime) -> None:
    if "database_migrate" not in plan.step_inputs:
        if result.database_postchecks:
            raise TaskBoundaryError("release_validation_migration_unconfirmed")
        return
    if not result.database_postchecks:
        raise TaskBoundaryError("release_validation_migration_unconfirmed")
    expected_checks = plan.step_inputs["database_migrate"].get("expected_postchecks")
    if expected_checks and not set(expected_checks) <= set(result.database_postchecks):
        raise TaskBoundaryError("release_validation_migration_unconfirmed")


def _expected_service_state(plan, role: str, result: NodeRuntime) -> str:
    spec = plan.normalized_spec.services[role]
    is_init = any(
        rule.condition == "service_completed_successfully"
        for other in plan.normalized_spec.services.values()
        for dep, rule in (other.depends_on or {}).items()
        if dep == role
    )
    if is_init and spec.restart in {"no", "on-failure"}:
        observed = result.state.services.get(role)
        if observed is not None and observed.state == "completed":
            return "completed"
    return "running"


def verify_node_runtime(deployment, result: NodeRuntime) -> None:
    plan, artifacts = deployment.plan, deployment.manifest.artifacts
    if (
        result.step_input_digests != {step.step_id: step.input_digest for step in plan.steps}
        or result.archive_digests != {item.role: item.archive_digest for item in artifacts}
        or result.configuration_digest != delivery_digest(plan.configuration)
    ):
        raise TaskBoundaryError("release_validation_input_mismatch")
    health = plan.step_inputs["health_verify"]
    _check_database_postchecks(plan, result)
    config_id = plan.configuration.configuration.config_revision_id
    images = plan.step_inputs["service_update"]["expected_loaded_image_ids"]
    expected_db_revision = health.get("database_revision")
    if expected_db_revision is None and "database_migrate" in plan.step_inputs:
        expected_db_revision = result.state.database_revision
    expected = EnvironmentState(
        environment_revision=plan.expected_state.environment_revision + 1,
        release_id=plan.release_id,
        config_revision_id=config_id,
        database_revision=expected_db_revision,
        services={
            item.role: ObservedService(
                operation_id=deployment.operation_id,
                release_id=plan.release_id,
                config_revision_id=config_id,
                state=_expected_service_state(plan, item.role, result),
                docker_identity_kind=plan.docker_identity_kind,
                manifest_digest=item.manifest_digest,
                config_digest=item.config_digest,
                loaded_image_id=images[item.role],
            )
            for item in artifacts
        },
    )
    if result.state != expected:
        raise TaskBoundaryError("release_validation_service_unconfirmed")
    duration = result.health_finished_at - result.health_started_at
    if result.health_samples < 2 or duration.total_seconds() < health["window_seconds"]:
        raise TaskBoundaryError("release_validation_health_incomplete")
