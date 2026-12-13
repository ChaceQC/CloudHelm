"""在开发 Runner 的独立资源组中执行发布配方，不连接远端目标。"""

import os
import secrets
import time
from datetime import datetime
from importlib import import_module
from json import JSONDecodeError
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import quote

from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.delivery.release_recipe import archive_runtime, delivery_digest, parameter_contract_digest
from packages.contracts.p1.delivery_records import EnvironmentBinding, EnvironmentConfigRevision, EnvironmentState
from packages.contracts.p1.remote_bootstrap import REFERENCE_DATABASE_REFS

from . import archives
from .backend import Backend
from .docker_io import Docker
from .ledger import RemoteError
from .migration import POSTCHECKS


class _RunnerBudget:
    def __init__(self, resources, group, storage):
        self.resources, self.group, self.storage = resources, group, storage
        self.parent = group.unit
        self.mount = storage.admission.directory.parent
        self.initial_free = self._free()
        self.runtime_bytes = import_module("services.dev-runner.resource_development").RUNTIME_BYTES

    def _free(self):
        stat = os.statvfs(self.mount)
        return stat.f_bavail * stat.f_frsize

    def verify(self, requested):
        allocation = self.group.request.resources
        if requested != allocation.hard_limits:
            raise RemoteError("release_validation_resource_mismatch")
        self.resources.application.check_start(allocation.identity.reservation_id)
        self.storage.observe()
        self.group.observe()
        free = self._free()
        remaining = requested.disk_bytes - self.runtime_bytes - max(0, self.initial_free - free)
        if min(free, remaining) <= 0:
            raise RemoteError("release_validation_disk_exhausted")
        return {"available_bytes": min(free, remaining)}

    def authorize_network(self, network_id, namespace):
        self.group.authorize_network(network_id)


class _RunnerDocker(Docker):
    def __init__(self, directory, group):
        super().__init__(directory, group.socket)
        self.group = group

    def api(self, method, path, payload=None, **kwargs):
        if method == "POST" and path == "/networks/create":
            payload["Labels"]["cloudhelm.resource-binding"] = self.group.binding
        return super().api(method, path, payload, **kwargs)


class _WorkArea:
    """观察服务时只承认本次已登记启动意图的步骤。"""

    def __init__(self, directory, operation_id):
        self.directory, self.operation_id = directory, operation_id
        self.intents = {}

    def step(self, operation, step):
        return self.intents.get(step) if operation == self.operation_id else None


class _LocalBackend(Backend):
    def __init__(self, ledger, docker, resources, store):
        super().__init__(ledger, docker, resources, store, secret_files={})
        # 同名槽位在本次临时数据库中独立解析。随机值不写入配置、回执或事件。
        self._values = {
            REFERENCE_DATABASE_REFS["POSTGRES_PASSWORD"]: secrets.token_urlsafe(32),
            REFERENCE_DATABASE_REFS["DATABASE_URL"]:
                f"postgresql+psycopg://reference_app:{secrets.token_urlsafe(32)}@postgres:5432/reference_notes",
        }

    def _environment(self, deployment, role):
        values = deployment.plan.normalized_spec.services[role].environment
        return {key: self._values[value] if value.startswith("secret://") else value
                for key, value in values.items()}

    def check_current(self, deployment):
        # 本机权限、租期和资源由 Runner 预留控制，不签发远端部署许可。
        self.check_local_gate()
        if self.last_state is not None and self.observe(deployment) != self.last_state:
            raise RemoteError("release_validation_state_changed")

    def download(self, operation, artifact, output, *, resume_offset, work_deadline):
        if operation != self.current.operation_id:
            raise RemoteError("release_validation_operation_mismatch")
        with self.channel.open_archive(artifact.storage_id) as source:
            source.seek(resume_offset)
            while block := source.read(1024 * 1024):
                if time.monotonic() >= work_deadline:
                    raise RemoteError("remote_archive_deadline_exceeded")
                output.write(block)

    def _artifacts(self, deployment, step):
        directory = self.directory / deployment.operation_id
        directory.mkdir(mode=0o700)
        deadline = time.monotonic() + step.max_runtime_seconds

        def available():
            if time.monotonic() >= deadline:
                raise RemoteError("remote_archive_deadline_exceeded")
            return self.resources.verify(deployment.plan.configuration.resources)

        facts = archives.prepare(self, self.docker, deployment, directory,
            check_resources=available, work_deadline=deadline)
        available()
        return {"status": "succeeded", "archives": facts}


def _recipe(operation_id, build, configuration, group):
    artifacts = tuple(sorted(build.content.artifacts, key=lambda item: item.role))
    runtime = archive_runtime(artifacts)
    normalized = bind_environment_config(runtime, configuration)
    runner = group.request.resources.identity.executor_instance_id
    binding = EnvironmentBinding(binding_id=operation_id, project_id=build.record.project_id,
        environment_id=operation_id, target_id=runner, installation_id=operation_id, namespace="ch-" + operation_id)
    config = EnvironmentConfigRevision(binding_id=operation_id, revision=1, configuration=configuration,
        parameter_contract_digest=parameter_contract_digest(runtime), resources=group.request.resources.hard_limits)
    # 复用实际部署的五步输入。验证尚未创建 Release，也没有远端部署计划或审批。
    manifest = SimpleNamespace(artifacts=artifacts, definition=build.record.fixed_inputs.definition)
    plan = SimpleNamespace(binding=binding, normalized_spec=normalized, configuration=config,
        expected_state=EnvironmentState(environment_revision=0), docker_identity_kind="oci_manifest",
        release_id=runtime.release_id)
    plan.steps, plan.step_inputs = plan_steps(manifest, binding, config, normalized, plan.expected_state, plan)
    digest = delivery_digest({"operation_id": operation_id, "build_input_digest": build.record.build_input_digest,
        "configuration": delivery_digest(config), "steps": plan.step_inputs})
    return SimpleNamespace(operation_id=operation_id, manifest=manifest, plan=plan, plan_digest=digest)


