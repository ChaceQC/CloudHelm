"""按批准的发布规格和步骤执行，凭步级许可拉取托管密钥、配置文件与 Registry 凭据。"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from pydantic import ValidationError

from modules.common.errors import TaskBoundaryError
from modules.compose.compose import ComposeParseError, bind_environment_config
from modules.compose.step_planning import plan_steps
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.nodes.remote_channel import RemotePlan
from . import (
    archive_receipts,
    archives,
    containers,
    database_prepare,
    emergency_ledger,
    health_probes,
    managed_inputs,
    migration,
    observations,
    service_lifecycle,
    step_receipts,
    worker_drain,
)
from .evidence import Collector
from .ledger import RemoteError, private_directory
from .loopback import entry_endpoints

_EXACT_SECRET_VAR_RE = re.compile(r"^\$\{([A-Z][A-Z0-9_]{0,63})\}$")
_application_url = service_lifecycle.application_url
_managed_key = managed_inputs.managed_key
_atomic_write_0400 = managed_inputs.atomic_write_0400
_read_verified = managed_inputs.read_verified
_fsync_dir = managed_inputs.fsync_dir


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
        return self.managed_secrets_dir / managed_inputs.managed_key(secret_ref, digest)

    def _config_file_path(self, file_version_id: str, digest: str) -> Path:
        return self.managed_configs_dir / managed_inputs.managed_key(file_version_id, digest)

    def store_managed_secret(self, secret_ref: str, digest: str, data: bytes) -> None:
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest or len(data) > managed_inputs.MAX_MANAGED_BYTES:
            raise RemoteError("remote_secret_reference_unavailable")
        managed_inputs.atomic_write_0400(self._secret_path(secret_ref, digest), data)

    def store_managed_config_file(self, file_version_id: str, digest: str, data: bytes) -> None:
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest or len(data) > 65_536:
            raise RemoteError("remote_config_file_unavailable")
        managed_inputs.atomic_write_0400(self._config_file_path(file_version_id, digest), data)

    def has_managed_inputs(self, deployment, *, services: Iterable[str] | None = None) -> bool:
        return managed_inputs.has_managed_inputs(self, deployment, services=services)

    def _needed_registry_credential_ids(self, deployment) -> set[str]:
        return {
            src.credential_id
            for src in getattr(deployment.plan, "registry_sources", ())
            if src.credential_id is not None
        }

    def _ensure_bundle_inputs(
        self,
        deployment,
        grant_id: str | None,
        *,
        services: tuple[str, ...] | None = None,
        require_registry: bool = False,
    ) -> None:
        managed_inputs.ensure_bundle_inputs(
            self, deployment, grant_id, services=services, require_registry=require_registry,
        )

    def _read_secret_bytes(self, deployment, slot: str, secret_ref: str) -> bytes:
        digest = deployment.plan.configuration.secret_digests.get(slot)
        if not digest:
            raise RemoteError("remote_secret_reference_unavailable")
        return managed_inputs.read_verified(self._secret_path(secret_ref, digest), digest)

    def _service_file_inputs(self, deployment, role: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
        return managed_inputs.service_file_inputs(self, deployment, role)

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
                    getattr(plan, "rollback_skip_migrations", False)
                    or (plan.step_inputs.get("service_update") or {}).get("rollback_skip_migrations", False)
                )
            if "rotated_secret_slots" in sig.parameters:
                prep_slots = (plan.step_inputs.get("database_prepare") or {}).get("rotated_secret_slots")
                if prep_slots is not None:
                    kwargs["rotated_secret_slots"] = list(prep_slots)
                elif (upd_slots := (plan.step_inputs.get("service_update") or {}).get("rotated_secret_slots")) is not None:
                    kwargs["rotated_secret_slots"] = list(upd_slots)
            steps, inputs = plan_steps(
                deployment.manifest, plan.binding, plan.configuration, expected, plan.expected_state, plan, **kwargs,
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

    def _observe_empty_binding(self, binding) -> EnvironmentState:
        filters = quote(json.dumps({"label": ["cloudhelm.namespace=" + binding.namespace]}))
        containers_present = self.docker.api("GET", "/containers/json?all=1&filters=" + filters)
        volumes = self.docker.api("GET", "/volumes").get("Volumes") or []
        networks = self.docker.api("GET", "/networks")
        unknown = bool(containers_present or any(item["Name"].startswith(binding.namespace + "-") for item in (*volumes, *networks)))
        return EnvironmentState(
            environment_revision=0,
            unregistered_resources=("unregistered-runtime",) if unknown else (),
        )

    def _verify_binding_loopback(self, binding, deployment, state, *, row_status: str, recovered: bool, unresolved: bool) -> EnvironmentState | None:
        init_roles = containers.init_services(deployment.plan)
        states_ok = all(
            service.state == ("completed" if role in init_roles else "running")
            for role, service in state.services.items()
        )
        if (
            not unresolved
            and not state.unregistered_resources
            and (recovered or row_status == "closed_retained" or state.environment_revision == deployment.plan.expected_state.environment_revision + 1)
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
        return state

    def observe_binding(self, binding):
        self.evidence.containers.clear()
        self.evidence.secrets.pop(binding.binding_id, None)
        self.observed_deployment = None
        if self.loopback:
            self.loopback.published.pop(binding.binding_id, None)
        row = self.ledger.db.execute(
            "SELECT id,status,payload FROM operations WHERE binding=? ORDER BY rowid DESC LIMIT 1",
            (binding.binding_id,),
        ).fetchone()
        service_update_started = bool(row is not None and self.ledger.step(row["id"], "service_update") is not None)
        if self.loopback and (row is None or (row["status"] in {"active", "stopping"} and service_update_started)):
            self.loopback.close(binding.binding_id)
        if row is None:
            return self._observe_empty_binding(binding)

        deployment = RemotePlan.model_validate_json(row["payload"])
        if deployment.plan.binding != binding or deployment.operation_id != row["id"]:
            raise RemoteError("remote_original_operation_binding_invalid")
        recovered = emergency_ledger.is_recovered(self.ledger, row["id"])
        if row["status"] == "closed_retained" and not recovered:
            baseline = self.ledger.db.execute("SELECT value FROM environments WHERE binding=?", (binding.binding_id,)).fetchone()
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

        unresolved = bool(self.ledger.db.execute(
            "SELECT 1 FROM steps WHERE operation=? AND status='unknown' LIMIT 1", (deployment.operation_id,),
        ).fetchone())
        if row["status"] in {"active", "stopping"} and not service_update_started:
            prev_row = self.ledger.db.execute(
                "SELECT payload FROM operations WHERE binding=? AND status='succeeded' ORDER BY rowid DESC LIMIT 1",
                (binding.binding_id,),
            ).fetchone()
            if prev_row is not None:
                try:
                    self.observed_deployment = RemotePlan.model_validate_json(prev_row["payload"])
                except ValueError:
                    pass
        elif self.loopback and row["status"] in {"succeeded", "closed_retained"}:
            state = self._verify_binding_loopback(
                binding, deployment, state, row_status=row["status"], recovered=recovered, unresolved=unresolved,
            )
            if self.observed_deployment is deployment:
                return state
        if unresolved:
            state = state.model_copy(update={"unregistered_resources": (*state.unregistered_resources, "unresolved-execution")})
        return state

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

    @staticmethod
    def _service_env_secret_slots(deployment, role: str) -> dict[str, str]:
        """从发布声明解析该服务各环境变量与密钥槽位的精确映射。"""
        runtime = getattr(deployment.manifest, "runtime", None)
        if runtime is None or (service := runtime.services.get(role)) is None:
            return {}
        contract = runtime.secret_reference_contract
        mapping: dict[str, str] = {}
        for env_key, raw_value in service.environment.items():
            if (match := _EXACT_SECRET_VAR_RE.fullmatch(raw_value)) is None:
                continue
            slot_name = match.group(1)
            slot = contract.get(slot_name)
            if slot is not None and slot.kind == "env" and role in slot.services:
                mapping[env_key] = slot_name
        return mapping

    def _environment(self, deployment, role: str) -> dict[str, str]:
        result = dict(deployment.plan.normalized_spec.services[role].environment)
        secret_refs = deployment.plan.configuration.configuration.secret_refs
        for env_key, slot_name in self._service_env_secret_slots(deployment, role).items():
            expected_ref = secret_refs.get(slot_name)
            if not expected_ref or result.get(env_key) != expected_ref:
                raise RemoteError("remote_secret_reference_unavailable")
            try:
                result[env_key] = self._read_secret_bytes(deployment, slot_name, expected_ref).decode("utf-8")
            except UnicodeDecodeError:
                raise RemoteError("remote_secret_reference_unavailable") from None
        return result

    def _resolve_database_revision(self, deployment, *, live_only: bool = False) -> str | None:
        migrate = deployment.plan.step_inputs.get("database_migrate") or {}
        service_role = migrate.get("service") or migrate.get("migration_service")
        if service_role and service_role in deployment.plan.normalized_spec.services and self.has_managed_inputs(
            deployment, services=(service_role,),
        ):
            try:
                cfg_files, sec_files = self._service_file_inputs(deployment, service_role)
                live_rev = migration.query_live_database_version(
                    self.docker, self.resources, deployment,
                    revision=self.revision or (deployment.plan.expected_state.environment_revision + 1),
                    environment=self._environment(deployment, service_role),
                    mount_base_dir=self.directory, config_files=cfg_files, secret_files=sec_files,
                    fallback_digests=getattr(self, "_fallback_digests", None),
                )
                if live_rev is not None:
                    return live_rev
            except RemoteError:
                pass
        if live_only:
            return None
        receipt = migration.read_migration_receipt(self.directory / deployment.operation_id, deployment)
        return receipt.get("database_revision") if (receipt is not None and receipt.get("status") == "succeeded") else None

    def _collect_secret_values(self, deployment) -> list[str]:
        values: list[str] = []
        for slot, secret_ref in deployment.plan.configuration.configuration.secret_refs.items():
            try:
                if raw := self._read_secret_bytes(deployment, slot, secret_ref).decode("utf-8"):
                    values.append(raw)
            except (RemoteError, UnicodeDecodeError):
                continue
        return values

    def observe(self, deployment):
        published: set[int] = set()
        self.evidence.set_secrets(deployment.plan.binding.binding_id, self._collect_secret_values(deployment))
        state = observations.observe(
            self.docker, self.ledger, deployment, self._environment, self.evidence.containers, published,
            database_revision_resolver=self._resolve_database_revision,
            mount_base_dir=self.directory, fallback_digests=getattr(self, "_fallback_digests", None),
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
            "database_prepare": lambda dep, st: self._database_prepare(dep, st, grant_id=grant_id),
            "database_migrate": lambda dep, st: self._migrate(dep, st, grant_id=grant_id),
            "service_update": lambda dep, st: self._services(dep, st, grant_id=grant_id),
            "health_verify": self._health,
        }
        try:
            result = dispatch[step.step_id](deployment, step)
        except RemoteError as error:
            result = self._translate_step_error(deployment, step, str(error))
        if grant_id and step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            directory = private_directory(self.directory / deployment.operation_id)
            step_receipts.record_completed(directory, deployment, step, grant_id, result)
        return self._observed_result(deployment, step, result)

    @staticmethod
    def _translate_step_error(deployment, step, code: str) -> dict:
        if step.kind == "artifact_prepare" and archives.known_rejection(deployment.plan, code):
            return {"status": "failed_known", "reason_code": code}
        if step.kind == "database_prepare" and code in {
            "database_prepare_failed", "database_credentials_unverified",
            "remote_database_secret_rotation_failed", "remote_database_secret_scope_invalid",
            "remote_secret_file_permissions_invalid", "remote_secret_mount_ownership_unverified",
            "remote_bundle_scope_invalid",
        }:
            return {"status": "failed_known", "reason_code": code}
        if step.kind == "database_migrate" and code in {
            "remote_migration_command_failed", "database_migration_version_mismatch",
        }:
            return {"status": "failed_known", "reason_code": code}
        if step.step_id == "service_update" and code in {
            "remote_database_secret_rotation_failed", "remote_secret_file_permissions_invalid",
            "remote_secret_mount_ownership_unverified", "remote_bundle_scope_invalid",
            "remote_worker_drain_timeout",
        }:
            return {"status": "failed_known", "reason_code": code}
        if step.step_id == "service_update" and code == "remote_docker_request_unresolved":
            return step_receipts.SERVICE_FAILURE
        if step.step_id in {"service_update", "health_verify"} and code == "remote_health_failed":
            return step_receipts.HEALTH_FAILURE
        raise RemoteError(code)

    def _query_database_prepare(self, deployment, step, *, grant_id: str | None = None) -> dict:
        return database_prepare.query(self, deployment, step, grant_id=grant_id)

    def _query_migration(self, deployment, step) -> dict:
        if migration.is_migration_running(self.docker, deployment.plan):
            return {"status": "unknown"}
        receipt = migration.read_migration_receipt(self.directory / deployment.operation_id, deployment, step)
        if receipt is None:
            return {"status": "unknown"}
        if receipt["status"] == "failed_known":
            return {"status": "failed_known", "reason_code": receipt.get("reason_code") or "remote_migration_command_failed"}
        if receipt["status"] != "succeeded":
            return {"status": "unknown"}
        live_rev = self._resolve_database_revision(deployment, live_only=True)
        if live_rev is None or live_rev != receipt.get("database_revision"):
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
        if step.kind == "database_prepare":
            outcome = self._query_database_prepare(deployment, step, grant_id=intent["grant_id"])
        elif step.kind == "database_migrate":
            db_role = containers.database_service(deployment.plan)
            if db_role is not None:
                database = "/" + deployment.plan.binding.namespace + "-" + db_role
                if not any(database in item["Names"] and item["State"] == "running" for item in containers.inventory(self.docker, deployment)):
                    return {"status": "unknown"}
            outcome = self._query_migration(deployment, step)
        elif step.step_id in {"runtime_input_check", "service_update", "health_verify"}:
            op_dir = self.directory / deployment.operation_id
            outcome = step_receipts.query_completed(op_dir, deployment, step, intent["grant_id"], now=self.utc_now())
            if outcome is None and step.step_id == "service_update":
                outcome = worker_drain.query_service_update_receipt(op_dir, deployment, step, intent["grant_id"])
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
        if step.kind == "database_prepare":
            if outcome["status"] == "failed_known":
                return outcome
            if outcome["status"] != "succeeded":
                return {"status": "unknown"}
            prep = plan.step_inputs["database_prepare"]
            observed_db = state.services.get(prep["database_service"])
            if observed_db is None or observed_db.state != "running":
                return {"status": "unknown"}
            if prep["mode"] == "rotate" and state.database_revision != plan.expected_state.database_revision:
                return {"status": "unknown"}
            return outcome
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
                if previous.operation_id == row["id"] and previous.plan_digest == row["digest"] and previous.plan.binding == binding:
                    return archive_receipts.completion_record(previous)
            except (ValidationError, RemoteError):
                pass
        return None

    def _artifacts(self, deployment, step, *, grant_id=None):
        has_registry = bool(self._needed_registry_credential_ids(deployment))
        self._ensure_bundle_inputs(deployment, grant_id, services=(), require_registry=has_registry)
        try:
            facts = archives.prepare_bounded(
                self.channel, self.docker, deployment, self.directory / deployment.operation_id,
                resources=self.resources, work_deadline=time.monotonic() + step.max_runtime_seconds,
                previous_completion=self.previous_completion(deployment),
                registry_credentials=self._registry_credentials.get(deployment.operation_id, {}),
            )
        finally:
            self._registry_credentials.pop(deployment.operation_id, None)
        return {"status": "succeeded", "archives": facts}

    def _preflight_references_and_mounts(self, deployment) -> None:
        service_lifecycle.preflight_references_and_mounts(self, deployment)

    def _check_database_container_only(self, deployment, *, running: bool = False) -> None:
        service_lifecycle.check_database_container_only(self, deployment, running=running)

    def _inputs(self, deployment, step, *, grant_id=None):
        self._preflight_references_and_mounts(deployment)
        if self.loopback:
            self.loopback.require_available(deployment.plan)
        update = deployment.plan.step_inputs["service_update"]
        roles = update.get("order") or list(deployment.plan.normalized_spec.services)
        containers.verify_images(self.docker, update, roles, local_tags=archive_receipts.local_tags(deployment))
        self._check_database_container_only(deployment)
        return {"status": "succeeded", "configuration_digest": delivery_digest(deployment.plan.configuration)}

    def _database_prepare(self, deployment, step, *, grant_id=None):
        return database_prepare.execute(self, deployment, step, grant_id=grant_id)

    def _migrate(self, deployment, step, *, grant_id=None):
        plan = deployment.plan
        migrate = plan.step_inputs["database_migrate"]
        service_role = migrate.get("service") or migrate.get("migration_service")
        if not service_role or service_role not in plan.normalized_spec.services:
            raise RemoteError("remote_migration_command_failed")
        database = containers.database_service(plan)
        need_init_db = (
            database is not None
            and database not in plan.expected_state.services
            and not any("/" + plan.binding.namespace + "-" + database in item["Names"] for item in containers.inventory(self.docker, deployment))
        )
        fetch_services = tuple(sorted({service_role, database})) if (need_init_db and database is not None) else (service_role,)
        self._ensure_bundle_inputs(deployment, grant_id, services=fetch_services)
        self.check_local_gate()
        containers.prepare_storage(self.docker, deployment, self.revision, self.resources.authorize_network)
        if database is not None:
            name = plan.binding.namespace + "-" + database
            if need_init_db:
                cfg_files, sec_files = self._service_file_inputs(deployment, database)
                containers.create_service(
                    self.docker, self.resources, deployment, database, self._environment(deployment, database), self.revision,
                    mount_base_dir=self.directory, config_files=cfg_files, secret_files=sec_files,
                    fallback_digests=getattr(self, "_fallback_digests", None),
                )
            db_spec = plan.normalized_spec.services[database]
            condition = "service_healthy" if (db_spec.healthcheck and not db_spec.healthcheck.disable) else "service_started"
            containers.wait_ready(self.docker, name, condition=condition, deadline=time.monotonic() + 60, failure="remote_database_readiness_unresolved")
            self._check_database_container_only(deployment, running=True)
        migration_env = self._environment(deployment, service_role)
        if "DATABASE_URL" in migration_env:
            _application_url(migration_env["DATABASE_URL"])
        cfg_files, sec_files = self._service_file_inputs(deployment, service_role)
        return migration.execute_command_migration(
            self.docker, self.resources, deployment, step, revision=self.revision, environment=migration_env,
            mount_base_dir=self.directory, config_files=cfg_files, secret_files=sec_files,
            fallback_digests=getattr(self, "_fallback_digests", None),
            receipt_dir=private_directory(self.directory / deployment.operation_id),
        )

    def _services(self, deployment, step, *, grant_id=None):
        return service_lifecycle.execute_service_update(self, deployment, step, grant_id=grant_id)

    def cleanup_unused_config_copies(self) -> dict[str, int]:
        return managed_inputs.cleanup_unused_config_copies(self)

    def _wait_dependencies(self, deployment, role: str, *, replaced: bool):
        service_lifecycle.wait_dependencies(self, deployment, role, replaced=replaced)

    def _health(self, deployment, step):
        return health_probes.run_health_window(self, deployment)

    def _run_http_probe(self, host: str, port: int, host_header: str, path: str, status_min: int, status_max: int, timeout: float) -> None:
        health_probes.run_http_probe(host, port, host_header, path, status_min, status_max, timeout)

    def _probe(self, deployment, *, deadline: float | None = None, restart_baseline: dict[str, int] | None = None):
        health_probes.probe_deployment(self, deployment, deadline=deadline, restart_baseline=restart_baseline)
