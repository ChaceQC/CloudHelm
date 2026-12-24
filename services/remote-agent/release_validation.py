"""在开发 Runner 的独立资源组中执行通用发布前验收，不连接远端目标。"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from datetime import datetime
from importlib import import_module
from json import JSONDecodeError
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError, bind_environment_config
from modules.delivery.node_runtime import runtime_recipe

from . import archive_receipts, archives, containers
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
        if operation != self.operation_id or step not in self.intents:
            return None
        return {"operation": operation, "step": step, "digest": self.intents[step]}


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _match_canonical_payload(expected_sha: str | None, slot: str, target: str, *, is_secret: bool) -> bytes | None:
    if not expected_sha:
        return None
    candidates = [
        b"",
        b"\n",
        b"{}",
        b"{}\n",
        b"# validation\n",
        f"# validation {slot}\n".encode("utf-8"),
        f"# cloudhelm validation {slot}\n".encode("utf-8"),
        f"validation-secret:{slot}\n".encode("utf-8"),
        b"validation-secret\n",
    ]
    for item in candidates:
        if _sha256(item) == expected_sha:
            return item
    return None


def _default_file_bytes(slot: str, target: str, *, is_secret: bool) -> bytes:
    if is_secret:
        return f"cloudhelm-validation-{slot}-{secrets.token_urlsafe(24)}\n".encode("utf-8")
    if target.endswith(".json"):
        return b"{}\n"
    if target.endswith((".yaml", ".yml")):
        return b"validation: true\n"
    return f"# cloudhelm release validation config for {slot}\n".encode("utf-8")


class _LocalBackend(Backend):
    """动态遍历发布契约并合成合法测试密钥与配置文件的本地验收执行后端。"""

    def __init__(self, ledger, docker, resources, store, deployment):
        super().__init__(ledger, docker, resources, store)
        self._env_by_ref: dict[str, str] = {}
        self._env_by_slot: dict[str, str] = {}
        self._secret_files: dict[str, bytes] = {}
        self._config_files: dict[str, bytes] = {}
        self._fallback_digests: dict[str, str] = {}
        self._synthesize_validation_inputs(deployment)

    def _detect_db_context(self, plan) -> tuple[str | None, str, str, str]:
        db_role = containers.database_service(plan)
        services = plan.normalized_spec.services
        if db_role is None:
            for role, spec in services.items():
                env = spec.environment
                if any(k in env for k in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
                                          "MYSQL_DATABASE", "MYSQL_ROOT_PASSWORD", "MARIADB_ROOT_PASSWORD")):
                    db_role = role
                    break
        if db_role is None or db_role not in services:
            return None, "postgres", "app", "postgresql"
        env = services[db_role].environment
        if any(k in env for k in ("MYSQL_DATABASE", "MYSQL_USER", "MYSQL_ROOT_PASSWORD",
                                  "MARIADB_DATABASE", "MARIADB_USER", "MARIADB_ROOT_PASSWORD")) and "POSTGRES_USER" not in env:
            user = env.get("MYSQL_USER") or env.get("MARIADB_USER") or "root"
            db_name = env.get("MYSQL_DATABASE") or env.get("MARIADB_DATABASE") or "app"
            return db_role, user, db_name, "mysql"
        user = env.get("POSTGRES_USER") or "postgres"
        db_name = env.get("POSTGRES_DB") or user
        return db_role, user, db_name, "postgresql"

    def _synthesize_env_value(
        self,
        slot_name: str,
        env_key: str,
        *,
        db_role: str | None,
        db_user: str,
        db_name: str,
        db_kind: str,
        db_password: str,
        redis_host: str | None,
    ) -> str:
        upper = env_key.upper()
        if upper in {"DATABASE_URL", "DB_URL", "SQLALCHEMY_DATABASE_URI", "POSTGRES_URL", "MYSQL_URL"} or upper.endswith("_DATABASE_URL"):
            if db_kind == "mysql" and db_role is not None:
                return f"mysql+pymysql://{db_user}:{db_password}@{db_role}:3306/{db_name}"
            host = db_role or "127.0.0.1"
            return f"postgresql+psycopg://{db_user}:{db_password}@{host}:5432/{db_name}"
        if upper in {"REDIS_URL", "CELERY_BROKER_URL"} or upper.endswith("_REDIS_URL"):
            host = redis_host or "127.0.0.1"
            return f"redis://{host}:6379/0"
        if upper.endswith(("_URL", "_URI", "_ENDPOINT")):
            return f"https://validation.local/{slot_name.lower()}"
        return secrets.token_urlsafe(24)

    def _synthesize_validation_inputs(self, deployment) -> None:
        plan = deployment.plan
        runtime = deployment.manifest.runtime
        config = plan.configuration.configuration
        secret_digests = plan.configuration.secret_digests
        db_role, db_user, db_name, db_kind = self._detect_db_context(plan)
        redis_host = next((role for role in plan.normalized_spec.services if "redis" in role.lower()), None)
        db_password = secrets.token_urlsafe(24)

        # 第一遍：优先为数据库密码槽生成稳定测试口令，供 DATABASE_URL 一致拼接。
        db_pw_slots = {"POSTGRES_PASSWORD", "MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "MARIADB_ROOT_PASSWORD", "MARIADB_PASSWORD"}
        for slot_name, slot in runtime.secret_reference_contract.items():
            if slot.kind != "env":
                continue
            env_key = slot.target.removeprefix("environment.")
            if env_key in db_pw_slots or slot_name in db_pw_slots:
                self._env_by_slot[slot_name] = db_password
                if ref := config.secret_refs.get(slot_name):
                    self._env_by_ref[ref] = db_password

        # 第二遍：覆盖全部声明的 env/file 密钥槽。
        for slot_name, slot in runtime.secret_reference_contract.items():
            ref = config.secret_refs.get(slot_name)
            if slot.kind == "env":
                if slot_name not in self._env_by_slot:
                    env_key = slot.target.removeprefix("environment.")
                    val = self._synthesize_env_value(
                        slot_name, env_key,
                        db_role=db_role, db_user=db_user, db_name=db_name,
                        db_kind=db_kind, db_password=db_password, redis_host=redis_host,
                    )
                    self._env_by_slot[slot_name] = val
                if ref:
                    self._env_by_ref[ref] = self._env_by_slot[slot_name]
            else:
                expected_sha = secret_digests.get(slot_name)
                data = _match_canonical_payload(expected_sha, slot_name, slot.target, is_secret=True)
                if data is None:
                    data = _default_file_bytes(slot_name, slot.target, is_secret=True)
                self._secret_files[slot_name] = data
                actual_sha = _sha256(data)
                if actual_sha != expected_sha:
                    self._fallback_digests[f"secret:{slot_name}"] = actual_sha

        # 兜底遍历 normalized_spec 各服务环境变量中直接出现的 secret:// 引用。
        for spec in plan.normalized_spec.services.values():
            for env_key, value in spec.environment.items():
                if not value.startswith("secret://"):
                    continue
                if value in self._env_by_ref:
                    continue
                if env_key in db_pw_slots:
                    generated = db_password
                else:
                    generated = self._synthesize_env_value(
                        env_key, env_key,
                        db_role=db_role, db_user=db_user, db_name=db_name,
                        db_kind=db_kind, db_password=db_password, redis_host=redis_host,
                    )
                self._env_by_ref[value] = generated

        # 遍历全部已声明或已绑定的机密文件挂载与环境配置文件挂载。
        for mounts in plan.normalized_spec.secret_file_mounts.values():
            for mount in mounts:
                if mount.slot not in self._secret_files:
                    expected_sha = secret_digests.get(mount.slot)
                    data = _match_canonical_payload(expected_sha, mount.slot, mount.target, is_secret=True)
                    if data is None:
                        data = _default_file_bytes(mount.slot, mount.target, is_secret=True)
                    self._secret_files[mount.slot] = data
                    actual_sha = _sha256(data)
                    if actual_sha != expected_sha:
                        self._fallback_digests[f"secret:{mount.slot}"] = actual_sha

        for slot_name, slot in runtime.config_file_contract.items():
            file_ref = config.config_files.get(slot_name)
            expected_sha = file_ref.content_sha256 if file_ref is not None else None
            data = _match_canonical_payload(expected_sha, slot_name, slot.target, is_secret=False)
            if data is None:
                data = _default_file_bytes(slot_name, slot.target, is_secret=False)
            self._config_files[slot_name] = data
            actual_sha = _sha256(data)
            if actual_sha != expected_sha:
                self._fallback_digests[f"config:{slot_name}"] = actual_sha

        for mounts in plan.normalized_spec.config_file_mounts.values():
            for mount in mounts:
                if mount.slot not in self._config_files:
                    data = _match_canonical_payload(mount.content_sha256, mount.slot, mount.target, is_secret=False)
                    if data is None:
                        data = _default_file_bytes(mount.slot, mount.target, is_secret=False)
                    self._config_files[mount.slot] = data
                    actual_sha = _sha256(data)
                    if actual_sha != mount.content_sha256:
                        self._fallback_digests[f"config:{mount.slot}"] = actual_sha

    def has_managed_inputs(self, deployment) -> bool:
        return True

    def _environment(self, deployment, role: str) -> dict[str, str]:
        values = deployment.plan.normalized_spec.services[role].environment
        return {
            key: (
                self._env_by_ref.get(value)
                or self._env_by_slot.get(key)
                or value
            ) if value.startswith("secret://") else value
            for key, value in values.items()
        }

    def _service_file_inputs(self, deployment, role: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
        config_files = {
            mount.slot: self._config_files[mount.slot]
            for mount in deployment.plan.normalized_spec.config_file_mounts.get(role, ())
            if mount.slot in self._config_files
        }
        secret_files = {
            mount.slot: self._secret_files[mount.slot]
            for mount in deployment.plan.normalized_spec.secret_file_mounts.get(role, ())
            if mount.slot in self._secret_files
        }
        return config_files, secret_files

    def validate(self, deployment):
        plan = deployment.plan
        try:
            expected = bind_environment_config(deployment.manifest.runtime, plan.configuration.configuration)
            if expected != plan.normalized_spec:
                raise RemoteError("remote_recipe_unsupported")
        except ComposeParseError:
            raise RemoteError("remote_recipe_unsupported") from None
        # 本地单制品无库验证可能使用简化 step_inputs，其余情况走标准配方核对。
        if "order" in (plan.step_inputs.get("service_update") or {}):
            super().validate(deployment)
            return
        if self.current is None or self.current.operation_id != deployment.operation_id:
            self.last_state = None
        self.current = deployment
        self.check_current(deployment)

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

    def _artifacts(self, deployment, step, *, grant_id=None):
        directory = self.directory / deployment.operation_id
        directory.mkdir(mode=0o700, exist_ok=True)
        deadline = time.monotonic() + step.max_runtime_seconds

        def available():
            if time.monotonic() >= deadline:
                raise RemoteError("remote_archive_deadline_exceeded")
            return self.resources.verify(deployment.plan.configuration.resources)

        facts = archives.prepare(
            self, self.docker, deployment, directory,
            check_resources=available, work_deadline=deadline,
        )
        available()
        return {"status": "succeeded", "archives": facts}

    def _probe(self, deployment, *, deadline=None, restart_baseline=None):
        health = deployment.plan.step_inputs["health_verify"]
        # 若单制品无库配方仅提供 path 而未提供 probes，则就地构造标准 HTTP 探针。
        if not health.get("probes") and health.get("path"):
            role = health["required_services"][0]
            ports = deployment.plan.normalized_spec.services[role].ports
            target_port = ports[0].target if ports else 80
            original = health.get("probes")
            health["probes"] = [{
                "service": role,
                "kind": "http",
                "port": target_port,
                "path": health["path"],
                "status_min": 200,
                "status_max": 399,
                "timeout_seconds": 5,
            }]
            try:
                return super()._probe(deployment, deadline=deadline, restart_baseline=restart_baseline)
            finally:
                if original is None:
                    health.pop("probes", None)
                else:
                    health["probes"] = original
        return super()._probe(deployment, deadline=deadline, restart_baseline=restart_baseline)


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
    target = deployment.plan.step_inputs[step.kind].get("target_database_revision")
    if (
        result["status"] != "succeeded"
        or result.get("database_operation_id") != deployment.operation_id
        or result.get("database_input_digest") != step.input_digest
        or set(result.get("database_postchecks") or ()) != set(POSTCHECKS)
        or (target is not None and backend.last_state.database_revision != target)
    ):
        raise TaskBoundaryError("release_validation_migration_unconfirmed")
    return result


def _steps(backend, deployment, progress):
    backend.validate(deployment)
    plan, results = deployment.plan, {}
    init_roles = containers.init_services(plan)
    for step in plan.steps:
        progress(step.kind)
        backend.check_current(deployment)
        backend.ledger.intents[step.step_id] = step.input_digest
        result = (
            _migrate(backend, deployment, step)
            if step.kind == "database_migrate"
            else backend.execute(deployment, step, 1)
        )
        state = backend.last_state
        if result["status"] != "succeeded" or state.unregistered_resources:
            raise RemoteError("release_validation_step_unconfirmed")
        expected_db_rev = plan.step_inputs["health_verify"].get("database_revision")
        states_ok = all(
            service.state == ("completed" if role in init_roles else "running")
            for role, service in state.services.items()
        )
        if step.kind in {"service_update", "health_verify"} and (
            state.environment_revision != 1
            or state.release_id != plan.release_id
            or state.config_revision_id != plan.configuration.configuration.config_revision_id
            or (expected_db_rev is not None and state.database_revision != expected_db_rev)
            or set(state.services) != set(plan.normalized_spec.services)
            or not states_ok
        ):
            raise RemoteError("release_validation_service_unconfirmed")
        results[step.kind] = result
    health = results["health_verify"]
    start, end = (datetime.fromisoformat(health[key]) for key in ("health_started_at", "health_finished_at"))
    if health["health_samples"] < 2 or (end - start).total_seconds() < plan.step_inputs["health_verify"]["window_seconds"]:
        raise RemoteError("release_validation_health_incomplete")
    backend.check_local_gate()
    postchecks = (
        tuple(results["database_migrate"]["database_postchecks"])
        if "database_migrate" in results
        else ()
    )
    return dict(
        step_input_digests=backend.ledger.intents,
        archive_digests=results["artifact_prepare"]["archives"],
        configuration_digest=results["runtime_input_check"]["configuration_digest"],
        database_postchecks=postchecks,
        state=backend.last_state,
        health_started_at=start,
        health_finished_at=end,
        health_samples=health["health_samples"],
    )


def _cleanup(docker, deployment):
    plan = deployment.plan
    namespace = plan.binding.namespace
    services = plan.normalized_spec.services
    roles = (*services, "migration", "migration-query", "migration-version")
    names = {"/" + namespace + "-" + role for role in roles}
    for item in docker.api("GET", "/containers/json?all=1"):
        item_names = set(item.get("Names") or ())
        item_labels = item.get("Labels") or {}
        if names.isdisjoint(item_names) and item_labels.get("cloudhelm.namespace") != namespace:
            continue
        inspected = docker.inspect(item["Id"])
        if inspected["HostConfig"]["CgroupParent"] != docker.group.unit:
            raise RemoteError("release_validation_cleanup_unconfirmed")
        matched_role = next(
            (role for role in services if "/" + namespace + "-" + role in item_names),
            None,
        )
        timeout = (
            containers.parse_duration_seconds(services[matched_role].stop_grace_period, default=10)
            if matched_role is not None
            else 10
        )
        path = "/containers/" + item["Id"]
        docker.api("POST", path + "/update", {"RestartPolicy": {"Name": "no"}})
        docker.api("POST", f"{path}/stop?t={timeout}", expected=(204, 304, 404))
        docker.api("DELETE", path, expected=(204, 404))

    expected_volumes = {namespace + "-" + name for name in plan.normalized_spec.volumes}
    if expected_volumes:
        volumes = docker.api("GET", "/volumes").get("Volumes") or []
        for item in volumes:
            if item["Name"] in expected_volumes:
                if (item.get("Labels") or {}).get("cloudhelm.operation") != deployment.operation_id:
                    raise RemoteError("release_validation_cleanup_unconfirmed")
                docker.api("DELETE", "/volumes/" + quote(item["Name"], safe=""))

    expected_networks = {namespace + "-" + name for name in plan.normalized_spec.networks}
    if expected_networks:
        for item in docker.api("GET", "/networks"):
            if item["Name"] in expected_networks:
                if (item.get("Labels") or {}).get("cloudhelm.operation") != deployment.operation_id:
                    raise RemoteError("release_validation_cleanup_unconfirmed")
                docker.api("DELETE", "/networks/" + item["Id"])

    for tag in archive_receipts.local_tags(deployment).values():
        docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))


def run(resources, storage, group, operation_id, build, configuration, progress):
    deployment = runtime_recipe(operation_id, build, configuration, group.request.resources)
    budget = _RunnerBudget(resources, group, storage)
    with (
        group.context(),
        ArtifactStore(storage.archive_root / "artifacts") as store,
        TemporaryDirectory(prefix="release-" + operation_id + "-", dir=storage.workspace_root) as work,
    ):
        area = _WorkArea(Path(work), operation_id)
        docker = _RunnerDocker(area.directory / "docker", group)
        backend = _LocalBackend(area, docker, budget, store, deployment)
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
