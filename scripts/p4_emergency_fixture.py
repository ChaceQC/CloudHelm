"""仅供隔离演练，用同版模型构造原部署及其运行状态。"""

from datetime import UTC, datetime, timedelta
from importlib import import_module

from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import SUPPORTED_STEPS, plan_steps
from modules.delivery.release_recipe import compile_release_runtime, delivery_digest, parameter_contract_digest
from modules.delivery.release_validation import VALIDATION_DATABASE_REFS
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.build_records import BuildArtifactRecord
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import (
    DeploymentApproval, DeploymentPlan, EnvironmentBinding, EnvironmentConfigRevision, EnvironmentState,
    ObservedService, ReleaseManifest, TargetRegistration,
)
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN, REFERENCE_MIGRATION_FILES
from packages.contracts.p1.project_descriptor import REFERENCE_NOTES_DESCRIPTOR
from packages.contracts.p1.remote_delivery import RemotePlan
from packages.contracts.p1.workspace_git import content_digest

_BUILTIN_NOTES_COMPOSE = import_module("services.dev-runner.engineering_definition")._BUILTIN_NOTES_COMPOSE


def target():
    return TargetRegistration(target_id="drill-target", installation_id="p4-drill-installation",
        physical_host_id="p4-drill-host",
        executor_instance="drill-executor", generation=1, docker_identity_kind="oci_config",
        supported_steps=SUPPORTED_STEPS,
        capacity=ResourceVector(memory_mib=2048, cpu_millicores=2000, disk_bytes=2**32, pids=1024))


def _ref(kind):
    return EngineeringRef(kind=kind, object_id="drill-" + kind, revision="1",
        digest=delivery_digest(kind), digest_algorithm="sha256")


def _release(version, config):
    file = BuildFileInput(path="application", digest=delivery_digest("application"))
    file2 = BuildFileInput(path="application-frontend", digest=delivery_digest("application-frontend"))
    compose_digest = content_digest(_BUILTIN_NOTES_COMPOSE.encode("utf-8"))
    compose_input = BuildFileInput(origin="controlled_recipe", path="compose.yaml", digest=compose_digest)
    runtime_ref = EngineeringRef(
        kind="runtime", object_id="drill-runtime", revision="1", digest=compose_digest, digest_algorithm="sha256",
    )
    migrations = tuple(BuildFileInput(path=path, digest=digest) for path, digest in REFERENCE_MIGRATION_FILES.items())
    definition = BuildDefinition(
        recipes=(file, file2), locks=(file, file2), descriptor=file, compose=compose_input, compose_source=_BUILTIN_NOTES_COMPOSE,
        delivery=REFERENCE_NOTES_DESCRIPTOR.delivery, preview=REFERENCE_NOTES_DESCRIPTOR.preview,
        output_roles=("frontend", "backend", "postgres"), database_mode="postgres_alembic",
        config_schema=file, toolchain_refs=(_ref("artifact"),), base_image_refs=(_ref("artifact"),),
        runtime_contract_ref=runtime_ref, migrations=migrations, migration_chain=REFERENCE_CHAIN,
        acceptance_assets_ref=_ref("acceptance_assets"),
    )
    refs = (_ref("candidate"),)
    artifacts = []
    for role in definition.output_roles:
        digest = delivery_digest([role, version if role != "postgres" else 0])
        storage = "oci-" + digest[7:]
        content = EngineeringRef(kind="artifact", authority="artifacts", object_id=storage, revision="1",
            digest=digest, digest_algorithm="sha256")
        artifacts.append(BuildArtifactRecord(role=role, storage_id=storage, content_ref=content, archive_digest=digest,
            archive_bytes=1024, manifest_digest=delivery_digest(digest), config_digest=digest, image_id=digest))
    return ReleaseManifest(release_id=f"drill-release-{version}", project_id="drill-project", task_id="drill-task",
        build_run_id="drill-build", build_operation_id="drill-build-op", build_input_digest=delivery_digest(definition),
        source_commit="a" * 40, input_set=InputSet(input_set_id="drill-input", references=refs,
            set_digest=input_set_digest(refs)), definition=definition, variant_digest=delivery_digest(version),
        artifacts=tuple(artifacts),
        runtime=compile_release_runtime(_BUILTIN_NOTES_COMPOSE, artifacts, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery),
        build_observation_id="drill-observation",
        build_method_ref=_ref("method"), verification_refs=(_ref("evidence"),), verification_configuration=config)


