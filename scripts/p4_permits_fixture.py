"""仅供 P4 许可演练使用的发布资料、审批会话和容器响应。"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import SecretStr

from database.uow import UnitOfWork
from modules.delivery import deployment_application, deployment_control, remote_permits
from modules.delivery.deployment_planning import SUPPORTED_STEPS
from modules.delivery.deployment_store import write_object
from modules.delivery.release_recipe import compile_release_runtime, delivery_digest
from modules.delivery.release_validation import VALIDATION_DATABASE_REFS
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.target_facts import collect_target_registration, register_target
from modules.identity.actors import _authenticated_actor
from packages.contracts.p0.engineering_contracts import EngineeringRef, InputSet, input_set_digest
from packages.contracts.p0.resource_contracts import ResourceVector
from packages.contracts.p1.build_records import BuildArtifactRecord
from packages.contracts.p1.build_requests import BuildDefinition, BuildFileInput
from packages.contracts.p1.compose_contracts import ComposeEnvironmentConfig
from packages.contracts.p1.delivery_records import EnvironmentState, ObservedService, ReleaseManifest, TargetRegistration
from packages.contracts.p1.delivery_requests import CreateReleaseRequest
from packages.contracts.p1.deployment_readiness import DeploymentCheck
from packages.contracts.p1.identity_requests import CreateProjectRequest, CreateUserRequest, IssueSessionRequest
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN, REFERENCE_HEAD, REFERENCE_MIGRATION_FILES
from packages.contracts.p1.project_descriptor import REFERENCE_NOTES_DESCRIPTOR
from packages.contracts.p1.workspace_git import content_digest
from scripts.p1.target_fixture import register_target_pool

_BUILTIN_NOTES_COMPOSE = import_module("services.dev-runner.engineering_definition")._BUILTIN_NOTES_COMPOSE

PROJECT = "p4-permits"
TARGET = TargetRegistration(target_id="p4-target", installation_id="p4-installation", executor_instance="p4-executor",
    physical_host_id="p4-permits-host", generation=1, docker_identity_kind="oci_manifest", supported_steps=SUPPORTED_STEPS,
    capacity=ResourceVector(memory_mib=512, cpu_millicores=1000, disk_bytes=4 * 1024**3, pids=128))
CONFIG = ComposeEnvironmentConfig(config_revision_id="p4-config", secret_refs=VALIDATION_DATABASE_REFS,
    parameters={"NGINX_WORKER_PROCESSES": "1"})


def enroll(maintenance, directory):
    maintenance.create_user(CreateUserRequest(user_id="owner", display_name="许可演练"))
    maintenance.create_project(CreateProjectRequest(project_id=PROJECT, owner_user_id="owner", name="许可演练"))
    token = SecretStr("chra1_" + token_urlsafe(32))
    with UnitOfWork(maintenance.engine) as uow:
        producer = SimpleNamespace(read_registration=lambda: TARGET)
        register_target_pool(uow, TARGET)
        register_target(uow, PROJECT, collect_target_registration(producer))
        enroll_remote(uow, credential_id="p4-credential", project_id=PROJECT, target_id=TARGET.target_id,
            installation_id=TARGET.installation_id, token=token, expires_at=datetime.now(UTC) + timedelta(hours=1))
    return new_session(maintenance, directory / "session"), token


def new_session(maintenance, destination):
    session = maintenance.issue_session(IssueSessionRequest(user_id="owner", credential_file=str(destination)))
    return _authenticated_actor("owner", session.session_id, 1)


def reference(kind, name):
    return EngineeringRef(kind=kind, object_id=name, revision="r1", authority="artifacts",
        digest=delivery_digest(name), digest_algorithm="sha256")


RELEASE = CreateReleaseRequest(build_operation_id="p4-build", variant_digest=delivery_digest("p4-variant"),
    verification_refs=(reference("evidence", "p4-evidence"),), verification_configuration=CONFIG)


def fixture_release(context, request, *, initial_images=None):
    artifacts = []
    for role in ("backend", "frontend", "postgres"):
        digest = delivery_digest(role)
        storage_id = "oci-" + digest[7:]
        image = delivery_digest([role, "config"])
        artifacts.append(BuildArtifactRecord(role=role, storage_id=storage_id, archive_digest=digest, archive_bytes=1024,
            content_ref=reference("artifact", storage_id), manifest_digest=delivery_digest([role, "manifest"]),
            config_digest=image, image_id=image))
    inputs = (reference("acceptance_assets", "p4-acceptance"),)
    recipe = BuildFileInput(path="fixture", digest=delivery_digest("fixture"))
    recipe2 = BuildFileInput(path="fixture-frontend", digest=delivery_digest("fixture-frontend"))
    compose_digest = content_digest(_BUILTIN_NOTES_COMPOSE.encode("utf-8"))
    compose_file = BuildFileInput(origin="controlled_recipe", path="compose.yaml", digest=compose_digest)
    runtime_ref = EngineeringRef(
        kind="runtime", object_id="p4-runtime", revision="r1", authority="artifacts",
        digest=compose_digest, digest_algorithm="sha256",
    )
    definition = BuildDefinition(
        recipes=(recipe, recipe2), locks=(recipe, recipe2), descriptor=recipe, compose=compose_file,
        compose_source=_BUILTIN_NOTES_COMPOSE, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery,
        preview=REFERENCE_NOTES_DESCRIPTOR.preview, output_roles=("frontend", "backend", "postgres"),
        database_mode="postgres_alembic", config_schema=recipe, runtime_contract_ref=runtime_ref,
        acceptance_assets_ref=inputs[0], toolchain_refs=(reference("artifact", "p4-tools"),),
        base_image_refs=(reference("artifact", "p4-base"),),
        migrations=tuple(BuildFileInput(path=path, digest=digest) for path, digest in REFERENCE_MIGRATION_FILES.items()),
        migration_chain=REFERENCE_CHAIN,
    )
    if initial_images:
        artifacts = tuple(initial_images.values())
    manifest = ReleaseManifest(release_id="p4-release", project_id=context.project_id, task_id="p4-task", build_run_id="p4-run",
        build_input_digest=delivery_digest(definition), source_commit="1" * 40, definition=definition,
        input_set=InputSet(input_set_id="p4-input", references=inputs, set_digest=input_set_digest(inputs)),
        artifacts=tuple(artifacts),
        runtime=compile_release_runtime(_BUILTIN_NOTES_COMPOSE, artifacts, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery),
        build_observation_id="p4-build-observation",
        build_method_ref=reference("method", "p4-build-method"), **request.model_dump())
    return write_object(context, "release", manifest.release_id, manifest)


@contextmanager
def release_inputs():
    def verify(connection, project_id, release):
        assert project_id == PROJECT and release.verification_refs == RELEASE.verification_refs

    schema, _ = deployment_application._REQUESTS[CreateReleaseRequest]
    checks = (DeploymentCheck(kind="archive", code="fixture", passed=True, detail="使用许可演练的发布资料"),)
    with (patch.dict(deployment_application._REQUESTS, {CreateReleaseRequest: (schema, fixture_release)}),
          patch.object(deployment_application, "inspect_delivery", return_value=checks),
          patch.object(deployment_control, "require_release_verification", verify),
          patch.object(remote_permits, "require_release_verification", verify)):
        yield


class SimulatedBackend(import_module("services.remote-agent.backend").Backend):
    """沿用 Remote 的计划、许可和账本检查，用容器响应模拟数据库已更新、前端创建失败。"""

    def __init__(self, ledger):
        def verify(requested):
            assert requested == TARGET.capacity

        resources = SimpleNamespace(mount=ledger.directory, verify=verify)
        super().__init__(ledger, None, resources, None)
        self.state = EnvironmentState(environment_revision=0)
        self.executed = []

    def _check_database_inputs(self, deployment):
        assert deployment.plan.configuration.configuration == CONFIG

    def has_managed_inputs(self, deployment) -> bool:
        return True

    def observe_binding(self, binding):
        return self.state

    def observe(self, deployment):
        return self.state

    def execute(self, deployment, step, revision, *, grant_id):
        op = deployment.operation_id
        self.executed.append(step.kind)
        assert self.ledger.step(op, step.step_id)["grant_id"] == grant_id
        assert revision == deployment.plan.expected_state.environment_revision + 1
        outcome = {"status": "succeeded"}
        if step.kind in {"database_migrate", "service_update", "approved_compensation"}:
            roles = {"database_migrate": "postgres", "service_update": "backend", "approved_compensation": "frontend"}
            artifact = next(item for item in deployment.manifest.artifacts if item.role == roles[step.kind])
            service = ObservedService(manifest_digest=artifact.manifest_digest, config_digest=artifact.config_digest,
                docker_identity_kind=TARGET.docker_identity_kind, loaded_image_id=artifact.manifest_digest,
                state="running", operation_id=op, release_id=deployment.plan.release_id,
                config_revision_id=CONFIG.config_revision_id)
            self.state = EnvironmentState(environment_revision=revision, database_revision=REFERENCE_HEAD,
                services={**self.state.services, artifact.role: service},
                release_id=deployment.plan.release_id if step.kind == "approved_compensation" else None,
                config_revision_id=CONFIG.config_revision_id)
            if step.kind == "database_migrate":
                outcome.update(database_operation_id=op, database_input_digest=step.input_digest,
                    database_postchecks=["schema_integrity", "data_integrity", "application_probe"])
            elif step.kind == "service_update":
                outcome.update(status="failed_known", reason_code="remote_service_update_failed")
        if step.kind == "health_verify":
            now = self.utc_now()
            outcome.update(health_started_at=(now - timedelta(seconds=30)).isoformat(),
                health_finished_at=now.isoformat(), health_samples=2)
        self.last_state = self.state
        return outcome
