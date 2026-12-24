"""按批准的发布规格和步骤执行，凭步级许可拉取托管密钥、配置文件与 Registry 凭据。"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
import secrets
import socket
import stat
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from psycopg import sql
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from modules.collaboration.errors import TaskBoundaryError
from modules.delivery.compose import ComposeParseError, bind_environment_config
from modules.delivery.deployment_planning import plan_steps
from modules.delivery.release_recipe import delivery_digest
from packages.contracts.p1.delivery_records import EnvironmentState
from packages.contracts.p1.remote_delivery import RemotePlan
from . import archive_receipts, archives, containers, emergency_ledger, migration, observations, step_receipts
from .evidence import Collector
from .ledger import RemoteError, private_directory
from .loopback import ProbeFailure, container_ip, entry_endpoints

_MAX_MANAGED_BYTES = 262_144
_ALLOWED_DB_DRIVERS = frozenset({
    "postgresql", "postgres", "mysql", "mariadb", "sqlite", "mssql", "oracle", "mongodb", "redis", "rediss",
})


def _application_url(value: str):
    """校验应用数据库连接串：支持多驱动、任意端口、查询参数与外部托管库主机名。"""
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise RemoteError("remote_database_secret_scope_invalid") from None
    driver_base = (url.drivername or "").split("+", 1)[0].lower()
    if driver_base not in _ALLOWED_DB_DRIVERS:
        raise RemoteError("remote_database_secret_scope_invalid")
    if driver_base != "sqlite":
        if not url.host or (url.port is not None and not (1 <= url.port <= 65535)):
            raise RemoteError("remote_database_secret_scope_invalid")
    return url


def _managed_key(identity: str, digest: str) -> str:
    return hashlib.sha256(f"{identity}\0{digest}".encode("utf-8")).hexdigest()


def _atomic_write_0400(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), 0o400)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _read_verified(path: Path, expected_sha256: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise RemoteError("remote_secret_reference_unavailable") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > _MAX_MANAGED_BYTES
        ):
            raise RemoteError("remote_secret_file_permissions_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(_MAX_MANAGED_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > _MAX_MANAGED_BYTES or "sha256:" + hashlib.sha256(data).hexdigest() != expected_sha256:
        raise RemoteError("remote_secret_reference_unavailable")
    return data


def _sql_single_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class Backend:
    def __init__(self, ledger, docker, resources, channel):
        self.ledger, self.docker, self.resources, self.channel = ledger, docker, resources, channel
        if not ledger.directory.resolve().is_relative_to(resources.mount):
            raise RemoteError("remote_state_outside_admitted_filesystem")
        self.directory = private_directory(ledger.directory / "execution")
        self.managed_secrets_dir = private_directory(self.directory / "managed-secrets")
        self.managed_configs_dir = private_directory(self.directory / "managed-configs")
        self.current = None
        self.observed_deployment = None
        self.revision = None
        self.last_state = None
        self.evidence = Collector()
        self.loopback = None
        self._hub_time = None
        self._registry_credentials: dict[str, dict[str, dict]] = {}

    def sync_hub_time(self, hub_time):
        self._hub_time = hub_time, time.clock_gettime_ns(time.CLOCK_BOOTTIME)

    def utc_now(self):
        if self._hub_time is None:
            return datetime.now(UTC)
        sampled, received_ns = self._hub_time
        elapsed_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - received_ns
        return sampled + timedelta(microseconds=elapsed_ns // 1000)

    def _secret_path(self, secret_ref: str, digest: str) -> Path:
        return self.managed_secrets_dir / _managed_key(secret_ref, digest)

    def _config_file_path(self, file_version_id: str, digest: str) -> Path:
        return self.managed_configs_dir / _managed_key(file_version_id, digest)

    def store_managed_secret(self, secret_ref: str, digest: str, data: bytes) -> None:
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest or len(data) > _MAX_MANAGED_BYTES:
            raise RemoteError("remote_secret_reference_unavailable")
        _atomic_write_0400(self._secret_path(secret_ref, digest), data)

    def store_managed_config_file(self, file_version_id: str, digest: str, data: bytes) -> None:
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest or len(data) > 65_536:
            raise RemoteError("remote_config_file_unavailable")
        _atomic_write_0400(self._config_file_path(file_version_id, digest), data)

    def has_managed_inputs(self, deployment) -> bool:
        config = deployment.plan.configuration.configuration
        secret_digests = deployment.plan.configuration.secret_digests
        for slot, ref in config.secret_refs.items():
            digest = secret_digests.get(slot)
            if not digest:
                return False
            try:
                _read_verified(self._secret_path(ref, digest), digest)
            except RemoteError:
                return False
        for file_ref in config.config_files.values():
            try:
                _read_verified(
                    self._config_file_path(file_ref.file_version_id, file_ref.content_sha256),
                    file_ref.content_sha256,
                )
            except RemoteError:
                return False
        return True

    def _needed_registry_credential_ids(self, deployment) -> set[str]:
        return {
            src.credential_id
            for src in getattr(deployment.plan, "registry_sources", ())
            if src.credential_id is not None
        }

    def _ensure_bundle_inputs(self, deployment, grant_id: str | None, *, require_registry: bool = False) -> None:
        plan = deployment.plan
        config = plan.configuration.configuration
        need_secrets_or_configs = bool(config.secret_refs or config.config_files) and not self.has_managed_inputs(deployment)
        required_creds = self._needed_registry_credential_ids(deployment) if require_registry else set()
        cached_creds = self._registry_credentials.get(deployment.operation_id, {})
        need_creds = bool(required_creds - set(cached_creds))
        if not need_secrets_or_configs and not need_creds:
            return
        if self.channel is None or not hasattr(self.channel, "bundle_inputs") or not grant_id:
            if need_creds and not need_secrets_or_configs:
                raise RemoteError("remote_registry_access_denied")
            raise RemoteError("remote_secret_reference_unavailable")
        bundle = self.channel.bundle_inputs(
            deployment.operation_id,
            grant_id,
            plan.executor_instance,
            plan.generation,
        )
        if bundle.operation_id != deployment.operation_id or bundle.plan_digest != deployment.plan_digest:
            raise RemoteError("remote_secret_reference_unavailable")
        secret_digests = plan.configuration.secret_digests
        for item in bundle.secrets:
            expected_ref = config.secret_refs.get(item.slot)
            expected_sha = secret_digests.get(item.slot)
            if expected_ref != item.secret_ref or not expected_sha or item.content_sha256 != expected_sha:
                raise RemoteError("remote_secret_reference_unavailable")
            try:
                raw = base64.b64decode(item.content_base64, validate=True)
            except (ValueError, TypeError):
                raise RemoteError("remote_secret_reference_unavailable") from None
            self.store_managed_secret(item.secret_ref, expected_sha, raw)
        for item in bundle.config_files:
            expected = config.config_files.get(item.slot)
            if expected is None or expected.file_version_id != item.file_version_id or expected.content_sha256 != item.content_sha256:
                raise RemoteError("remote_config_file_unavailable")
            self.store_managed_config_file(
                item.file_version_id,
                expected.content_sha256,
                item.content_utf8.encode("utf-8"),
            )
        if bundle.registry_credentials:
            op_creds = self._registry_credentials.setdefault(deployment.operation_id, {})
            for cred in bundle.registry_credentials:
                try:
                    raw_secret = base64.b64decode(cred.secret_base64, validate=True)
                    secret_text = raw_secret.decode("utf-8")
                except (ValueError, TypeError, UnicodeDecodeError):
                    raise RemoteError("remote_registry_access_denied") from None
                if "sha256:" + hashlib.sha256(raw_secret).hexdigest() != cred.secret_sha256:
                    raise RemoteError("remote_registry_access_denied")
                op_creds[cred.credential_id] = {
                    "credential_id": cred.credential_id,
                    "registry_host": cred.registry_host,
                    "auth_kind": cred.auth_kind,
                    "username": cred.username,
                    "secret": secret_text,
                }
        if (config.secret_refs or config.config_files) and not self.has_managed_inputs(deployment):
            raise RemoteError("remote_secret_reference_unavailable")
        if require_registry:
            op_creds = self._registry_credentials.get(deployment.operation_id, {})
            for src in getattr(plan, "registry_sources", ()):
                if src.credential_id is not None:
                    matched = op_creds.get(src.credential_id)
                    if matched is None or matched["registry_host"] != src.registry_host:
                        raise RemoteError("remote_registry_access_denied")

    def _read_secret_bytes(self, deployment, slot: str, secret_ref: str) -> bytes:
        digest = deployment.plan.configuration.secret_digests.get(slot)
        if not digest:
            raise RemoteError("remote_secret_reference_unavailable")
        return _read_verified(self._secret_path(secret_ref, digest), digest)

    def _service_file_inputs(self, deployment, role: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
        config_files: dict[str, bytes] = {}
        for mount in deployment.plan.normalized_spec.config_file_mounts.get(role, ()):
            config_files[mount.slot] = _read_verified(
                self._config_file_path(mount.file_version_id, mount.content_sha256),
                mount.content_sha256,
            )
        secret_files: dict[str, bytes] = {}
        for mount in deployment.plan.normalized_spec.secret_file_mounts.get(role, ()):
            secret_files[mount.slot] = self._read_secret_bytes(deployment, mount.slot, mount.secret_ref)
        return config_files, secret_files

    def validate(self, deployment):
        plan = deployment.plan
        try:
            expected = bind_environment_config(deployment.manifest.runtime, plan.configuration.configuration)
            if expected != plan.normalized_spec:
                raise RemoteError("remote_recipe_unsupported")
            sig = inspect.signature(plan_steps)
            kwargs = {}
            if "recovery_of" in sig.parameters:
                kwargs["recovery_of"] = getattr(plan, "recovery_of", None)
            if "registry_sources" in sig.parameters:
                kwargs["registry_sources"] = getattr(plan, "registry_sources", ())
            if "allow_database_restart" in sig.parameters:
                kwargs["allow_database_restart"] = getattr(plan, "allow_database_restart", False)
            if "rollback_skip_migrations" in sig.parameters:
                kwargs["rollback_skip_migrations"] = bool(
                    (plan.step_inputs.get("service_update") or {}).get("rollback_skip_migrations", False)
                )
            steps, inputs = plan_steps(
                deployment.manifest,
                plan.binding,
                plan.configuration,
                expected,
                plan.expected_state,
                plan,
                **kwargs,
            )
        except ComposeParseError:
            raise RemoteError("remote_recipe_unsupported") from None
        except TaskBoundaryError as error:
            raise RemoteError(error.code) from None
        if steps != plan.steps or inputs != plan.step_inputs:
            raise RemoteError("remote_step_recipe_mismatch")
        if self.loopback:
            self.loopback.require_available(plan)
        if self.current is None or self.current.operation_id != deployment.operation_id:
            self.last_state = None
        self.current = deployment
        self.check_current(deployment)

    def check_local_gate(self):
        if self.current is None:
            raise RemoteError("remote_plan_not_selected")
        emergency_ledger.check_normal(self.ledger, self.current)
        self.resources.verify(self.current.plan.configuration.resources)

    def check_current(self, deployment):
        self.check_local_gate()
        if self.utc_now() >= min(deployment.plan.start_before, deployment.approval.expires_at):
            raise RemoteError("remote_plan_expired")
        if self.last_state is not None and self.observe(deployment) != self.last_state:
            raise RemoteError("remote_actual_state_drift")

    def observe_retained(self, binding, baseline):
        row = self.ledger.db.execute(
            "SELECT id,digest,payload FROM operations WHERE binding=? AND status='succeeded' "
            "ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,),
        ).fetchone()
        if row is None:
            raise RemoteError("remote_closeout_baseline_missing")
        previous = RemotePlan.model_validate_json(row["payload"])
        plan = previous.plan
        if (
            previous.operation_id != row["id"]
            or previous.plan_digest != row["digest"]
            or plan.binding != binding
            or plan.release_id != baseline.release_id
            or plan.configuration.configuration.config_revision_id != baseline.config_revision_id
        ):
            raise RemoteError("remote_original_operation_binding_invalid")
        state = self.observe(previous)
        if state.environment_revision == plan.expected_state.environment_revision + 1:
            state = state.model_copy(update={"environment_revision": baseline.environment_revision})
        if state != baseline and not state.unregistered_resources:
            state = state.model_copy(update={"unregistered_resources": ("retained-state-drift",)})
        return previous, state

    def observe_binding(self, binding):
        self.evidence.containers.clear()
        self.evidence.secrets.pop(binding.binding_id, None)
        self.observed_deployment = None
        if self.loopback:
            self.loopback.published.pop(binding.binding_id, None)
        row = self.ledger.db.execute(
            "SELECT id,status,payload FROM operations WHERE binding=? "
            "ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,),
        ).fetchone()
        if self.loopback and (
            row is None or (row["status"] == "active" and self.ledger.step(row["id"], "service_update"))
        ):
            self.loopback.close(binding.binding_id)
        if row is not None:
            deployment = RemotePlan.model_validate_json(row["payload"])
            if deployment.plan.binding != binding or deployment.operation_id != row["id"]:
                raise RemoteError("remote_original_operation_binding_invalid")
            recovered = emergency_ledger.is_recovered(self.ledger, row["id"])
            if row["status"] == "closed_retained" and not recovered:
                baseline = self.ledger.db.execute(
                    "SELECT value FROM environments WHERE binding=?", (binding.binding_id,),
                ).fetchone()
                if baseline is None:
                    raise RemoteError("remote_closeout_baseline_missing")
                retained = EnvironmentState.model_validate_json(baseline[0])
                if retained.release_id is None:
                    return retained
                deployment, state = self.observe_retained(binding, retained)
            elif self.ledger.db.execute("SELECT 1 FROM closeouts WHERE operation=?", (row["id"],)).fetchone():
                return deployment.plan.expected_state.model_copy(update={"unregistered_resources": ("unresolved-execution",)})
            else:
                state = emergency_ledger.observed_revision(self.ledger, deployment, self.observe(deployment))
            unresolved = self.ledger.db.execute(
                "SELECT 1 FROM steps WHERE operation=? AND status='unknown' LIMIT 1",
                (deployment.operation_id,),
            ).fetchone()
            init_roles = containers.init_services(deployment.plan)
            if self.loopback and row["status"] in {"succeeded", "closed_retained"}:
                states_ok = all(
                    service.state == ("completed" if role in init_roles else "running")
                    for role, service in state.services.items()
                )
                if (
                    not unresolved
                    and not state.unregistered_resources
                    and (
                        recovered
                        or row["status"] == "closed_retained"
                        or state.environment_revision == deployment.plan.expected_state.environment_revision + 1
                    )
                    and states_ok
                ):
                    try:
                        if binding.binding_id not in self.loopback.active_binding_ids():
                            self.resources.verify(deployment.plan.configuration.resources)
                        origins = self._entry_origins(deployment, state)
                        self.loopback.verify(self.docker, deployment, origins=origins)
                        self.observed_deployment = deployment
                        return state
                    except RemoteError:
                        state = state.model_copy(update={"unregistered_resources": ("entry-unreachable",)})
                self.loopback.close(binding.binding_id)
            if unresolved:
                state = state.model_copy(update={"unregistered_resources": (*state.unregistered_resources, "unresolved-execution")})
            return state
        from urllib.parse import quote

        filters = quote(json.dumps({"label": ["cloudhelm.namespace=" + binding.namespace]}))
        containers_present = self.docker.api("GET", "/containers/json?all=1&filters=" + filters)
        volumes = self.docker.api("GET", "/volumes").get("Volumes") or []
        networks = self.docker.api("GET", "/networks")
        unknown = bool(containers_present or any(item["Name"].startswith(binding.namespace + "-") for item in (*volumes, *networks)))
        return EnvironmentState(
            environment_revision=0,
            unregistered_resources=("unregistered-runtime",) if unknown else (),
        )

    def _service_origin(self, deployment, state, role: str):
        service = state.services.get(role)
        if not service or not service.operation_id:
            raise RemoteError("remote_actual_state_drift")
        if service.operation_id == deployment.operation_id:
            return deployment
        source, _ = emergency_ledger.original(self.ledger, service.operation_id)
        if source.plan.binding != deployment.plan.binding:
            raise RemoteError("remote_actual_state_drift")
        return source

    def _entry_origins(self, deployment, state) -> dict[str, object]:
        origins: dict[str, object] = {}
        for role, _ in entry_endpoints(deployment.plan):
            if role not in origins:
                origins[role] = self._service_origin(deployment, state, role)
        return origins

    def _environment(self, deployment, role: str) -> dict[str, str]:
        result = dict(deployment.plan.normalized_spec.services[role].environment)
        for key, reference in tuple(result.items()):
            if reference.startswith("secret://"):
                try:
                    # 保留密钥原始字节与多行 PEM 空白，禁止 .strip() 破坏格式。
                    result[key] = self._read_secret_bytes(deployment, key, reference).decode("utf-8")
                except UnicodeDecodeError:
                    raise RemoteError("remote_secret_reference_unavailable") from None
        return result

    def _resolve_database_revision(self, deployment) -> str | None:
        op_dir = self.directory / deployment.operation_id
        receipt = migration.read_migration_receipt(op_dir, deployment)
        if receipt is not None and receipt.get("status") == "succeeded":
            return receipt.get("database_revision")
        migrate = deployment.plan.step_inputs.get("database_migrate") or {}
        if migrate.get("version_command") and self.has_managed_inputs(deployment):
            service_role = migrate.get("service") or migrate.get("migration_service")
            if service_role and service_role in deployment.plan.normalized_spec.services:
                try:
                    cfg_files, sec_files = self._service_file_inputs(deployment, service_role)
                    env = self._environment(deployment, service_role)
                    return migration.query_command_version(
                        self.docker,
                        self.resources,
                        deployment,
                        revision=self.revision or (deployment.plan.expected_state.environment_revision + 1),
                        environment=env,
                        mount_base_dir=self.directory,
                        config_files=cfg_files,
                        secret_files=sec_files,
                        fallback_digests=getattr(self, "_fallback_digests", None),
                    )
                except RemoteError:
                    return None
        return None

    def _collect_secret_values(self, deployment) -> list[str]:
        values: list[str] = []
        refs = deployment.plan.configuration.configuration.secret_refs
        for slot, secret_ref in refs.items():
            try:
                raw = self._read_secret_bytes(deployment, slot, secret_ref).decode("utf-8")
            except (RemoteError, UnicodeDecodeError):
                continue
            if raw:
                values.append(raw)
        return values

    def observe(self, deployment):
        published: set[int] = set()
        self.evidence.set_secrets(deployment.plan.binding.binding_id, self._collect_secret_values(deployment))
        state = observations.observe(
            self.docker,
            self.ledger,
            deployment,
            self._environment,
            self.evidence.containers,
            published,
            database_revision_resolver=self._resolve_database_revision,
            fallback_digests=getattr(self, "_fallback_digests", None),
        )
        if self.loopback:
            self.loopback.published[deployment.plan.binding.binding_id] = published
        return state

    def execute(self, deployment, step, revision, *, grant_id=None):
        self.revision = revision
        self.last_state = None
        dispatch = {
            "artifact_prepare": lambda dep, st: self._artifacts(dep, st, grant_id=grant_id),
            "runtime_input_check": lambda dep, st: self._inputs(dep, st, grant_id=grant_id),
            "database_migrate": lambda dep, st: self._migrate(dep, st, grant_id=grant_id),
            "service_update": lambda dep, st: self._services(dep, st, grant_id=grant_id),
            "health_verify": self._health,
        }
        try:
            result = dispatch[step.step_id](deployment, step)
        except RemoteError as error:
            code = str(error)
            if (
                step.kind == "artifact_prepare"
                and getattr(deployment.plan, "registry_sources", ())
                and code in archives.REGISTRY_REJECTIONS
            ):
                result = {"status": "failed_known", "reason_code": code}
            elif step.kind == "database_migrate" and code == "remote_migration_command_failed":
                result = {"status": "failed_known", "reason_code": code}
            elif step.step_id == "service_update" and code == "remote_database_secret_rotation_failed":
                result = {"status": "failed_known", "reason_code": code}
            elif step.step_id == "service_update" and code == "remote_docker_request_unresolved":
                result = step_receipts.SERVICE_FAILURE
            elif step.step_id in {"service_update", "health_verify"} and code == "remote_health_failed":
                result = step_receipts.HEALTH_FAILURE
            else:
                raise
        if grant_id and step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            directory = private_directory(self.directory / deployment.operation_id)
            step_receipts.record_completed(directory, deployment, step, grant_id, result)
        return self._observed_result(deployment, step, result)

    def _query_migration(self, deployment, step) -> dict:
        if migration.is_migration_running(self.docker, deployment.plan):
            return {"status": "unknown"}
        receipt = migration.read_migration_receipt(self.directory / deployment.operation_id, deployment, step)
        if receipt is None:
            return {"status": "unknown"}
        if receipt["status"] == "failed_known":
            return {
                "status": "failed_known",
                "reason_code": receipt.get("reason_code") or "remote_migration_command_failed",
            }
        if receipt["status"] != "succeeded":
            return {"status": "unknown"}
        migrate = deployment.plan.step_inputs.get("database_migrate") or {}
        if migrate.get("version_command"):
            live_rev = self._resolve_database_revision(deployment)
            if live_rev != receipt.get("database_revision"):
                return {"status": "unknown"}
        return {
            "status": "succeeded",
            "database_operation_id": deployment.operation_id,
            "database_input_digest": step.input_digest,
            "database_postchecks": receipt.get("postchecks") or list(migration.POSTCHECKS),
            "database_revision": receipt.get("database_revision"),
        }

    def query(self, deployment, step):
        self.last_state = None
        if step.kind == "artifact_prepare":
            return archive_receipts.query_completed(self.docker, deployment, self.directory / deployment.operation_id)
        intent = self.ledger.step(deployment.operation_id, step.step_id)
        if intent is None or intent["digest"] != step.input_digest:
            return {"status": "unknown"}
        if step.kind == "database_migrate":
            db_role = containers.database_service(deployment.plan)
            if db_role is not None:
                database = "/" + deployment.plan.binding.namespace + "-" + db_role
                if not any(
                    database in item["Names"] and item["State"] == "running"
                    for item in containers.inventory(self.docker, deployment)
                ):
                    return {"status": "unknown"}
            outcome = self._query_migration(deployment, step)
        elif step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            outcome = step_receipts.query_completed(
                self.directory / deployment.operation_id, deployment, step, intent["grant_id"], now=self.utc_now(),
            )
            if outcome is None and step.step_id != "service_update":
                return {"status": "unknown"}
        else:
            return {"status": "unknown"}
        return self._observed_result(deployment, step, outcome)

    def _observed_result(self, deployment, step, outcome):
        plan = deployment.plan
        self.last_state = state = self.observe(deployment)
        if step.kind == "runtime_input_check":
            return outcome if state == plan.expected_state else {"status": "unknown"}
        if step.kind == "artifact_prepare":
            return outcome
        if state.unregistered_resources:
            return {"status": "unknown"}
        target = (plan.step_inputs.get("health_verify") or {}).get("database_revision")
        if step.kind == "database_migrate":
            if outcome["status"] == "failed_known":
                return outcome if state.database_revision == plan.expected_state.database_revision else {"status": "unknown"}
            expected_rev = target if target is not None else outcome.get("database_revision")
            return outcome if state.database_revision == expected_rev else {"status": "unknown"}
        if target is not None and state.database_revision != target:
            return {"status": "unknown"}
        if outcome and outcome["status"] != "succeeded":
            return outcome
        init_roles = containers.init_services(plan)
        states_ok = all(
            service.state == ("completed" if role in init_roles else "running")
            for role, service in state.services.items()
        )
        if (
            state.environment_revision == plan.expected_state.environment_revision + 1
            and state.release_id == plan.release_id
            and state.config_revision_id == plan.configuration.configuration.config_revision_id
            and set(state.services) == set(plan.normalized_spec.services)
            and states_ok
        ):
            return outcome or {"status": "succeeded"}
        if step.step_id == "service_update" and outcome is not None:
            return step_receipts.SERVICE_FAILURE
        return {"status": "unknown"}

    def previous_completion(self, deployment):
        binding = deployment.plan.binding
        row = self.ledger.db.execute(
            "SELECT id, digest, payload FROM operations WHERE binding=? AND status='succeeded' AND id!=? "
            "ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id, deployment.operation_id),
        ).fetchone()
        if row is not None:
            try:
                previous = RemotePlan.model_validate_json(row["payload"])
                if (
                    previous.operation_id == row["id"]
                    and previous.plan_digest == row["digest"]
                    and previous.plan.binding == binding
                ):
                    return archive_receipts.completion_record(previous)
            except (ValidationError, RemoteError):
                pass
        return None

    def _artifacts(self, deployment, step, *, grant_id=None):
        has_registry = bool(getattr(deployment.plan, "registry_sources", ()))
        self._ensure_bundle_inputs(deployment, grant_id, require_registry=has_registry)
        work_deadline = time.monotonic() + step.max_runtime_seconds
        directory = self.directory / deployment.operation_id
        try:
            facts = archives.prepare_bounded(
                self.channel,
                self.docker,
                deployment,
                directory,
                resources=self.resources,
                work_deadline=work_deadline,
                previous_completion=self.previous_completion(deployment),
                registry_credentials=self._registry_credentials.get(deployment.operation_id, {}),
            )
        finally:
            # 镜像准备完成后立即清除内存中的 Registry 凭据。
            self._registry_credentials.pop(deployment.operation_id, None)
        return {"status": "succeeded", "archives": facts}

    def _check_database_inputs(self, deployment, *, running=False):
        plan = deployment.plan
        health = plan.step_inputs.get("health_verify") or {}
        migrate = plan.step_inputs.get("database_migrate") or {}
        update = plan.step_inputs["service_update"]
        database = containers.database_service(plan)
        migration_service = migrate.get("service") or migrate.get("migration_service") or health.get("migration_service")
        if migration_service and migration_service in plan.normalized_spec.services:
            service_env = self._environment(deployment, migration_service)
            if "DATABASE_URL" in service_env:
                _application_url(service_env["DATABASE_URL"])
        if database is None:
            return None

        refs = plan.configuration.configuration.secret_refs
        if (
            "POSTGRES_PASSWORD" in refs
            and "DATABASE_URL" in refs
            and refs["POSTGRES_PASSWORD"] == refs["DATABASE_URL"]
        ):
            raise RemoteError("remote_database_secret_scope_invalid")

        owner = self._environment(deployment, database)
        allow_db_restart = bool(update.get("allow_database_restart") or getattr(plan, "allow_database_restart", False))
        downtime = set(update.get("downtime_services") or ())

        if running or database in plan.expected_state.services:
            actual = self.docker.inspect(plan.binding.namespace + "-" + database)
            previous = plan.expected_state.services.get(database)
            operation = previous.operation_id if previous else deployment.operation_id
            expected_image = (
                previous.loaded_image_id
                if (previous is not None and allow_db_restart and database in downtime)
                else update["expected_loaded_image_ids"][database]
            )
            if actual["Config"]["Labels"].get("cloudhelm.operation") != operation or actual["Image"] != expected_image:
                raise RemoteError("remote_actual_state_drift")
            containers.check_database_mount(self.docker, plan, actual)
            environment = dict(value.split("=", 1) for value in actual["Config"].get("Env", ()) if "=" in value)
            if any(environment.get(key) != value for key, value in owner.items()):
                if not allow_db_restart:
                    raise RemoteError("remote_database_secret_rotation_requires_plan")
        return owner

    def _rotate_database_credentials(self, deployment, database: str) -> None:
        """维护窗口内同步已知数据库容器的角色密码，避免仅更新环境变量导致持久化库密码失配。"""
        plan = deployment.plan
        name = plan.binding.namespace + "-" + database
        try:
            actual = self.docker.inspect(name)
        except RemoteError:
            return
        if not actual.get("State", {}).get("Running"):
            return
        current_env = dict(value.split("=", 1) for value in (actual["Config"].get("Env") or ()) if "=" in value)
        desired_env = self._environment(deployment, database)

        # PostgreSQL 角色密码同步（含 superuser 与依赖服务 DATABASE_URL 中的应用角色）
        if "POSTGRES_PASSWORD" in desired_env or "POSTGRES_USER" in desired_env:
            pg_user = current_env.get("POSTGRES_USER") or desired_env.get("POSTGRES_USER") or "postgres"
            pg_db = current_env.get("POSTGRES_DB") or desired_env.get("POSTGRES_DB") or pg_user
            statements: list[str] = []
            new_owner_pw = desired_env.get("POSTGRES_PASSWORD")
            if new_owner_pw and new_owner_pw != current_env.get("POSTGRES_PASSWORD"):
                target_user = desired_env.get("POSTGRES_USER") or pg_user
                statements.append(
                    sql.SQL("ALTER ROLE {} WITH PASSWORD {};")
                    .format(sql.Identifier(target_user), sql.Literal(new_owner_pw))
                    .as_string()
                )
            for role, spec in plan.normalized_spec.services.items():
                if role == database:
                    continue
                svc_env = self._environment(deployment, role)
                db_url_text = svc_env.get("DATABASE_URL")
                if not db_url_text:
                    continue
                try:
                    url = _application_url(db_url_text)
                except RemoteError:
                    continue
                if url.host == database and url.username and url.password:
                    statements.append(
                        sql.SQL(
                            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {user_lit}) THEN "
                            "EXECUTE format('ALTER ROLE %I WITH PASSWORD %L', {user_lit}, {pw_lit}); "
                            "END IF; END $$;"
                        )
                        .format(user_lit=sql.Literal(url.username), pw_lit=sql.Literal(url.password))
                        .as_string()
                    )
            if statements:
                script = ("\n".join(statements) + "\n").encode("utf-8")
                try:
                    self.docker.command(
                        "exec", "-i", name, "psql", "-X", "-v", "ON_ERROR_STOP=1",
                        "-U", pg_user, "-d", pg_db, "-f", "-",
                        input_bytes=script, timeout=30,
                    )
                except RemoteError:
                    old_pw = current_env.get("POSTGRES_PASSWORD") or ""
                    stdin_payload = (old_pw + "\n").encode("utf-8") + script
                    try:
                        self.docker.command(
                            "exec", "-i", name, "sh", "-c",
                            'IFS= read -r PGPASSWORD; export PGPASSWORD; exec psql -X -v ON_ERROR_STOP=1 -U "$1" -d "$2" -f -',
                            "sh", pg_user, pg_db,
                            input_bytes=stdin_payload, timeout=30,
                        )
                    except RemoteError:
                        raise RemoteError("remote_database_secret_rotation_failed") from None
            return

        # MySQL / MariaDB 密码同步
        root_key = "MYSQL_ROOT_PASSWORD" if "MYSQL_ROOT_PASSWORD" in desired_env else (
            "MARIADB_ROOT_PASSWORD" if "MARIADB_ROOT_PASSWORD" in desired_env else None
        )
        user_pw_key = "MYSQL_PASSWORD" if "MYSQL_PASSWORD" in desired_env else (
            "MARIADB_PASSWORD" if "MARIADB_PASSWORD" in desired_env else None
        )
        if root_key or user_pw_key:
            sql_lines: list[str] = []
            if root_key and desired_env.get(root_key) and desired_env[root_key] != current_env.get(root_key):
                new_root = _sql_single_quote(desired_env[root_key])
                sql_lines.append(f"ALTER USER 'root'@'localhost' IDENTIFIED BY {new_root};")
                sql_lines.append(f"ALTER USER IF EXISTS 'root'@'%' IDENTIFIED BY {new_root};")
            app_user = desired_env.get("MYSQL_USER") or desired_env.get("MARIADB_USER")
            if app_user and user_pw_key and desired_env.get(user_pw_key) and desired_env[user_pw_key] != current_env.get(user_pw_key):
                new_pw = _sql_single_quote(desired_env[user_pw_key])
                user_lit = _sql_single_quote(app_user)
                sql_lines.append(f"ALTER USER IF EXISTS {user_lit}@'%' IDENTIFIED BY {new_pw};")
            if sql_lines:
                sql_lines.append("FLUSH PRIVILEGES;")
                old_root = current_env.get(root_key or "MYSQL_ROOT_PASSWORD") or ""
                stdin_payload = (old_root + "\n" + "\n".join(sql_lines) + "\n").encode("utf-8")
                try:
                    self.docker.command(
                        "exec", "-i", name, "sh", "-c",
                        'IFS= read -r MYSQL_PWD; export MYSQL_PWD; bin=$(command -v mariadb || command -v mysql); exec "$bin" -u root --protocol=socket',
                        input_bytes=stdin_payload, timeout=30,
                    )
                except RemoteError:
                    raise RemoteError("remote_database_secret_rotation_failed") from None

    def _inputs(self, deployment, step, *, grant_id=None):
        self._ensure_bundle_inputs(deployment, grant_id)
        if not self.has_managed_inputs(deployment):
            raise RemoteError("remote_secret_reference_unavailable")
        if self.loopback:
            self.loopback.require_available(deployment.plan)
        update = deployment.plan.step_inputs["service_update"]
        roles = update.get("order") or list(deployment.plan.normalized_spec.services)
        containers.verify_images(self.docker, update, roles, local_tags=archive_receipts.local_tags(deployment))
        self._check_database_inputs(deployment)
        return {"status": "succeeded", "configuration_digest": delivery_digest(deployment.plan.configuration)}

    def _migrate(self, deployment, step, *, grant_id=None):
        self._ensure_bundle_inputs(deployment, grant_id)
        self.check_local_gate()
        plan = deployment.plan
        containers.prepare_storage(self.docker, deployment, self.revision, self.resources.authorize_network)
        database = containers.database_service(plan)
        if database is not None:
            name = plan.binding.namespace + "-" + database
            if database not in plan.expected_state.services:
                cfg_files, sec_files = self._service_file_inputs(deployment, database)
                containers.create_service(
                    self.docker, self.resources, deployment, database,
                    self._environment(deployment, database), self.revision,
                    mount_base_dir=self.directory, config_files=cfg_files, secret_files=sec_files,
                    fallback_digests=getattr(self, "_fallback_digests", None),
                )
            db_spec = plan.normalized_spec.services[database]
            condition = "service_healthy" if (db_spec.healthcheck and not db_spec.healthcheck.disable) else "service_started"
            containers.wait_ready(
                self.docker, name, condition=condition,
                deadline=time.monotonic() + 60, failure="remote_database_readiness_unresolved",
            )
            self._check_database_inputs(deployment, running=True)
        migrate = plan.step_inputs["database_migrate"]
        service_role = migrate.get("service") or migrate.get("migration_service")
        if not service_role or service_role not in plan.normalized_spec.services:
            raise RemoteError("remote_migration_command_failed")
        cfg_files, sec_files = self._service_file_inputs(deployment, service_role)
        receipt_dir = private_directory(self.directory / deployment.operation_id)
        return migration.execute_command_migration(
            self.docker,
            self.resources,
            deployment,
            step,
            revision=self.revision,
            environment=self._environment(deployment, service_role),
            mount_base_dir=self.directory,
            config_files=cfg_files,
            secret_files=sec_files,
            fallback_digests=getattr(self, "_fallback_digests", None),
            receipt_dir=receipt_dir,
        )

    def _services(self, deployment, step, *, grant_id=None):
        self._ensure_bundle_inputs(deployment, grant_id)
        plan = deployment.plan
        if not self.has_managed_inputs(deployment):
            raise RemoteError("remote_secret_reference_unavailable")
        update = plan.step_inputs["service_update"]
        order = list(update.get("order") or plan.normalized_spec.services)
        downtime = set(update.get("downtime_services") if "downtime_services" in update else order)
        restart = [name for name in order if name in downtime]
        init_roles = containers.init_services(plan)
        allow_db_restart = bool(update.get("allow_database_restart") or getattr(plan, "allow_database_restart", False))
        if self.loopback:
            self.loopback.require_available(plan)
        if containers.database_service(plan) is None or step.kind == "approved_compensation":
            containers.verify_images(self.docker, update, restart, local_tags=archive_receipts.local_tags(deployment))
        self.check_local_gate()
        containers.prepare_storage(self.docker, deployment, self.revision, self.resources.authorize_network)

        database = containers.database_service(plan)
        if allow_db_restart and database is not None:
            self._rotate_database_credentials(deployment, database)

        for role in restart:
            self._wait_dependencies(deployment, role, replaced=False)
        entry_roles = {role for role, _ in entry_endpoints(plan)}
        if self.loopback and entry_roles.intersection(restart):
            self.loopback.close(plan.binding.binding_id)
        for role in reversed(restart):
            self.check_local_gate()
            name = plan.binding.namespace + "-" + role
            if any("/" + name in item["Names"] for item in containers.inventory(self.docker, deployment)):
                timeout = containers.parse_duration_seconds(
                    plan.normalized_spec.services[role].stop_grace_period, default=20,
                )
                self.docker.api("POST", f"/containers/{name}/stop?t={timeout}", expected=(204, 304))
                self.docker.api("DELETE", "/containers/" + name)
        for role in restart:
            self._wait_dependencies(deployment, role, replaced=True)
            self.check_local_gate()
            cfg_files, sec_files = self._service_file_inputs(deployment, role)
            containers.create_service(
                self.docker, self.resources, deployment, role,
                self._environment(deployment, role), self.revision,
                mount_base_dir=self.directory, config_files=cfg_files, secret_files=sec_files,
                fallback_digests=getattr(self, "_fallback_digests", None),
            )
            if role in init_roles:
                containers.wait_ready(
                    self.docker, plan.binding.namespace + "-" + role,
                    condition="service_completed_successfully", deadline=time.monotonic() + 120,
                )
            elif role == database:
                db_spec = plan.normalized_spec.services[database]
                db_cond = "service_healthy" if (db_spec.healthcheck and not db_spec.healthcheck.disable) else "service_started"
                containers.wait_ready(
                    self.docker, plan.binding.namespace + "-" + database,
                    condition=db_cond, deadline=time.monotonic() + 120,
                    failure="remote_database_readiness_unresolved",
                )
        return {"status": "succeeded"}

    def _wait_dependencies(self, deployment, role: str, *, replaced: bool):
        plan = deployment.plan
        update = plan.step_inputs["service_update"]
        downtime = set(update.get("downtime_services") if "downtime_services" in update else plan.normalized_spec.services)
        for name, dependency in (plan.normalized_spec.services[role].depends_on or {}).items():
            if (name in downtime) != replaced:
                continue
            containers.wait_ready(
                self.docker, plan.binding.namespace + "-" + name,
                condition=dependency.condition, deadline=time.monotonic() + 120,
            )

    def _health(self, deployment, step):
        startup_deadline = time.monotonic() + 60
        while True:
            try:
                self._probe(deployment)
                break
            except RemoteError as error:
                if (
                    str(error) in {"remote_network_ownership_conflict", "remote_actual_state_drift"}
                    or time.monotonic() >= startup_deadline
                ):
                    raise
                time.sleep(1)
        window = deployment.plan.step_inputs["health_verify"]["window_seconds"]
        started, deadline, samples = self.utc_now(), time.monotonic() + window, 0
        restart_baseline: dict[str, int] = {}
        while True:
            self._probe(deployment, restart_baseline=restart_baseline)
            samples += 1
            if time.monotonic() >= deadline:
                break
            time.sleep(2)
        return {
            "status": "succeeded",
            "health_started_at": started.isoformat(),
            "health_finished_at": self.utc_now().isoformat(),
            "health_samples": samples,
        }

    def _run_http_probe(self, host: str, port: int, host_header: str, path: str,
                        status_min: int, status_max: int, timeout: float) -> None:
        try:
            with closing(HTTPConnection(host, port, timeout=timeout)) as conn:
                conn.request("GET", path, headers={"Host": host_header, "Connection": "close"})
                resp = conn.getresponse()
                status = resp.status
                resp.read(65_536)
        except TimeoutError:
            raise ProbeFailure("timeout") from None
        except HTTPException:
            raise ProbeFailure("invalid_response") from None
        except OSError:
            raise ProbeFailure("unreachable") from None
        if not (status_min <= status <= status_max):
            raise ProbeFailure("http_status", status)

    def _probe(self, deployment, *, deadline: float | None = None, restart_baseline: dict[str, int] | None = None):
        plan = deployment.plan
        namespace = plan.binding.namespace
        health = plan.step_inputs["health_verify"]
        init_roles = containers.init_services(plan)
        inspected: dict[str, dict] = {}

        for service in health["required_services"]:
            actual = self.docker.inspect(namespace + "-" + service)
            inspected[service] = actual
            state = actual.get("State") or {}
            if service in init_roles:
                if state.get("Status") != "exited" or state.get("ExitCode") != 0:
                    raise RemoteError("remote_health_failed")
                continue
            if not state.get("Running") or state.get("OOMKilled"):
                raise RemoteError("remote_health_failed")
            if restart_baseline is not None:
                restarts = int(actual.get("RestartCount", 0))
                if service in restart_baseline:
                    if restarts > restart_baseline[service]:
                        raise RemoteError("remote_health_failed")
                else:
                    restart_baseline[service] = restarts

        # 维护所有已暴露端口的本地回环转发器（支持 0/1/多端口与多环境并存）。
        exposed_map: dict[tuple[str, int], tuple[str, int]] = {}
        for role, port in entry_endpoints(plan):
            exposed_map[(role, port.target)] = (port.host_ip, port.published)
        for ep in (health.get("entry_endpoints") or ()):
            exposed_map[(ep["service"], int(ep["target_port"]))] = (ep.get("host_ip", "127.0.0.1"), int(ep["published_port"]))

        if self.loopback:
            update = plan.step_inputs["service_update"]
            downtime = set(update.get("downtime_services") if "downtime_services" in update else plan.normalized_spec.services)
            origins = {}
            for role, _ in entry_endpoints(plan):
                if role in downtime:
                    origins[role] = deployment
                else:
                    origins[role] = self._service_origin(deployment, plan.expected_state, role)
            self.loopback.verify(self.docker, deployment, origins=origins, deadline=deadline)

        probes = list(health.get("probes") or ())
        for probe in probes:
            service = probe["service"]
            kind = probe["kind"]
            timeout = float(probe.get("timeout_seconds") or 5)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProbeFailure("timeout")
                timeout = min(timeout, remaining)
            actual = inspected.get(service) or self.docker.inspect(namespace + "-" + service)
            if kind == "http":
                port = int(probe["port"])
                path = probe.get("path") or "/"
                status_min = int(probe.get("status_min", 200))
                status_max = int(probe.get("status_max", 399))
                if self.loopback and (service, port) in exposed_map:
                    host, target_port = exposed_map[(service, port)]
                    self._run_http_probe(host, target_port, f"{host}:{target_port}", path, status_min, status_max, timeout)
                else:
                    ip = container_ip(self.docker, plan, service, actual)
                    self._run_http_probe(ip, port, f"{service}:{port}", path, status_min, status_max, timeout)
            elif kind == "tcp":
                port = int(probe["port"])
                ip = container_ip(self.docker, plan, service, actual)
                try:
                    with socket.create_connection((ip, port), timeout=timeout):
                        pass
                except TimeoutError:
                    raise ProbeFailure("timeout") from None
                except OSError:
                    raise ProbeFailure("unreachable") from None
            elif kind == "exec":
                cmd = probe.get("command")
                if not cmd:
                    raise RemoteError("remote_health_failed")
                try:
                    self.docker.command("exec", namespace + "-" + service, *cmd, timeout=max(1, int(timeout)))
                except RemoteError:
                    raise RemoteError("remote_health_failed") from None
            elif kind == "process":
                state = actual.get("State") or {}
                if not state.get("Running") or state.get("OOMKilled"):
                    raise RemoteError("remote_health_failed")
                if restart_baseline is not None:
                    restarts = int(actual.get("RestartCount", 0))
                    if service in restart_baseline:
                        if restarts > restart_baseline[service]:
                            raise RemoteError("remote_health_failed")
                    else:
                        restart_baseline[service] = restarts
            else:
                raise RemoteError("remote_health_failed")