def deployment(version=1, baseline=None):
    registration = target()
    configuration = ComposeEnvironmentConfig(config_revision_id="drill-config",
        parameters={"NGINX_WORKER_PROCESSES": "1"}, secret_refs=VALIDATION_DATABASE_REFS)
    manifest = _release(version, configuration)
    binding = EnvironmentBinding(binding_id="drill-binding", project_id=manifest.project_id,
        environment_id="drill-environment", target_id=registration.target_id, installation_id=registration.installation_id,
        namespace="ch-" + "a" * 32)
    config = EnvironmentConfigRevision(binding_id=binding.binding_id, revision=1, configuration=configuration,
        parameter_contract_digest=parameter_contract_digest(manifest.runtime), resources=registration.capacity)
    normalized = bind_environment_config(manifest.runtime, configuration)
    baseline = baseline or EnvironmentState(environment_revision=0)
    steps, inputs = plan_steps(manifest, binding, config, normalized, baseline, registration,
        applied_migrations=manifest.definition.deployment_migrations() if baseline.environment_revision else ())
    now = datetime.now(UTC)
    plan = DeploymentPlan(plan_id=f"drill-plan-{version}", project_id=manifest.project_id, release_id=manifest.release_id,
        manifest_digest=delivery_digest(manifest), variant_digest=manifest.variant_digest, binding=binding,
        executor_instance=registration.executor_instance, generation=registration.generation,
        docker_identity_kind=registration.docker_identity_kind, expected_state=baseline,
        expected_state_digest=delivery_digest(baseline), configuration=config, normalized_spec=normalized, steps=steps,
        step_inputs=inputs, start_before=now + timedelta(hours=1), max_runtime_seconds=sum(s.max_runtime_seconds for s in steps),
        policy_revision=1, authorization_revision=1)
    digest = delivery_digest(plan)
    approval = DeploymentApproval(approval_id="approval-" + digest[7:], plan_id=plan.plan_id, plan_digest=digest,
        binding_id=binding.binding_id, config_revision_id=configuration.config_revision_id, approver_user_id="drill-owner",
        authorization_revision=1, policy_revision=1, approved_at=now, expires_at=plan.start_before,
        operation_id="deployment-" + digest[7:])
    return RemotePlan(operation_id=approval.operation_id, plan_digest=digest, plan=plan, manifest=manifest, approval=approval)


def state_of(remote_plan):
    plan = remote_plan.plan
    services = {item.role: ObservedService(manifest_digest=item.manifest_digest, config_digest=item.config_digest,
        loaded_image_id=item.manifest_digest if plan.docker_identity_kind == "oci_manifest" else item.image_id,
        docker_identity_kind=plan.docker_identity_kind, state="running",
        release_id=plan.release_id, config_revision_id=remote_plan.approval.config_revision_id,
        operation_id=remote_plan.operation_id) for item in remote_plan.manifest.artifacts}
    for role, previous in plan.expected_state.services.items():
        if role not in plan.step_inputs["service_update"]["downtime_services"]:
            services[role] = previous
    return EnvironmentState(environment_revision=plan.expected_state.environment_revision + 1, release_id=plan.release_id,
        config_revision_id=remote_plan.approval.config_revision_id, services=services,
        database_revision=plan.step_inputs["health_verify"]["database_revision"])
