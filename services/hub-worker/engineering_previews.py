"""按持久化意图协调预览环境容器栈、参数/密钥内存注入与资源账本。"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import importlib
import json
import re
import secrets
from uuid import uuid4

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import and_, func, or_, select, update

from database.uow import UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.collaboration.command_support import lock_task_access
from modules.collaboration.guards import check_task_revisions, read_task, require_ordinary_progress
from modules.delivery.compose import ComposeParseError
from modules.delivery.compose_fields import validate_parameter_value
from modules.delivery.deployment_prepare import latest_binding_config
from modules.delivery.deployment_tables import environment_bindings
from modules.delivery.environment_secrets import _TAG_PREFIX, _read_delivery_master_key, _secret_aad
from modules.delivery.queries import build_view, read_build_intent
from modules.delivery.release_recipe import build_runtime
from modules.delivery.secret_tables import (
    environment_config_files, environment_secret_payloads, environment_secrets,
)
from modules.identity.actors import actor_for_command
from modules.integration.candidates import _read, _ref
from modules.integration.human_test_records import current_verification, read_session
from modules.secret_box import open_envelope
from modules.workspaces.development_queries import read_development_environment, read_development_operation_record
from modules.workspaces.development_tables import workspace_development_environment_operations as development_operations
from modules.workspaces.operations import current_engineering_input, read_workspace_row
from modules.workspaces.preview_access import _environment
from modules.workspaces.preview_access_tables import preview_environments
from modules.workspaces.preview_environment_tables import preview_environment_intents as intents
from modules.workspaces.preview_environments import PreviewEnvironmentApplication, _intent, save_environment
from modules.workspaces.preview_profiles import resolve_preview_profile
from modules.workflow.engineering_enqueuers import preview_environment_enqueuer
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION
from packages.contracts.p1.project_descriptor import ProjectPreviewResourceLimit
from packages.contracts.p1.resource_protocol import canonical_digest
from packages.contracts.p1.workspace_development_requests import DisposeWorkspaceDevelopmentRequest
from packages.contracts.p1.workspace_git import WorkspaceBinding
from packages.contracts.p2.previews import PreviewEnvironmentRecord, PreviewUpstream

_OPTIONAL_PREPARE_KEYS = ("binding_id", "parameters", "memory_mib")
_URL_SECRET_SUFFIXES = ("_URL", "_URI", "_DSN")


def _load(runtime, operation_id):
    with UnitOfWork(runtime.control_engine) as uow:
        intent = _intent(uow.connection, operation_id)
        record = _environment(uow.connection, intent["environment_id"])
        binding = uow.connection.execute(select(workflow_bindings).where(
            workflow_bindings.c.workflow_id == "engineering-" + operation_id)).mappings().one()
        payload = intent["request_json"]
        if intent["action"] == "prepare":
            keys = ("environment_id", "purpose", "candidate_id", "session_id", "prepare_operation_id",
                    "control_revision", "input_validity_revision")
            original = {key: payload[key] for key in keys}
            for opt_key in _OPTIONAL_PREPARE_KEYS:
                if opt_key in payload:
                    original[opt_key] = payload[opt_key]
        else:
            original = {}
        digest = "sha256:" + hashlib.sha256(json.dumps(original, sort_keys=True).encode("utf-8")).hexdigest()
        expected_operation = (record.environment_id if intent["action"] == "prepare" else "preview-stop-" +
                              hashlib.sha256(record.environment_id.encode()).hexdigest()[:32])
        if (intent["action"] not in {"prepare", "stop"} or binding["command_id"] != intent["command_id"]
                or operation_id != expected_operation or binding["advance_revision"] > record.revision
                or binding["business_kind"] != "workspace" or binding["business_id"] != record.environment_id
                or binding["workflow_name"] != "workspaces.preview.v1"
                or binding["process_type"] != "workspaces.preview.v1" or binding["queue_name"] != "engineering"
                or binding["request_digest"] != digest
                or (intent["action"] == "prepare" and (
                    original["environment_id"] != record.environment_id or original["purpose"] != record.purpose
                    or original["candidate_id"] != record.candidate_id
                    or original["session_id"] != record.human_test_session_id))):
            raise ValueError("preview_handoff_identity_mismatch")
        return dict(intent), record


def _candidate(runtime, record):
    with UnitOfWork(runtime.control_engine) as uow:
        task = read_task(uow.connection, record.task_id)
        candidate = _read(uow.connection, task, record.candidate_id)
        _, build = read_build_intent(uow.connection, candidate.build_operation_id)
        profile = resolve_preview_profile(uow.connection, candidate)
        return candidate, build_view(uow.connection, build), profile


def _gate(runtime, intent, record, *, starting=True):
    """每次产生新的容器或资源副作用前，重新校验当前任务状态与固定输入。"""
    with UnitOfWork(runtime.control_engine) as uow:
        actor = actor_for_command(uow, intent["command_id"])
        task, _ = lock_task_access(uow, actor, record.task_id, "operation.request" if starting else "resource.read")
        current = _environment(uow.connection, record.environment_id, lock=True)
        payload = _intent(uow.connection, intent["operation_id"])["request_json"]
        if task["state"] == "completed" and current.purpose == "human_test":
            check_task_revisions(task, expected_version=task["version"],
                expected_control_revision=payload["control_revision"],
                expected_input_validity_revision=payload["input_validity_revision"])
        else:
            task = require_ordinary_progress(uow.connection, record.task_id, expected_version=task["version"],
                expected_control_revision=payload["control_revision"],
                expected_input_validity_revision=payload["input_validity_revision"])
        now = uow.connection.scalar(select(func.clock_timestamp()))
        if (current.state not in ({"preparing"} if starting else {"preparing", "ready"})
                or current.revision != record.revision or now >= current.expires_at):
            raise ValueError("preview_preparation_no_longer_current")
        if current.purpose == "development":
            _, request, row, _, _ = read_development_operation_record(uow.connection, payload["prepare_operation_id"])
            if (row["task_id"] != current.task_id or row["workspace_id"] != current.workspace_id
                    or request.action != "prepare" or not request.preview):
                raise ValueError("preview_development_binding_changed")
            current_engineering_input(uow.connection, task, request.input_set_ref)
            return
        deadline = payload.get("resource_deadline")
        if deadline is not None and now >= datetime.fromisoformat(deadline) - timedelta(hours=6):
            raise ValueError("preview_preparation_deadline_exceeded")
        candidate = _read(uow.connection, task, current.candidate_id)
        if (_ref("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
                != current.candidate_ref or candidate.source_input_set_ref != current.input_set_ref
                or candidate.control_revision != task["control_revision"] and task["state"] != "completed"
                or candidate.input_validity_revision != task["input_validity_revision"]):
            raise ValueError("preview_candidate_not_current")
        current_engineering_input(uow.connection, task, candidate.source_input_set_ref)
        profile = resolve_preview_profile(uow.connection, candidate)
        if current.purpose == "human_test":
            session = read_session(uow.connection, current.human_test_session_id)
            if (session.state not in {"preparing", "awaiting_human", "testing"}
                    or session.round_id != session.session_id or current.test_round != 1
                    or session.candidate_id != candidate.candidate_id or session.candidate_ref != current.candidate_ref
                    or (session.test_config_ref, session.dataset_ref) != (profile.test_config_ref, profile.dataset_ref)):
                raise ValueError("preview_human_round_not_current")
            current_verification(uow.connection, task, session)


def _fallback_parameter_value(slot) -> str:
    if slot.kind == "enum" and slot.allowed_values:
        return slot.allowed_values[0]
    if slot.kind == "boolean":
        return "false"
    if slot.kind == "integer":
        low = slot.min_value if slot.min_value is not None else 1
        if slot.max_value is not None and low > slot.max_value:
            low = slot.max_value
        return str(low)
    if slot.kind == "url":
        scheme = slot.allowed_schemes[0] if slot.allowed_schemes else "http"
        return f"{scheme}://localhost"
    if slot.kind == "string" and slot.pattern is None:
        base = "preview"
        if slot.min_length is not None and len(base) < slot.min_length:
            base = base.ljust(slot.min_length, "0")
        if slot.max_length is not None:
            base = base[:slot.max_length]
        return base
    raise ValueError("preview_parameter_required")


def _synthesize_connection_url(slot_name: str, slot, release_spec, runtime_env: dict[str, dict[str, str]], definition) -> str:
    """无绑定环境时，按同栈已声明的数据库或缓存服务信息在内存合成一次性连接串。"""
    target_services = tuple(slot.services)
    target_set = set(target_services)
    candidates: list[str] = []
    for svc in target_services:
        service_spec = release_spec.services[svc]
        for dep in (service_spec.depends_on or ()):
            if dep not in candidates:
                candidates.append(dep)
    if definition.migration_config and definition.migration_config.database_service:
        db_svc = definition.migration_config.database_service
        if db_svc in candidates:
            candidates.remove(db_svc)
        candidates.insert(0, db_svc)
    for name in release_spec.services:
        if name not in target_set and name not in candidates:
            candidates.append(name)

    upper_name = slot_name.upper()
    wants_redis = "REDIS" in upper_name or "VALKEY" in upper_name
    wants_mysql = "MYSQL" in upper_name or "MARIADB" in upper_name

    for dep in candidates:
        dep_spec = release_spec.services[dep]
        dep_env = dict(dep_spec.environment) | runtime_env.get(dep, {})
        image_lower = dep_spec.image.lower()
        if wants_redis or "redis" in image_lower or "valkey" in image_lower:
            if wants_redis or ("REDIS" in upper_name or "CACHE" in upper_name):
                password = dep_env.get("REDIS_PASSWORD")
                auth = f":{password}@" if password else ""
                return f"redis://{auth}{dep}:6379/0"
            continue
        if any(key.startswith(("POSTGRES_", "PG")) for key in dep_env) or "postgres" in image_lower:
            if wants_mysql:
                continue
            user = dep_env.get("POSTGRES_USER") or "postgres"
            dbname = dep_env.get("POSTGRES_DB") or user
            password = dep_env.get("POSTGRES_PASSWORD") or secrets.token_hex(24)
            runtime_env.setdefault(dep, {})["POSTGRES_PASSWORD"] = password
            uses_psycopg = (
                definition.migration_config is not None
                and definition.migration_config.service in target_set
                and any("alembic" in part for part in definition.migration_config.command)
            )
            scheme = "postgresql+psycopg" if uses_psycopg else "postgresql"
            return f"{scheme}://{user}:{password}@{dep}:5432/{dbname}"
        if any(key.startswith(("MYSQL_", "MARIADB_")) for key in dep_env) or "mysql" in image_lower or "mariadb" in image_lower:
            user = dep_env.get("MYSQL_USER") or dep_env.get("MARIADB_USER") or "root"
            dbname = dep_env.get("MYSQL_DATABASE") or dep_env.get("MARIADB_DATABASE") or "app"
            password = (
                dep_env.get("MYSQL_PASSWORD")
                or dep_env.get("MARIADB_PASSWORD")
                or dep_env.get("MYSQL_ROOT_PASSWORD")
                or dep_env.get("MARIADB_ROOT_PASSWORD")
                or secrets.token_hex(24)
            )
            return f"mysql://{user}:{password}@{dep}:3306/{dbname}"
    return secrets.token_hex(24)


def _load_binding_records(runtime, project_id: str, binding_id: str, release_spec, *, materialize_secrets: bool) -> dict:
    """从数据库读取绑定环境的最新配置修订、活动密钥密文与配置文件记录。"""
    result = {
        "env_parameters": {},
        "bound_secret_rows": {},
        "bound_config_rows": {},
    }
    with UnitOfWork(runtime.control_engine) as uow:
        binding_row = uow.connection.execute(select(environment_bindings).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )).mappings().one_or_none()
        if binding_row is None:
            if materialize_secrets:
                raise ValueError("preview_environment_binding_not_found")
            return result
        env_cfg = latest_binding_config(uow.connection, project_id, binding_id, binding_row["config_revision_id"])
        env_secret_refs = dict(env_cfg.configuration.secret_refs) if env_cfg is not None else {}
        env_config_refs = dict(env_cfg.configuration.config_files) if env_cfg is not None else {}
        if env_cfg is not None:
            result["env_parameters"] = dict(env_cfg.configuration.parameters)
        if materialize_secrets and release_spec.secret_reference_contract:
            rows = uow.connection.execute(
                select(environment_secrets, environment_secret_payloads.c.ciphertext)
                .join(
                    environment_secret_payloads,
                    environment_secret_payloads.c.secret_version_id == environment_secrets.c.secret_version_id,
                )
                .where(
                    environment_secrets.c.project_id == project_id,
                    environment_secrets.c.binding_id == binding_id,
                    environment_secrets.c.revoked_at.is_(None),
                )
                .order_by(environment_secrets.c.name.asc(), environment_secrets.c.version.desc())
            ).mappings().all()
            by_ref = {row["secret_ref"]: dict(row) for row in rows}
            latest_by_name: dict[str, dict] = {}
            for row in rows:
                latest_by_name.setdefault(row["name"], dict(row))
            for slot_name, slot in release_spec.secret_reference_contract.items():
                ref = env_secret_refs.get(slot_name)
                chosen = by_ref.get(ref) if ref else latest_by_name.get(slot_name)
                if chosen is None or chosen["kind"] != slot.kind:
                    raise ValueError("preview_secret_reference_unavailable")
                result["bound_secret_rows"][slot_name] = chosen
        if release_spec.config_file_contract:
            cfg_rows = uow.connection.execute(
                select(environment_config_files)
                .where(
                    environment_config_files.c.project_id == project_id,
                    environment_config_files.c.binding_id == binding_id,
                )
                .order_by(environment_config_files.c.slot_name.asc(), environment_config_files.c.version.desc())
            ).mappings().all()
            by_id = {row["file_version_id"]: dict(row) for row in cfg_rows}
            latest_by_slot: dict[str, dict] = {}
            for row in cfg_rows:
                latest_by_slot.setdefault(row["slot_name"], dict(row))
            for slot_name, slot in release_spec.config_file_contract.items():
                ref = env_config_refs.get(slot_name)
                chosen = by_id.get(ref.file_version_id) if ref else latest_by_slot.get(slot_name)
                if chosen is not None and ref is not None and chosen["content_sha256"] != ref.content_sha256:
                    chosen = None
                if chosen is None:
                    if slot.required and materialize_secrets:
                        raise ValueError("preview_config_file_unavailable")
                    continue
                result["bound_config_rows"][slot_name] = chosen
    return result


def _resolve_parameter_env(
    release_spec,
    request_parameters: dict[str, str],
    descriptor_parameters: dict[str, str],
    env_parameters: dict[str, str],
    *,
    materialize_secrets: bool,
) -> dict[str, dict[str, str]]:
    """按请求 > 描述符 > 环境配置修订 > 契约默认值的优先级解析运行参数。"""
    runtime_env: dict[str, dict[str, str]] = {}
    if not release_spec.parameter_contract:
        return runtime_env

    def _fail_param(path: str, code: str) -> None:
        raise ComposeParseError(path, code)

    for name, slot in sorted(release_spec.parameter_contract.items()):
        if name in request_parameters:
            value = request_parameters[name]
        elif name in descriptor_parameters:
            value = descriptor_parameters[name]
        elif name in env_parameters:
            value = env_parameters[name]
        elif slot.default is not None:
            value = slot.default
        elif materialize_secrets:
            value = _fallback_parameter_value(slot)
        else:
            continue
        try:
            validate_parameter_value(slot, value, f"$.parameters.{name}", _fail_param)
        except ComposeParseError:
            if materialize_secrets:
                raise ValueError("preview_parameter_invalid") from None
            continue
        for svc in slot.services:
            runtime_env.setdefault(svc, {})[name] = value
    return runtime_env


def _resolve_secret_inputs(
    project_id: str,
    binding_id: str | None,
    release_spec,
    bound_secret_rows: dict[str, dict],
    runtime_env: dict[str, dict[str, str]],
    definition,
    *,
    materialize_secrets: bool,
) -> dict[str, list[dict]]:
    """解密绑定环境密钥或在无绑定时合成内存一次性预览占位值，绝不落盘。"""
    secret_files: dict[str, list[dict]] = {}
    if not materialize_secrets:
        for slot in release_spec.secret_reference_contract.values():
            if slot.kind == "file":
                for svc in slot.services:
                    secret_files.setdefault(svc, []).append({
                        "target": slot.target,
                        "content": None,
                        "mode": slot.mode,
                    })
        return secret_files

    if binding_id is not None:
        if bound_secret_rows:
            kek = _read_delivery_master_key()
            for slot_name, slot in sorted(release_spec.secret_reference_contract.items()):
                row = bound_secret_rows[slot_name]
                plaintext = open_envelope(
                    bytes(row["ciphertext"]),
                    kek=kek,
                    aad=_secret_aad(project_id, binding_id, row["name"], int(row["version"]), row["kind"]),
                    tag_prefix=_TAG_PREFIX,
                    failed_code="delivery_secret_decryption_failed",
                )
                if "sha256:" + hashlib.sha256(plaintext).hexdigest() != row["content_sha256"]:
                    raise ValueError("delivery_secret_decryption_failed")
                if slot.kind == "env":
                    decoded = plaintext.decode("utf-8")
                    for svc in slot.services:
                        runtime_env.setdefault(svc, {})[slot_name] = decoded
                else:
                    for svc in slot.services:
                        secret_files.setdefault(svc, []).append({
                            "target": slot.target,
                            "content": plaintext,
                            "mode": slot.mode,
                        })
        return secret_files

    deferred_urls: list[tuple[str, object]] = []
    for slot_name, slot in sorted(release_spec.secret_reference_contract.items()):
        if slot.kind == "file":
            content = (secrets.token_hex(24) + "\n").encode("utf-8")
            for svc in slot.services:
                secret_files.setdefault(svc, []).append({
                    "target": slot.target,
                    "content": content,
                    "mode": slot.mode,
                })
        elif slot_name.upper().endswith(_URL_SECRET_SUFFIXES):
            deferred_urls.append((slot_name, slot))
        else:
            token = secrets.token_hex(24)
            for svc in slot.services:
                runtime_env.setdefault(svc, {})[slot_name] = token
    for slot_name, slot in deferred_urls:
        url = _synthesize_connection_url(
            slot_name, slot, release_spec, runtime_env, definition,
        )
        for svc in slot.services:
            runtime_env.setdefault(svc, {})[slot_name] = url
    return secret_files


def _resolve_config_inputs(
    release_spec,
    binding_id: str | None,
    bound_config_rows: dict[str, dict],
    *,
    materialize_secrets: bool,
) -> dict[str, list[dict]]:
    """收集 Compose 内联 configs 与环境配置文件挂载项。"""
    config_files: dict[str, list[dict]] = {}
    inline_configs = release_spec.configs or {}
    for role, spec in release_spec.services.items():
        for mount in (spec.configs or ()):
            obj = inline_configs.get(mount.source)
            if obj is not None:
                config_files.setdefault(role, []).append({
                    "target": mount.target,
                    "content": obj.content_utf8.encode("utf-8"),
                    "mode": mount.mode,
                })
    for slot_name, slot in sorted(release_spec.config_file_contract.items()):
        if binding_id is not None:
            row = bound_config_rows.get(slot_name)
            if row is None:
                continue
            raw_bytes = row["content_utf8"].encode("utf-8")
            if "sha256:" + hashlib.sha256(raw_bytes).hexdigest() != row["content_sha256"]:
                raise ValueError("preview_config_file_unavailable")
            for svc in slot.services:
                config_files.setdefault(svc, []).append({
                    "target": slot.target,
                    "content": raw_bytes if materialize_secrets else None,
                    "mode": slot.mode,
                })
        elif slot.required:
            placeholder = b"{}\n" if slot.target.endswith(".json") else b""
            for svc in slot.services:
                config_files.setdefault(svc, []).append({
                    "target": slot.target,
                    "content": placeholder if materialize_secrets else None,
                    "mode": slot.mode,
                })
    return config_files


def _resolve_preview_inputs(runtime, record, intent, build, *, materialize_secrets: bool) -> dict:
    """在 Worker 事务内解析参数、内联配置与环境密钥/配置文件，明文仅停留内存。"""
    definition = build.record.fixed_inputs.definition
    release_spec = build_runtime(definition, build.content.artifacts)
    payload = intent["request_json"]
    binding_id = payload.get("binding_id") or definition.preview.env_binding_id
    request_parameters = dict(payload.get("parameters") or {})
    request_memory_mib = payload.get("memory_mib")
    descriptor_parameters = dict(definition.preview.parameters or {})

    resource_limits = dict(definition.preview.resources or {})
    default_limit = definition.preview.default_resources
    if request_memory_mib is not None:
        if type(request_memory_mib) is not int or not 64 <= request_memory_mib <= 4096:
            raise ValueError("preview_memory_limit_invalid")
        default_limit = (
            default_limit.model_copy(update={"memory_mib": request_memory_mib})
            if default_limit is not None
            else ProjectPreviewResourceLimit(memory_mib=request_memory_mib)
        )
        resource_limits = {
            role: limit.model_copy(update={"memory_mib": request_memory_mib})
            for role, limit in resource_limits.items()
        }

    bound = (
        _load_binding_records(runtime, record.project_id, binding_id, release_spec, materialize_secrets=materialize_secrets)
        if binding_id is not None
        else {"env_parameters": {}, "bound_secret_rows": {}, "bound_config_rows": {}}
    )
    runtime_env = _resolve_parameter_env(
        release_spec, request_parameters, descriptor_parameters, bound["env_parameters"],
        materialize_secrets=materialize_secrets,
    )
    secret_files = _resolve_secret_inputs(
        record.project_id, binding_id, release_spec, bound["bound_secret_rows"], runtime_env, definition,
        materialize_secrets=materialize_secrets,
    )
    config_files = _resolve_config_inputs(
        release_spec, binding_id, bound["bound_config_rows"], materialize_secrets=materialize_secrets,
    )
    config_digest = canonical_digest({
        "release_digest": release_spec.release_digest,
        "binding_id": binding_id,
        "memory_mib": request_memory_mib,
        "request_parameters": dict(sorted(request_parameters.items())),
        "descriptor_parameters": dict(sorted(descriptor_parameters.items())),
        "secret_slots": sorted(release_spec.secret_reference_contract),
        "config_file_slots": sorted(release_spec.config_file_contract),
    })
    return {
        "runtime_env": runtime_env or None,
        "secret_files": secret_files or None,
        "config_files": config_files or None,
        "resource_limits": resource_limits or None,
        "default_resource_limit": default_limit,
        "seed_command": definition.preview.seed_command,
        "config_digest": config_digest,
    }


def _build_upstreams(observed_targets: dict, observed_entries: dict) -> tuple[dict, dict, list[dict]]:
    targets: dict[str, dict] = {}
    entry_targets: dict[str, dict] = {}
    upstreams: list[dict] = []
    seen_pairs: set[tuple[str, int]] = set()

    def _register(service: str, host: str, port: int) -> PreviewUpstream:
        upstream = PreviewUpstream(service=service, host=host, port=port)
        pair = (upstream.service, upstream.port)
        if pair not in seen_pairs and len(upstreams) < 16:
            seen_pairs.add(pair)
            upstreams.append(upstream.model_dump(mode="json"))
        return upstream

    for entry_name, entry in (observed_entries or {}).items():
        host = entry.get("ipv4") or entry.get("address") or entry.get("host")
        port = entry.get("port")
        service = entry.get("service")
        if service and host and type(port) is int:
            upstream = _register(service, host, port)
            entry_targets[entry_name] = {"service": upstream.service, "host": upstream.host, "port": upstream.port}

    for service, value in (observed_targets or {}).items():
        host = value.get("ipv4") or value.get("address") or value.get("host")
        if not host:
            continue
        raw_ports = [p for p in (value.get("ports") or ()) if type(p) is int]
        primary_port = value.get("port")
        if type(primary_port) is int and primary_port not in raw_ports:
            raw_ports.insert(0, primary_port)
        if not raw_ports:
            continue
        first_upstream = _register(service, host, raw_ports[0])
        for extra_port in raw_ports[1:]:
            _register(service, host, extra_port)
        targets[service] = {"host": first_upstream.host, "port": first_upstream.port, "ports": raw_ports}

    return targets, entry_targets, upstreams


def _save(runtime, operation_id, observation, reason, *, stopped=False):
    with UnitOfWork(runtime.engine) as uow:
        initial = _intent(uow.connection, operation_id)
        read_task(uow.connection, _environment(uow.connection, initial["environment_id"]).task_id, for_update=True)
        record = _environment(uow.connection, initial["environment_id"], lock=True)
        row = uow.connection.execute(select(intents).where(intents.c.operation_id == operation_id).with_for_update()).mappings().one()
        payload = dict(row["request_json"])
        payload["observation"] = observation
        if row["action"] == "prepare" and observation.get("ready") and "physical_ready_at" not in payload:
            payload["physical_ready_at"] = uow.connection.scalar(select(func.clock_timestamp())).isoformat()
        uow.connection.execute(update(intents).where(intents.c.operation_id == operation_id).values(
            request_json=payload, reason=reason, updated_at=func.clock_timestamp()))
        changes: dict = {}
        if observation.get("reservation_id"):
            changes["resource_reservation_id"] = observation["reservation_id"]
        if row["action"] == "prepare" and record.state in {"preparing", "ready"} and observation.get("ready"):
            changes["actual_revision"] = observation["actual_revision"]
            raw_upstreams = observation.get("upstreams")
            if raw_upstreams:
                parsed_upstreams = tuple(PreviewUpstream.model_validate(item) for item in raw_upstreams)
                if record.state == "preparing":
                    changes["upstreams"] = [item.model_dump(mode="json") for item in parsed_upstreams]
                elif parsed_upstreams != record.upstreams:
                    from modules.workspaces.preview_access import revoke_environment_in_uow

                    revoke_environment_in_uow(uow, record.environment_id)
                    changes.update(
                        upstreams=[item.model_dump(mode="json") for item in parsed_upstreams],
                        revision=record.revision + 1,
                    )
        if row["action"] == "prepare" and record.state == "ready" and not observation.get("ready"):
            from modules.workspaces.preview_access import revoke_environment_in_uow

            revoke_environment_in_uow(uow, record.environment_id)
            changes.update(state="preparing", revision=record.revision + 1)
        if stopped and row["action"] == "stop" and record.state == "stopping":
            changes["state"] = "stopped"
        if changes:
            save_environment(uow.connection, PreviewEnvironmentRecord.model_validate(
                record.model_dump() | changes))
        if (stopped and changes.get("state") == "stopped" and record.purpose == "human_test"
                and record.human_test_session_id and runtime.client is not None):
            session = read_session(uow.connection, record.human_test_session_id)
            if session.state == "completed" and session.conclusion and session.conclusion.conclusion in {"passed", "skipped"}:
                from modules.integration.autopilot_completion import enqueue_after_human_test_in_uow

                task_row = read_task(uow.connection, record.task_id)
                enqueue_after_human_test_in_uow(
                    uow, runtime.client, task_row,
                    session_command_id=session.command_id,
                    dedupe_key=f"auto-after-human-preview-stopped-{record.environment_id}",
                )
    return {"operation_id": operation_id, "state": "stopped" if stopped else "unknown", "code": reason}


def _candidate_operation(runtime, intent, record, *, stopping):
    candidate, build, profile = _candidate(runtime, record)
    operation_id = record.environment_id
    runner_type = importlib.import_module("services.dev-runner.candidate_preview").CandidatePreview
    with runtime.registry.admit(0) as storage:
        directory = storage.admission.directory / (
            "candidate-preview-" + hashlib.sha256(operation_id.encode()).hexdigest()[:32])
        existing = directory.exists()
        binding = runtime.resources.binding(key=operation_id, task_id=record.task_id,
            command_id=intent["command_id"], deadline=record.expires_at, storage=storage,
            start=False, preview=True)
        deadline = None if binding is None else binding.request.expires_at_utc
        if binding is not None and not stopping:
            recorded = intent["request_json"].get("resource_deadline")
            if recorded is None or datetime.fromisoformat(recorded) != deadline:
                raise ValueError("preview_resource_deadline_mismatch")
        if not existing and not stopping:
            if binding is None:
                with UnitOfWork(runtime.engine) as uow:
                    read_task(uow.connection, record.task_id, for_update=True)
                    current_record = _environment(uow.connection, record.environment_id, lock=True)
                    if current_record.state != "preparing" or current_record.revision != record.revision:
                        raise ValueError("preview_preparation_no_longer_current")
                    current = _intent(uow.connection, intent["operation_id"])
                    deadline = uow.connection.scalar(select(func.clock_timestamp())) + timedelta(hours=6, minutes=10)
                    payload = dict(current["request_json"]) | {"resource_deadline": deadline.isoformat()}
                    uow.connection.execute(update(intents).where(intents.c.operation_id == intent["operation_id"]).values(
                        request_json=payload, updated_at=func.clock_timestamp()))
            else:
                _save(runtime, intent["operation_id"], {"ready": False, "state": "preparing",
                    "reservation_id": binding.request.resources.identity.reservation_id, "targets": {},
                    "entry_targets": {}, "upstreams": [],
                    "resource_deadline": deadline.isoformat()}, "preview_physical_unconfirmed")
            _gate(runtime, intent, record)
            binding = runtime.resources.binding(key=operation_id, task_id=record.task_id,
                command_id=intent["command_id"], deadline=deadline, storage=storage, start=True, preview=True)
        if binding is None:
            if stopping and not existing:
                return {"ready": False, "state": "stopped", "reservation_id": None,
                        "targets": {}, "entry_targets": {}, "upstreams": []}, True
            raise ValueError("preview_resource_binding_unavailable")
        reservation_id = binding.request.resources.identity.reservation_id
        if stopping and not existing:
            if not binding.stopped:
                binding.stop()
            return {"ready": False, "state": "stopped", "reservation_id": reservation_id,
                    "targets": {}, "entry_targets": {}, "upstreams": []}, True
        if not stopping and not existing:
            _save(runtime, intent["operation_id"], {"ready": False, "state": "preparing",
                "reservation_id": reservation_id, "targets": {}, "entry_targets": {}, "upstreams": []},
                "preview_physical_unconfirmed")

        resolved = _resolve_preview_inputs(
            runtime, record, intent, build,
            materialize_secrets=(not stopping and not existing),
        )
        with binding.context(), ArtifactStore(storage.archive_root / "artifacts") as store:
            runner = runner_type(
                operation_id=operation_id,
                candidate=candidate,
                build=build,
                store=store,
                admission=storage.admission,
                start_gate=None if stopping else lambda: _gate(runtime, intent, record),
                preview_entries=profile.entries,
                runtime_env=resolved["runtime_env"],
                secret_files=resolved["secret_files"],
                config_files=resolved["config_files"],
                resource_limits=resolved["resource_limits"],
                default_resource_limit=resolved["default_resource_limit"],
                seed_command=resolved["seed_command"],
                config_digest=resolved["config_digest"],
            )
            if stopping:
                observed = runner.stop()
                if observed["state"] != "stopped":
                    raise ValueError("preview_physical_stop_unconfirmed")
                if not binding.stopped:
                    binding.stop()
                return {"ready": False, "state": "stopped", "reservation_id": reservation_id,
                        "targets": {}, "entry_targets": {}, "upstreams": []}, True
            observed = runner.observe() if existing else runner.prepare()
        ready = observed["state"] == "ready"
        targets, entry_targets, upstreams = (
            _build_upstreams(observed.get("targets") or {}, observed.get("entry_targets") or {})
            if ready
            else ({}, {}, [])
        )
        return {
            "ready": ready,
            "state": observed["state"],
            "actual_revision": build.record.fixed_inputs.candidate.candidate_commit,
            "reservation_id": reservation_id,
            "targets": targets,
            "entry_targets": entry_targets,
            "upstreams": upstreams,
            "resource_deadline": deadline.isoformat(),
            "data_revision": observed.get("data_revision"),
            "migration_revision": observed.get("migration_revision"),
        }, False


def _development_observation(runtime, intent, record):
    _gate(runtime, intent, record, starting=False)
    adapter = importlib.import_module("services.dev-runner.preview_development").DevelopmentPreview(
        runtime._development, runtime.resources)
    value = adapter.observe(intent["request_json"]["prepare_operation_id"])
    resource = runtime.resources._existing(value["reservation_id"]) if value["reservation_id"] else None
    targets, entry_targets, upstreams = _build_upstreams(
        value.get("targets") or {}, value.get("entry_targets") or {},
    )
    return {
        "ready": value["ready"],
        "state": "ready" if value["ready"] else "preparing",
        "route_supported": value["route_supported"],
        "actual_revision": str(value["workspace_revision"]) if value["workspace_revision"] is not None else None,
        "workspace_revision": value["workspace_revision"],
        "reservation_id": value["reservation_id"],
        "targets": targets,
        "entry_targets": entry_targets,
        "upstreams": upstreams,
        "resource_deadline": resource[0].expires_at_utc.isoformat() if resource else None,
        "data_revision": value["data_revision"],
    }


def _dispose_development(runtime, intent, record):
    with UnitOfWork(runtime.control_engine) as uow:
        original = _intent(uow.connection, record.environment_id)
        _, client_request, row, _, _ = read_development_operation_record(
            uow.connection, original["request_json"]["prepare_operation_id"])
        environment = read_development_environment(uow.connection, row["environment_id"])
        actor = actor_for_command(uow, intent["command_id"])
        task = read_task(uow.connection, record.task_id)
        workspace = read_workspace_row(uow.connection, record.workspace_id)
        binding = WorkspaceBinding.model_validate(workspace["binding_json"])
        pending = uow.connection.execute(select(development_operations).where(
            development_operations.c.environment_id == environment["environment_id"],
            development_operations.c.action == "dispose").order_by(
            development_operations.c.accepted_environment_revision.desc()).limit(1)).mappings().one_or_none()
        disposed = environment["state"] == "disposed" and environment["stop_fact_json"] is not None
    if disposed:
        access = runtime._development._access(row["operation_id"], reconciliation=True)
        with runtime.resources.admitted() as storage:
            resource = runtime.resources.environment(access, storage)
        if (resource is None and record.resource_reservation_id is not None
                or resource is not None and not resource.stopped):
            raise ValueError("preview_development_release_unconfirmed")
        return {"ready": False, "state": "stopped", "reservation_id": record.resource_reservation_id,
                "targets": {}, "entry_targets": {}, "upstreams": []}, True
    payload = intent["request_json"]
    dispose_id = payload.get("dispose_operation_id")
    if dispose_id is not None:
        status = runtime.client.retrieve_workflow("engineering-" + dispose_id).get_status().status
        if status not in {"ENQUEUED", "PENDING", "DELAYED"}:
            runtime.development_environment(dispose_id)
        return {"ready": False, "state": "stopping", "reservation_id": record.resource_reservation_id,
                "targets": {}, "entry_targets": {}, "upstreams": []}, False
    request_data = payload.get("dispose_request")
    if pending is not None and pending["operation_state"] in {"pending", "unknown"} and request_data is None:
        status = runtime.client.retrieve_workflow("engineering-" + pending["operation_id"]).get_status().status
        if status not in {"ENQUEUED", "PENDING", "DELAYED"}:
            runtime.development_environment(pending["operation_id"])
        return {"ready": False, "state": "stopping", "reservation_id": record.resource_reservation_id,
                "targets": {}, "entry_targets": {}, "upstreams": []}, False
    attempt = payload.get("dispose_attempt", 0)
    if request_data is None:
        request = DisposeWorkspaceDevelopmentRequest(expected_version=task["version"],
            expected_control_revision=task["control_revision"],
            expected_input_validity_revision=task["input_validity_revision"], input_set_ref=client_request.input_set_ref,
            expected_workspace_revision=binding.workspace_revision, expected_write_generation=binding.write_generation,
            expected_environment_revision=environment["environment_revision"],
            expected_data_revision=environment["data_revision"], expected_data_generation=environment["data_generation"])
        request_data = request.model_dump(mode="json")
        with UnitOfWork(runtime.engine) as uow:
            current = _intent(uow.connection, intent["operation_id"])
            stored = dict(current["request_json"]) | {"dispose_request": request_data, "dispose_attempt": attempt}
            uow.connection.execute(update(intents).where(intents.c.operation_id == intent["operation_id"]).values(
                request_json=stored, updated_at=func.clock_timestamp()))
    request = DisposeWorkspaceDevelopmentRequest.model_validate(request_data)
    key = "preview-dispose-" + hashlib.sha256(record.environment_id.encode()).hexdigest()[:32] + "-" + str(attempt)
    result = runtime.development.control(actor, environment["environment_id"], request, key).body
    with UnitOfWork(runtime.engine) as uow:
        current = _intent(uow.connection, intent["operation_id"])
        stored = dict(current["request_json"])
        if result.outcome == "accepted":
            stored["dispose_operation_id"] = result.operation_id
        else:
            stored.pop("dispose_request", None)
            stored["dispose_attempt"] = attempt + 1
        uow.connection.execute(update(intents).where(intents.c.operation_id == intent["operation_id"]).values(
            request_json=stored, reason=result.code, updated_at=func.clock_timestamp()))
    return {"ready": False, "state": "stopping", "reservation_id": record.resource_reservation_id,
            "targets": {}, "entry_targets": {}, "upstreams": []}, False


def execute_preview(runtime, operation_id):
    intent, record = _load(runtime, operation_id)
    if intent["action"] == "prepare" and record.state not in {"preparing", "ready"}:
        return {"operation_id": operation_id, "state": record.state, "code": "preview_preparation_closed"}
    if intent["action"] == "stop" and record.state != "stopping":
        return {"operation_id": operation_id, "state": record.state, "code": "preview_stop_closed"}
    try:
        if record.purpose == "development":
            observation, stopped = (_dispose_development(runtime, intent, record) if intent["action"] == "stop"
                                    else (_development_observation(runtime, intent, record), False))
        else:
            observation, stopped = _candidate_operation(runtime, intent, record, stopping=intent["action"] == "stop")
        reason = ("preview_stopped" if stopped else "preview_physical_ready" if observation["ready"]
                  else "preview_physical_unconfirmed")
        return _save(runtime, operation_id, observation, reason, stopped=stopped)
    except Exception as error:
        code = getattr(error, "category", None) or getattr(error, "code", None)
        if code is None and isinstance(error, ValueError):
            value = str(error)
            if value.startswith(("engineering_", "preview_", "resource_", "workspace_", "delivery_", "candidate_")):
                code = value
        if not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,159}", code) is None:
            code = "preview_physical_unconfirmed"
        return _save(runtime, operation_id, {"ready": False, "state": "unknown",
            "reservation_id": record.resource_reservation_id,
            "targets": {}, "entry_targets": {}, "upstreams": []}, code)


def maintain_previews(runtime):
    from modules.integration.human_test_wiring import human_test_application

    previews = PreviewEnvironmentApplication(runtime.engine, runtime.control_engine,
        enqueue=preview_environment_enqueuer(runtime.client), load_installation=False)
    human_test_application(runtime.engine, runtime.control_engine, previews).maintenance()
    with UnitOfWork(runtime.control_engine) as uow:
        rows = uow.connection.execute(select(intents.c.operation_id, intents.c.environment_id, intents.c.request_json).join(
            preview_environments, preview_environments.c.environment_id == intents.c.environment_id).where(or_(
            and_(preview_environments.c.state == "preparing", intents.c.action == "prepare"),
            and_(preview_environments.c.state == "stopping", intents.c.action == "stop"),
            and_(preview_environments.c.state == "ready", intents.c.action == "prepare"),
        )).order_by(intents.c.updated_at, intents.c.operation_id).limit(16)).all()
    for operation_id, environment_id, snapshot in rows:
        previous = snapshot.get("retry_workflow_id", "engineering-" + operation_id)
        status = DBOS.get_workflow_status(previous)
        with UnitOfWork(runtime.engine) as uow:
            initial = _environment(uow.connection, environment_id)
            task = read_task(uow.connection, initial.task_id, for_update=True)
            record = _environment(uow.connection, environment_id, lock=True)
            row = uow.connection.execute(select(intents).where(intents.c.operation_id == operation_id).with_for_update()).mappings().one()
            at = uow.connection.scalar(select(func.clock_timestamp()))
            if record.state in {"preparing", "ready"} and at >= record.expires_at:
                previews.stop_in_uow(uow, record, row["command_id"])
                continue
            payload = row["request_json"]
            if (record.state in {"preparing", "ready"} and row["action"] == "prepare" and (
                    task["cancel_requested_at"] is not None or task["input_status"] != "valid"
                    or task["input_validity_revision"] != payload["input_validity_revision"]
                    or task["control_revision"] != payload["control_revision"] and task["state"] != "completed"
                    or task["state"] == "completed" and record.purpose != "human_test")):
                previews.stop_in_uow(uow, record, row["command_id"])
                continue
            deadline = row["request_json"].get("resource_deadline")
            if (record.state == "preparing" and record.resource_reservation_id is not None
                    and deadline is not None and "physical_ready_at" not in row["request_json"]
                    and at >= datetime.fromisoformat(deadline) - timedelta(hours=6)):
                previews.stop_in_uow(uow, record, row["command_id"])
                continue
            uow.connection.execute(update(intents).where(intents.c.operation_id == operation_id).values(updated_at=at))
            if (row["action"] == "prepare" and record.state not in {"preparing", "ready"}
                    or row["action"] == "stop" and record.state != "stopping"):
                continue
            payload = dict(row["request_json"])
            if previous != payload.get("retry_workflow_id", "engineering-" + operation_id):
                continue
            if status is None:
                uow.connection.execute(update(intents).where(intents.c.operation_id == operation_id).values(
                    reason="preview_workflow_missing"))
                continue
            if status.status in {"ENQUEUED", "PENDING", "DELAYED"}:
                continue
            retry_id = "preview-retry-" + uuid4().hex
            runtime.client.enqueue_in_transaction(uow.connection, {
                "workflow_name": "workspaces.preview.v1", "queue_name": "engineering", "workflow_id": retry_id,
                "workflow_id_reuse_policy": "return-existing", "app_version": APPLICATION_VERSION,
                "application_name": APPLICATION_NAME, "serialization_type": WorkflowSerializationFormat.PORTABLE,
            }, operation_id)
            payload["retry_workflow_id"] = retry_id
            uow.connection.execute(update(intents).where(intents.c.operation_id == operation_id).values(
                request_json=payload, updated_at=at))
    return {"examined": len(rows)}
