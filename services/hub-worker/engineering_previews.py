"""协调开发预览访问，以及候选预览和人工测试的独立实例。"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import importlib
import re
from uuid import uuid4

from dbos import DBOS, WorkflowSerializationFormat
from sqlalchemy import and_, func, or_, select, update

from database.uow import UnitOfWork
from modules.artifacts.content_store import ArtifactStore
from modules.tasks.guards import check_ordinary_progress, read_task
from modules.builds.queries import build_view, read_build_intent
from modules.compose.validation_recipe import build_runtime
from modules.runner_gateway.node_checks import verification_stopped
from modules.runner_gateway.operation_access import authorize_operation
from modules.execution.operation_index import read_operation
from modules.identity.actors import actor_for_command
from modules.integration.candidates import read_candidate_record, candidate_reference
from modules.integration.human_test_records import current_verification, read_session
from modules.sandboxes.development_queries import read_development_operation_record
from modules.sandboxes.preview_access import read_preview_environment_row, revoke_environment_in_uow
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents as intents
from modules.sandboxes.preview_environments import (
    PreviewEnvironmentApplication, _intent, preview_candidate, preview_request_digest, save_environment,
)
from modules.sandboxes.preview_inputs import preview_runtime_inputs
from modules.builds.preview_profiles import resolve_preview_profile
from modules.workflow.engineering_enqueuers import preview_environment_enqueuer
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION
from modules.workspaces.operations import current_engineering_input
from packages.contracts.execution.protocol import canonical_digest
from packages.contracts.projects.descriptor import ProjectPreviewResourceLimit
from packages.contracts.sandboxes.previews import PreviewEnvironmentRecord, PreviewUpstream


def _load(runtime, operation_id):
    with UnitOfWork(runtime.control_engine) as uow:
        intent = _intent(uow.connection, operation_id)
        record = read_preview_environment_row(uow.connection, intent["environment_id"])
        binding = uow.connection.execute(select(workflow_bindings).where(
            workflow_bindings.c.workflow_id == "engineering-" + operation_id)).mappings().one()
        payload = intent["request_json"]
        operation = read_operation(uow.connection, operation_id, project_id=record.project_id)
        digest = preview_request_digest(payload)
        expected_operation = (record.environment_id if intent["action"] == "prepare" else "preview-stop-" +
                              hashlib.sha256(record.environment_id.encode()).hexdigest()[:32])
        if (intent["action"] not in {"prepare", "stop"} or binding["command_id"] != intent["command_id"]
                or operation_id != expected_operation or binding["advance_revision"] > record.revision
                or binding["business_kind"] != "workspace" or binding["business_id"] != record.environment_id
                or binding["workflow_name"] != "workspaces.preview.v1"
                or binding["process_type"] != "workspaces.preview.v1" or binding["queue_name"] != "engineering"
                or binding["request_digest"] != digest or payload["environment_id"] != record.environment_id
                or operation is None or operation["request_digest"] != digest
                or operation["command_id"] != intent["command_id"] or operation["record_id"] != record.environment_id
                or (intent["action"] == "prepare" and (
                    payload["purpose"] != record.purpose or payload["candidate_id"] != record.candidate_id
                    or payload["session_id"] != record.human_test_session_id))):
            raise ValueError("preview_handoff_identity_mismatch")
        return dict(intent, operation=operation), record


def _candidate(runtime, record):
    with UnitOfWork(runtime.control_engine) as uow:
        task = read_task(uow.connection, record.task_id)
        session = read_session(uow.connection, record.human_test_session_id) if record.human_test_session_id else None
        candidate = preview_candidate(uow.connection, task, record.candidate_id, session)
        _, build = read_build_intent(uow.connection, candidate.build_operation_id)
        profile = resolve_preview_profile(uow.connection, candidate)
        return candidate, build_view(uow.connection, build), profile


def _gate(runtime, intent, record, *, starting=True):
    """按预览归属检查当前命令权限、开发输入或人工测试会话。"""
    with UnitOfWork(runtime.control_engine) as uow:
        actor = actor_for_command(uow, intent["command_id"])
        operation = intent["operation"]
        owner, _ = authorize_operation(uow, actor, operation, "operation.request" if starting else "resource.read")
        current = read_preview_environment_row(uow.connection, record.environment_id, lock=True)
        payload = _intent(uow.connection, intent["operation_id"])["request_json"]
        now = uow.connection.scalar(select(func.clock_timestamp()))
        if (current.state not in ({"preparing"} if starting else {"preparing", "ready"})
                or current.revision != record.revision or now >= current.expires_at):
            raise ValueError("preview_preparation_no_longer_current")
        deadline = payload.get("resource_deadline")
        if deadline is not None and now >= datetime.fromisoformat(deadline) - timedelta(hours=6):
            raise ValueError("preview_preparation_deadline_exceeded")
        if current.purpose == "human_test":
            task, session = owner
            if (session.state != "preparing" or session.command_id != intent["command_id"]
                    or session.environment_id != current.environment_id or session.session_id != current.human_test_session_id
                    or session.round_id != session.session_id or current.test_round != 1
                    or session.candidate_id != current.candidate_id or session.candidate_ref != current.candidate_ref
                    or session.source_input_set_ref != current.input_set_ref):
                raise ValueError("preview_human_round_not_current")
            current_verification(uow.connection, task, session)
            candidate = preview_candidate(uow.connection, task, current.candidate_id, session)
            profile = resolve_preview_profile(uow.connection, candidate)
            if (session.test_config_ref, session.dataset_ref) != (profile.test_config_ref, profile.dataset_ref):
                raise ValueError("preview_human_round_not_current")
            return
        task = owner
        check_ordinary_progress(task, expected_version=task["version"],
            expected_control_revision=operation["control_revision"],
            expected_input_validity_revision=int(operation["input_version"]))
        if current.purpose == "development":
            _, request, row, _, _ = read_development_operation_record(uow.connection, payload["prepare_operation_id"])
            if (row["task_id"] != current.task_id or row["workspace_id"] != current.workspace_id
                    or request.action != "prepare" or not request.preview):
                raise ValueError("preview_development_binding_changed")
            current_engineering_input(uow.connection, task, request.input_set_ref)
            return
        candidate = read_candidate_record(uow.connection, task, current.candidate_id)
        if (candidate_reference("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate)
                != current.candidate_ref or candidate.source_input_set_ref != current.input_set_ref
                or candidate.control_revision != task["control_revision"]
                or candidate.input_validity_revision != task["input_validity_revision"]):
            raise ValueError("preview_candidate_not_current")
        current_engineering_input(uow.connection, task, candidate.source_input_set_ref)


def _resolve_preview_inputs(runtime, record, intent, build, *, materialize_secrets: bool) -> dict:
    """按本次预览的构建和参数装配运行输入，不访问部署环境。"""
    definition = build.record.fixed_inputs.definition
    payload = intent["request_json"]
    if payload.get("binding_id") is not None or definition.preview.env_binding_id is not None:
        raise ValueError("preview_environment_binding_forbidden")
    release_spec = build_runtime(definition, build.content.artifacts)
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

    runtime_env, secret_files, config_files, manifest = preview_runtime_inputs(
        record, release_spec, definition, payload, materialize=materialize_secrets,
    )
    config_digest = canonical_digest({
        "release_digest": release_spec.release_digest,
        "test_inputs": manifest,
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
        "test_inputs": manifest,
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
        task = read_task(uow.connection, read_preview_environment_row(uow.connection, initial["environment_id"]).task_id, for_update=True)
        record = read_preview_environment_row(uow.connection, initial["environment_id"], lock=True)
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
                    revoke_environment_in_uow(uow, record.environment_id)
                    changes.update(
                        upstreams=[item.model_dump(mode="json") for item in parsed_upstreams],
                        revision=record.revision + 1,
                    )
        if row["action"] == "prepare" and record.state == "ready" and not observation.get("ready"):
            revoke_environment_in_uow(uow, record.environment_id)
            changes.update(state="preparing", revision=record.revision + 1)
        if stopped and row["action"] == "stop" and record.state == "stopping":
            changes["state"] = "stopped"
        if changes:
            save_environment(uow.connection, PreviewEnvironmentRecord.model_validate(
                record.model_dump() | changes))
        if changes.get("state") == "stopped" and (
                task["cancel_requested_at"] is not None or record.purpose != "human_test"):
            from modules.orchestration.autopilot_completion import enqueue_after_cleanup_in_uow

            enqueue_after_cleanup_in_uow(uow, runtime.client, task, operation_id)
        elif changes.get("state") == "stopped" and runtime.client is not None:
            session = read_session(uow.connection, record.human_test_session_id)
            if (
                session.state == "completed"
                and session.conclusion
                and session.conclusion.conclusion in {"passed", "skipped", "changes_requested"}
            ):
                from modules.orchestration.autopilot_completion import enqueue_after_human_test_in_uow

                enqueue_after_human_test_in_uow(
                    uow,
                    runtime.client,
                    task,
                    session_command_id=session.command_id,
                    dedupe_key=f"auto-after-human-preview-stopped-{record.environment_id}",
                    trigger_kind="human_preview_stopped",
                    related_object_kind="preview_environment",
                    related_object_id=record.environment_id,
                )
    return {"operation_id": operation_id, "state": observation["state"], "code": reason}


def _reconcile_candidate_stop(resources, binding, admission, operation_id, existing):
    """先按原预留核对 Runner。只有实例仍在运行时才需要通过 Docker 停止容器。"""
    if binding is None:
        if existing:
            raise ValueError("preview_resource_binding_unavailable")
        return True
    resource = binding.request.resources
    reservation_id = resource.identity.reservation_id
    dispatcher = binding.dispatcher
    receipt = dispatcher.runner.query(reservation_id)
    if receipt is None:
        # Worker 可能在预留后、送达前退出。只补登记原预留，随后关闭，不启动实例。
        _, allocation = resources._existing(reservation_id)
        if existing or allocation.state != "reserved" or binding.path.exists() or binding.socket.parent.exists():
            raise ValueError("preview_resource_stop_unconfirmed")
        dispatcher.deliver(reservation_id)
    elif receipt.identity != resource.identity or receipt.request_digest != resource.request_digest:
        raise ValueError("preview_resource_binding_unavailable")
    elif receipt.state in {"stopped", "closed_unstarted"}:
        if receipt.state == "stopped" and (not verification_stopped(receipt) or receipt.process_binding != binding.binding):
            raise ValueError("preview_resource_stop_unconfirmed")
        if existing and receipt.state == "closed_unstarted":
            raise ValueError("preview_resource_binding_unavailable")
        if dispatcher.reconcile(reservation_id, receipt=receipt).state != "released":
            raise ValueError("preview_resource_stop_unconfirmed")
        if existing:
            stack = importlib.import_module("services.dev-runner.candidate_stack")
            stack.reclaim_stopped_data(admission, "candidate-preview-", operation_id, binding.binding)
        return True
    elif existing:
        return False
    binding.stop()
    return True


def _candidate_operation(runtime, intent, record, *, stopping):
    operation_id = record.environment_id
    if stopping:
        # 停止命令没有启动参数。沿用原准备操作，才能核对实例的配置摘要和挂载清单。
        intent, _ = _load(runtime, operation_id)
    runner_type = importlib.import_module("services.dev-runner.candidate_preview").CandidatePreview
    with runtime.registry.admit(0) as storage:
        directory = storage.admission.directory / (
            "candidate-preview-" + hashlib.sha256(operation_id.encode()).hexdigest()[:32])
        existing = directory.exists()
        binding = runtime.resources.binding(operation_id=operation_id, deadline=record.expires_at,
                                            storage=storage, start=False, preview=True)
        if record.resource_reservation_id is not None and (
                binding is None or binding.request.resources.identity.reservation_id != record.resource_reservation_id):
            raise ValueError("preview_resource_binding_unavailable")
        if stopping and _reconcile_candidate_stop(runtime.resources, binding, storage.admission, operation_id, existing):
            return {"ready": False, "state": "stopped",
                    "reservation_id": binding.request.resources.identity.reservation_id if binding else None,
                    "targets": {}, "entry_targets": {}, "upstreams": []}, True
        deadline = None if binding is None else binding.request.expires_at_utc
        if binding is not None and not stopping:
            recorded = intent["request_json"].get("resource_deadline")
            if recorded is None or datetime.fromisoformat(recorded) != deadline:
                raise ValueError("preview_resource_deadline_mismatch")
        candidate, build, profile = _candidate(runtime, record)
        if not existing:
            _gate(runtime, intent, record)
        resolved = _resolve_preview_inputs(runtime, record, intent, build, materialize_secrets=not existing)
        if not existing:
            if binding is None:
                with UnitOfWork(runtime.engine) as uow:
                    read_task(uow.connection, record.task_id, for_update=True)
                    current_record = read_preview_environment_row(uow.connection, record.environment_id, lock=True)
                    if current_record.state != "preparing" or current_record.revision != record.revision:
                        raise ValueError("preview_preparation_no_longer_current")
                    current = _intent(uow.connection, intent["operation_id"])
                    deadline = uow.connection.scalar(select(func.clock_timestamp())) + timedelta(hours=6, minutes=10)
                    payload = dict(current["request_json"]) | {
                        "resource_deadline": deadline.isoformat(), "test_inputs": resolved["test_inputs"],
                    }
                    uow.connection.execute(update(intents).where(intents.c.operation_id == intent["operation_id"]).values(
                        request_json=payload, updated_at=func.clock_timestamp()))
            else:
                _save(runtime, intent["operation_id"], {"ready": False, "state": "preparing",
                    "reservation_id": binding.request.resources.identity.reservation_id, "targets": {},
                    "entry_targets": {}, "upstreams": [],
                    "resource_deadline": deadline.isoformat()}, "preview_physical_unconfirmed")
            _gate(runtime, intent, record)
            binding = runtime.resources.binding(operation_id=operation_id, deadline=deadline,
                                                storage=storage, start=True, preview=True)
        if binding is None:
            raise ValueError("preview_resource_binding_unavailable")
        reservation_id = binding.request.resources.identity.reservation_id
        if not existing:
            _save(runtime, intent["operation_id"], {"ready": False, "state": "preparing",
                "reservation_id": reservation_id, "targets": {}, "entry_targets": {}, "upstreams": []},
                "preview_physical_unconfirmed")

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


def execute_preview(runtime, operation_id):
    intent, record = _load(runtime, operation_id)
    if intent["action"] == "prepare" and record.state not in {"preparing", "ready"}:
        return {"operation_id": operation_id, "state": record.state, "code": "preview_preparation_closed"}
    if intent["action"] == "stop" and record.state != "stopping":
        return {"operation_id": operation_id, "state": record.state, "code": "preview_stop_closed"}
    try:
        stopping = intent["action"] == "stop"
        if stopping:
            # 授权只有在所有登记代理确认断开后才会改为 revoked。失联时由维护任务按原 ID 继续核对。
            with UnitOfWork(runtime.control_engine) as uow:
                pending = uow.connection.scalar(select(preview_authorizations.c.authorization_id).where(
                    preview_authorizations.c.environment_id == record.environment_id,
                    preview_authorizations.c.state != "revoked",
                ).limit(1))
            if pending:
                return _save(runtime, operation_id, {"ready": False, "state": "stopping"},
                             "preview_proxy_revocation_pending")
            if record.purpose == "development":
                return _save(runtime, operation_id, {"ready": False, "state": "stopped"},
                             "preview_stopped", stopped=True)
        if record.purpose == "development":
            observation, stopped = _development_observation(runtime, intent, record), False
        else:
            observation, stopped = _candidate_operation(runtime, intent, record, stopping=stopping)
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
    from modules.collaboration.human_test_wiring import human_test_application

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
            initial = read_preview_environment_row(uow.connection, environment_id)
            task = read_task(uow.connection, initial.task_id, for_update=True)
            record = read_preview_environment_row(uow.connection, environment_id, lock=True)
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
            if (record.state == "preparing" and deadline is not None and "physical_ready_at" not in row["request_json"]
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
            if status is None and row["action"] == "prepare":
                uow.connection.execute(update(intents).where(intents.c.operation_id == operation_id).values(
                    reason="preview_workflow_missing"))
                continue
            if status is not None and status.status in {"ENQUEUED", "PENDING", "DELAYED"}:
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