def _migrate(backend, deployment, step):
    try:
        result = backend.execute(deployment, step, 1)
    except (RemoteError, JSONDecodeError):
        result = {"status": "unknown"}
    if result["status"] != "succeeded":
        # 只查询原操作，绝不再次执行迁移。
        backend.check_local_gate()
        try:
            result = backend.query(deployment, step)
            backend.last_state = backend.observe(deployment)
        except (RemoteError, JSONDecodeError):
            raise TaskBoundaryError("release_validation_migration_unconfirmed") from None
    target = deployment.plan.step_inputs[step.kind]["target_database_revision"]
    if (result["status"] != "succeeded" or result["database_operation_id"] != deployment.operation_id
            or result["database_input_digest"] != step.input_digest
            or set(result["database_postchecks"]) != set(POSTCHECKS)
            or backend.last_state.database_revision != target):
        raise TaskBoundaryError("release_validation_migration_unconfirmed")
    return result


def _steps(backend, deployment, progress):
    backend.validate(deployment)
    plan, results = deployment.plan, {}
    for step in plan.steps:
        progress(step.kind)
        backend.check_current(deployment)
        backend.ledger.intents[step.step_id] = step.input_digest
        result = (_migrate(backend, deployment, step) if step.kind == "database_migrate"
                  else backend.execute(deployment, step, 1))
        state = backend.last_state
        if result["status"] != "succeeded" or state.unregistered_resources:
            raise RemoteError("release_validation_step_unconfirmed")
        if step.kind in {"service_update", "health_verify"} and (
                state.environment_revision != 1 or state.release_id != plan.release_id
                or state.config_revision_id != plan.configuration.configuration.config_revision_id
                or state.database_revision != plan.step_inputs["health_verify"]["database_revision"]
                or set(state.services) != set(plan.normalized_spec.services)
                or any(service.state != "running" for service in state.services.values())):
            raise RemoteError("release_validation_service_unconfirmed")
        results[step.kind] = result
    health = results["health_verify"]
    start, end = (datetime.fromisoformat(health[key]) for key in ("health_started_at", "health_finished_at"))
    if health["health_samples"] < 2 or (end - start).total_seconds() < plan.step_inputs["health_verify"]["window_seconds"]:
        raise RemoteError("release_validation_health_incomplete")
    backend.check_local_gate()
    return dict(step_input_digests=backend.ledger.intents, archive_digests=results["artifact_prepare"]["archives"],
        configuration_digest=results["runtime_input_check"]["configuration_digest"],
        database_postchecks=results["database_migrate"]["database_postchecks"], state=backend.last_state,
        health_started_at=start, health_finished_at=end, health_samples=health["health_samples"])


def _cleanup(docker, deployment):
    namespace = deployment.plan.binding.namespace
    roles = (*deployment.plan.normalized_spec.services, "migration", "migration-query")
    names = {"/" + namespace + "-" + role for role in roles}
    for item in docker.api("GET", "/containers/json?all=1"):
        if names.isdisjoint(item["Names"]):
            continue
        if docker.inspect(item["Id"])["HostConfig"]["CgroupParent"] != docker.group.unit:
            raise RemoteError("release_validation_cleanup_unconfirmed")
        path = "/containers/" + item["Id"]
        docker.api("POST", path + "/update", {"RestartPolicy": {"Name": "no"}})
        docker.api("POST", path + "/stop?t=10", expected=(204, 304, 404))
        docker.api("DELETE", path, expected=(204, 404))
    for kind, suffix in (("volumes", "database"), ("networks", "application")):
        items = docker.api("GET", "/" + kind)
        if kind == "volumes":
            items = items["Volumes"] or []
        for item in items:
            if item["Name"] == namespace + "-" + suffix:
                if (item.get("Labels") or {}).get("cloudhelm.operation") != deployment.operation_id:
                    raise RemoteError("release_validation_cleanup_unconfirmed")
                docker.api("DELETE", "/" + kind + "/" + (item.get("Id") or item["Name"]))
    for tag in deployment.plan.step_inputs["artifact_prepare"]["local_tags"].values():
        docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))


def run(resources, storage, group, operation_id, build, configuration, progress):
    deployment = _recipe(operation_id, build, configuration, group)
    budget = _RunnerBudget(resources, group, storage)
    with (group.context(), ArtifactStore(storage.archive_root / "artifacts") as store,
          TemporaryDirectory(prefix="release-" + operation_id + "-", dir=storage.workspace_root) as work):
        area = _WorkArea(Path(work), operation_id)
        docker = _RunnerDocker(area.directory / "docker", group)
        backend = _LocalBackend(area, docker, budget, store)
        try:
            facts = _steps(backend, deployment, progress)
            progress("cleanup")
            return facts
        except RemoteError as error:
            raise TaskBoundaryError(str(error)) from None
        finally:
            try:
                _cleanup(docker, deployment)
            except RemoteError:
                raise TaskBoundaryError("release_validation_cleanup_unconfirmed") from None
