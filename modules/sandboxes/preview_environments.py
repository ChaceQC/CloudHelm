"""管理开发环境的预览入口，以及候选预览和人工测试的独立实例。"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Literal
from uuid import uuid4

from pydantic import Field, model_validator
from sqlalchemy import func, insert, select, update

from database.commands import lock_and_get, save_result
from database.uow import UnitOfWork
from modules.tasks.command_support import TaskCommandContext, lock_task_access, update_task
from modules.common.errors import TaskBoundaryError
from modules.tasks.guards import read_declaration
from modules.tasks.guards import check_task_revisions, read_task, require_ordinary_progress, task_resource
from modules.builds.queries import read_build_content, read_build_intent
from modules.compose.validation_recipe import build_runtime
from modules.execution.operation_index import register_operation
from modules.execution.tables import resource_reservations
from modules.integration.candidates import read_candidate_record, candidate_reference
from modules.integration.human_test_records import now_utc, read_session
from modules.sync.events import append_event
from modules.workspaces.operations import read_workspace_row
from modules.sandboxes.preview_access import (
    read_preview_environment_row, require_current_preview_access, require_preview_device, revoke_environment_in_uow,
    schedule_after_commit,
)
from modules.sandboxes.preview_access_tables import preview_authorizations, preview_environments
from modules.sandboxes.preview_environment_tables import preview_environment_intents as intents
from modules.builds.preview_profiles import PreviewProfile, resolve_preview_profile
from modules.sandboxes.preview_timing import PreviewClock, preview_clock
from packages.contracts.common.primitives import Contract
from packages.contracts.common.references import EngineeringRef
from packages.contracts.execution.protocol import ReserveResourcesRequest, canonical_digest
from packages.contracts.execution.resources import ResourceAllocation
from packages.contracts.identity.auth import CommandEnvelope, CommandIntent, request_digest
from packages.contracts.integration.human_tests import HUMAN_TEST_INITIAL_DURATION, HUMAN_TEST_MAX_DURATION
from packages.contracts.projects.descriptor import ProjectPreviewEntry
from packages.contracts.sandboxes.preview_policy import PreviewClientRoute, check_client_route, revocation_status
from packages.contracts.sandboxes.previews import (
    PreviewAuthorizationRecord,
    PreviewEntryEndpoint,
    PreviewEnvironmentRecord,
    PreviewEnvironmentResult,
    PreviewEnvironmentView,
    PreviewUpstream,
    _origin,
    is_local_dev_host,
    normalize_preview_origin,
)
from packages.contracts.tasks.facts import EnvironmentMetadata, RegisteredReference
from packages.contracts.workspaces.git import WorkspaceReadSpec

_INTENT_DIGEST_KEYS = (
    "environment_id", "purpose", "candidate_id", "session_id",
    "prepare_operation_id", "control_revision", "input_validity_revision",
    "parameters", "memory_mib", "preview_entries",
)


def preview_request_digest(payload):
    return canonical_digest({key: payload[key] for key in _INTENT_DIGEST_KEYS if key in payload})


class PreviewInstallation(Contract):
    management_origin: str = Field(max_length=512)
    preview_domain: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9.-]{0,250}[a-z0-9])?$")
    client_route: PreviewClientRoute
    port: int | None = Field(default=None, strict=True, ge=1, le=65535)
    scheme: Literal["https", "http"] = "https"

    @model_validator(mode="after")
    def check_scheme_and_domain(self):
        if self.scheme == "http" and not is_local_dev_host(self.preview_domain):
            raise ValueError("preview_https_origin_required")
        return self

    @property
    def effective_domain(self) -> str:
        if self.preview_domain == "127.0.0.1":
            return "preview.localhost"
        return self.preview_domain

    @property
    def normalized_port(self) -> int | None:
        if self.port is None:
            return None
        if (self.scheme == "https" and self.port == 443) or (self.scheme == "http" and self.port == 80):
            return None
        return self.port

    @property
    def port_suffix(self) -> str:
        port = self.normalized_port
        return "" if port is None else f":{port}"

    def entry_origin_for(
        self, environment_id: str, entry_name: str | None = None, *, is_primary: bool = True,
    ) -> str:
        host = (
            f"{environment_id}.{self.effective_domain}"
            if is_primary or not entry_name
            else f"{entry_name}--{environment_id}.{self.effective_domain}"
        )
        return _origin(f"{self.scheme}://{host}{self.port_suffix}")

    def matches_preview_origin(self, candidate_origin: str) -> bool:
        try:
            cand_scheme, cand_host, cand_port = normalize_preview_origin(candidate_origin)
        except ValueError:
            return False
        if candidate_origin == _origin(self.management_origin):
            return False
        if cand_scheme != self.scheme:
            return False
        cand_norm_port = None if (
            (cand_scheme == "https" and cand_port == 443)
            or (cand_scheme == "http" and cand_port == 80)
        ) else cand_port
        if cand_norm_port != self.normalized_port:
            return False
        domains = {self.effective_domain, self.preview_domain}
        return any(cand_host.endswith("." + domain) for domain in domains)

    def form_action_csp(self) -> str:
        return f"{self.scheme}://*.{self.effective_domain}{self.port_suffix}"


def installation_descriptor() -> PreviewInstallation | None:
    """读取可选的预览安装描述文件（仅包含公开域名、路由与隔离证据元数据）。"""
    path = os.environ.get("CLOUDHELM_PREVIEW_DESCRIPTOR")
    if not path:
        return None
    descriptor = PreviewInstallation.model_validate_json(Path(path).read_text(encoding="utf-8"))
    check_client_route(descriptor.client_route)
    mgmt_scheme, mgmt_host, mgmt_port = normalize_preview_origin(descriptor.management_origin)
    domain_scheme, domain_host, domain_port = normalize_preview_origin(
        f"{descriptor.scheme}://{descriptor.effective_domain}{descriptor.port_suffix}",
    )
    mgmt_norm_port = None if (mgmt_scheme == "https" and mgmt_port == 443) or (mgmt_scheme == "http" and mgmt_port == 80) else mgmt_port
    dom_norm_port = None if (domain_scheme == "https" and domain_port == 443) or (domain_scheme == "http" and domain_port == 80) else domain_port
    if (mgmt_scheme == domain_scheme and mgmt_norm_port == dom_norm_port
            and (mgmt_host == domain_host or mgmt_host.endswith("." + domain_host))):
        raise ValueError("preview_management_host_must_differ")
    return descriptor


def _preview_profile(record: PreviewEnvironmentRecord) -> str:
    if record.purpose == "development":
        return f"{record.preview_mode}-development-preview-r1"
    return f"{record.preview_mode}-candidate-preview-r1"


def save_environment(connection, record: PreviewEnvironmentRecord):
    connection.execute(update(preview_environments).where(
        preview_environments.c.environment_id == record.environment_id,
    ).values(state=record.state, entry_origin=record.entry_origin, record_json=record.model_dump(mode="json")))


def _intent(connection, operation_id):
    row = connection.execute(select(intents).where(intents.c.operation_id == operation_id)).mappings().one_or_none()
    if row is None:
        raise TaskBoundaryError("preview_intent_not_found", status_code=404)
    return row


def _active_reservation_deadline(connection, reservation_id: str | None) -> datetime | None:
    row = connection.execute(select(resource_reservations.c.request_json, resource_reservations.c.allocation_json)
        .where(resource_reservations.c.reservation_id == reservation_id)).one_or_none()
    if row is None or ResourceAllocation.model_validate(row.allocation_json).state != "active":
        return None
    return ReserveResourcesRequest.model_validate(row.request_json).expires_at_utc


def _access_state(grant: PreviewAuthorizationRecord, environment: PreviewEnvironmentRecord, now: datetime):
    if grant.state == "revoking":
        return "revoking"
    if (grant.environment_revision != environment.revision or now >= min(grant.expires_at, environment.expires_at)
            or grant.ticket_state == "unused" and now >= grant.ticket_expires_at):
        return "expired"
    return "redeemed" if grant.ticket_state == "consumed" else "pending_redemption"


def _resolve_development_preview_entries(connection, dev_intent, row) -> tuple[ProjectPreviewEntry, ...]:
    """从工作区项目描述符或开发环境规格动态解析全部开发预览入口与模式。"""
    spec = dev_intent.request.spec
    declared_on_spec = getattr(spec, "preview_entries", None)
    if declared_on_spec:
        entries = tuple(
            item if isinstance(item, ProjectPreviewEntry) else ProjectPreviewEntry.model_validate(item)
            for item in declared_on_spec
        )
        if entries:
            return entries

    descriptor = None
    try:
        workspace = read_workspace_row(connection, row["workspace_id"])
        files_json = workspace.get("files_json")
        if isinstance(files_json, dict) and files_json.get("operation_id"):
            from modules.workspaces.workspace_views import read_task_workspace_descriptor

            read_spec = WorkspaceReadSpec(
                binding=spec.binding,
                materialization_operation_id=files_json["operation_id"],
            )
            descriptor = read_task_workspace_descriptor(read_spec)
    except Exception:
        descriptor = None

    if descriptor is not None:
        if descriptor.preview.env_binding_id is not None:
            raise TaskBoundaryError("preview_environment_binding_forbidden", status_code=422)
        if descriptor.preview.mode == "none":
            raise TaskBoundaryError("preview_not_applicable")
        entries = descriptor.preview.all_entries()
        if entries:
            return entries
        raise TaskBoundaryError("preview_not_applicable")

    if spec.services:
        entry_service = spec.services[0]
        port = 8000
        return (
            ProjectPreviewEntry(
                name=entry_service,
                service=entry_service,
                container_port=port,
                mode="web_http",
                health_path="/",
                docs_path=None,
            ),
        )
    raise TaskBoundaryError("preview_not_applicable")


def preview_candidate(connection, task, candidate_id, session=None):
    # 无自动验收的项目以集成构建为准，人工测试会话已绑定构建和制品。
    if session is not None and session.build_operation_id:
        return session
    return read_candidate_record(connection, task, candidate_id)


def _resolve_candidate_preview_entries(connection, candidate) -> tuple[ProjectPreviewEntry, ...]:
    _, build = read_build_intent(connection, candidate.build_operation_id)
    return build.fixed_inputs.definition.preview.all_entries()


def _parse_upstreams(observation: dict) -> tuple[PreviewUpstream, ...]:
    items: list[PreviewUpstream] = []
    seen: set[tuple[str, int]] = set()
    raw_upstreams = observation.get("upstreams")
    if isinstance(raw_upstreams, list):
        for item in raw_upstreams:
            upstream = PreviewUpstream(service=item["service"], host=item["host"], port=item["port"])
            key = (upstream.service, upstream.port)
            if key not in seen:
                seen.add(key)
                items.append(upstream)
    raw_targets = observation.get("targets") or {}
    if isinstance(raw_targets, dict):
        for service, target in raw_targets.items():
            if not isinstance(target, dict):
                continue
            svc_name = target.get("service", service)
            upstream = PreviewUpstream(service=svc_name, host=target["host"], port=target["port"])
            key = (upstream.service, upstream.port)
            if key not in seen:
                seen.add(key)
                items.append(upstream)
    return tuple(items)


def _build_entry_endpoints(
    connection,
    record: PreviewEnvironmentRecord,
    payload: dict,
    descriptor: PreviewInstallation,
    upstreams: tuple[PreviewUpstream, ...],
) -> tuple[str, tuple[PreviewEntryEndpoint, ...]]:
    upstream_by_service: dict[str, list[PreviewUpstream]] = {}
    for item in upstreams:
        upstream_by_service.setdefault(item.service, []).append(item)

    declared: list[ProjectPreviewEntry] = []
    raw_entries = payload.get("preview_entries")
    if isinstance(raw_entries, list) and raw_entries:
        for item in raw_entries:
            try:
                declared.append(ProjectPreviewEntry.model_validate(item))
            except Exception:
                continue
    elif record.candidate_id is not None:
        try:
            task = read_task(connection, record.task_id)
            session = read_session(connection, record.human_test_session_id) if record.human_test_session_id else None
            candidate = preview_candidate(connection, task, record.candidate_id, session)
            declared.extend(_resolve_candidate_preview_entries(connection, candidate))
        except Exception:
            pass

    if not declared:
        default_port = next((item.port for item in upstreams if item.service == record.entry_service), 80)
        declared.append(
            ProjectPreviewEntry(
                name=record.entry_service,
                service=record.entry_service,
                container_port=default_port,
                mode=record.preview_mode,
                health_path=record.health_path,
                docs_path=record.docs_path,
            ),
        )

    # 保证主入口排在第一位，其余可用入口依次生成附加入口子域。
    primary_idx = next(
        (idx for idx, item in enumerate(declared) if item.service == record.entry_service),
        0,
    )
    ordered = [declared[primary_idx], *(item for idx, item in enumerate(declared) if idx != primary_idx)]

    endpoints: list[PreviewEntryEndpoint] = []
    used_names: set[str] = set()
    used_origins: set[str] = set()
    for idx, entry in enumerate(ordered):
        candidates = upstream_by_service.get(entry.service)
        if not candidates or entry.name in used_names:
            continue
        matched = next((u for u in candidates if u.port == entry.container_port), candidates[0])
        is_primary = len(endpoints) == 0 and idx == 0
        entry_origin = descriptor.entry_origin_for(record.environment_id, entry.name, is_primary=is_primary)
        if entry_origin in used_origins:
            continue
        used_names.add(entry.name)
        used_origins.add(entry_origin)
        endpoints.append(
            PreviewEntryEndpoint(
                name=entry.name,
                service=entry.service,
                port=matched.port,
                mode=entry.mode,
                entry_origin=entry_origin,
                health_path=entry.health_path,
                docs_path=entry.docs_path,
            ),
        )
    if not endpoints:
        primary_origin = descriptor.entry_origin_for(record.environment_id, is_primary=True)
        default_port = next((item.port for item in upstreams if item.service == record.entry_service), 80)
        endpoints.append(
            PreviewEntryEndpoint(
                name=record.entry_service,
                service=record.entry_service,
                port=default_port,
                mode=record.preview_mode,
                entry_origin=primary_origin,
                health_path=record.health_path,
                docs_path=record.docs_path,
            ),
        )
    return endpoints[0].entry_origin, tuple(endpoints)


def _resolve_human_test_source_id(connection, task, session, record) -> str:
    """解析用于登记人测预览环境引用的 integration 事实来源，兼容 acceptance_mode='none'。"""
    from modules.tasks.records import read_fact_source, read_registered_reference
    from modules.tasks.tables import task_fact_sources
    from modules.integration.merge_tables import merge_queue
    from modules.integration.validity import selected_verification
    from packages.contracts.integration.merge_queue import MergeQueueEntry

    selected = selected_verification(connection, task)
    if selected is not None and selected.usable:
        proof = read_registered_reference(connection, session.project_id, selected.evidence_ref)
        return proof.source_id

    merged_row = connection.scalar(
        select(merge_queue.c.record_json)
        .where(
            merge_queue.c.project_id == session.project_id,
            merge_queue.c.task_id == session.task_id,
            merge_queue.c.state == "merged",
        )
        .order_by(merge_queue.c.position.desc())
        .limit(1)
    )
    if merged_row is None:
        raise TaskBoundaryError("human_test_verification_required")
    merged_entry = MergeQueueEntry.model_validate(merged_row)
    candidate = preview_candidate(connection, task, record.candidate_id, session)
    merged_build_id = merged_entry.build_operation_id or session.build_operation_id
    if merged_build_id is not None and merged_build_id != candidate.build_operation_id:
        raise TaskBoundaryError("human_test_candidate_not_current")

    candidate_sources: list[str] = [merged_entry.source.source_id]
    if session.build_evidence_ref is not None:
        try:
            candidate_sources.insert(
                0,
                read_registered_reference(connection, session.project_id, session.build_evidence_ref).source_id,
            )
        except TaskBoundaryError:
            pass
    declaration = read_declaration(connection, task)
    try:
        candidate_sources.append(
            read_registered_reference(connection, session.project_id, declaration.acceptance_assets_ref).source_id,
        )
    except TaskBoundaryError:
        pass

    for source_id in candidate_sources:
        try:
            fact_source = read_fact_source(connection, session.project_id, source_id)
        except TaskBoundaryError:
            continue
        if fact_source.authority == "integration" and fact_source.producer_domain in {"integration", "execution"}:
            return source_id

    rows = connection.execute(
        select(task_fact_sources.c.source_id).where(
            task_fact_sources.c.project_id == session.project_id,
            task_fact_sources.c.enabled.is_(True),
        ).limit(32)
    ).scalars().all()
    for source_id in rows:
        try:
            fact_source = read_fact_source(connection, session.project_id, source_id)
        except TaskBoundaryError:
            continue
        if fact_source.authority == "integration" and fact_source.producer_domain in {"integration", "execution"}:
            return source_id
    raise TaskBoundaryError("human_test_verification_required")


def work_item_environment_ready(connection, task, reference: EngineeringRef) -> bool:
    """检查冻结的预览环境引用是否仍处于就绪状态且资源租约有效。"""
    row = connection.execute(select(preview_environments.c.record_json, intents.c.request_json,
        func.clock_timestamp().label("observed_at")).join(
        intents, intents.c.environment_id == preview_environments.c.environment_id,
    ).where(preview_environments.c.environment_id == reference.object_id,
        preview_environments.c.project_id == task["project_id"], preview_environments.c.task_id == task["task_id"],
        preview_environments.c.state == "ready", intents.c.action == "prepare",
    )).one_or_none()
    if row is None or (row.request_json["control_revision"] != task["control_revision"]
                       or row.request_json["input_validity_revision"] != task["input_validity_revision"]):
        return False
    record = PreviewEnvironmentRecord.model_validate(row.record_json)
    if record.environment_ref != reference or row.observed_at >= record.expires_at:
        return False
    deadline = _active_reservation_deadline(connection, record.resource_reservation_id)
    return deadline is not None and row.observed_at < deadline


class PreviewEnvironmentApplication:
    def __init__(self, engine, control_engine, *, enqueue=None, proxy_identity=None, load_installation=True,
                 clock: PreviewClock = preview_clock, engineering_registration=None):
        self.engine, self.control_engine = engine, control_engine
        self.enqueue, self.proxy_identity = enqueue, proxy_identity
        self.clock = clock
        self.installation = installation_descriptor() if load_installation else None
        self.engineering_registration = engineering_registration
        self._invalidation_hooks: list[Callable[[str], None]] = []

    def register_invalidation_hook(self, hook: Callable[[str], None]) -> None:
        if hook not in self._invalidation_hooks:
            self._invalidation_hooks.append(hook)

    def _notify_invalidated(self, environment_id: str) -> None:
        for hook in tuple(self._invalidation_hooks):
            try:
                hook(environment_id)
            except Exception:
                pass

    def _schedule_invalidation(self, connection, environment_id: str) -> None:
        schedule_after_commit(connection, lambda env_id=environment_id: self._notify_invalidated(env_id))

    def start_blocker(self, uow):
        if self.installation is None or self.proxy_identity is None:
            return "formal_preview_not_registered"
        if self.clock.sample() is None:
            return "preview_clock_unavailable"
        from modules.sandboxes.preview_support import formal_preview_support, registered_preview_runner

        support = formal_preview_support(self.installation, registered_preview_runner(uow, self.engineering_registration))
        return None if support.available else support.reason

    def _enqueue(self, uow, record, command_id, action, payload, *, operation_id=None):
        operation_id = operation_id or record.environment_id
        if uow.connection.scalar(select(intents.c.operation_id).where(intents.c.operation_id == operation_id)):
            return
        uow.connection.execute(insert(intents).values(operation_id=operation_id, environment_id=record.environment_id,
            command_id=command_id, action=action, request_json=payload, reason="preview_queued"))
        if self.enqueue is None:
            raise TaskBoundaryError("preview_worker_not_configured")
        digest = preview_request_digest(payload)
        session_id = record.human_test_session_id
        register_operation(uow.connection, operation_id=operation_id, project_id=record.project_id,
            kind="preview" if action == "prepare" else "preview_stop",
            owner_kind="human_test" if session_id else "task", owner_id=session_id or record.task_id,
            task_id=record.task_id, command_id=command_id, request_digest=digest,
            record_id=record.environment_id, input_version=str(payload["input_validity_revision"]),
            control_revision=None if session_id else payload["control_revision"],
            authorization_action="operation.request" if action == "prepare" else "operation.stop")
        self.enqueue(uow, operation_id, command_id, record.environment_id, record.revision, digest)

    def _create(self, uow, context, *, candidate=None, session=None, development=None,
                preview_profile: PreviewProfile | None = None,
                parameters: dict[str, str] | None = None,
                memory_mib: int | None = None):
        task = context.task
        if development is not None:
            # 每次借用都分配新入口，已撤销的地址和票据不能在下次预览中复用。
            if uow.connection.scalar(select(intents.c.operation_id).join(
                    preview_environments, preview_environments.c.environment_id == intents.c.environment_id,
            ).where(
                preview_environments.c.task_id == task["task_id"],
                preview_environments.c.state != "stopped", intents.c.action == "prepare",
                intents.c.request_json["prepare_operation_id"].astext == development["operation_id"],
            )):
                raise TaskBoundaryError("preview_development_already_registered")
            environment_id = "dev-preview-" + uuid4().hex
        elif session is None:
            environment_id = "candidate-preview-" + uuid4().hex
        else:
            environment_id = "candidate-preview-" + hashlib.sha256(session.session_id.encode()).hexdigest()[:32]
        if session is not None and uow.connection.scalar(select(preview_environments.c.environment_id).where(
                preview_environments.c.environment_id == environment_id)):
            return read_preview_environment_row(uow.connection, environment_id)
        declaration = read_declaration(uow.connection, task)
        purpose = "human_test" if session is not None else "development" if development else "candidate"
        if development is not None:
            dev_entries = tuple(development.get("entries") or ())
            if not dev_entries:
                raise TaskBoundaryError("preview_not_applicable")
            primary = dev_entries[0]
            preview_mode = primary.mode
            entry_service = primary.service
            health_path = primary.health_path
            docs_path = primary.docs_path
            declared_entries = dev_entries
        elif (preview_profile is not None and preview_profile.mode != "none"
              and preview_profile.entry_service is not None):
            preview_mode = preview_profile.mode
            entry_service = preview_profile.entry_service
            health_path = preview_profile.health_path
            docs_path = preview_profile.docs_path
            declared_entries = preview_profile.entries
        else:
            raise TaskBoundaryError("preview_not_applicable")
        details = {"environment_id": environment_id, "purpose": purpose,
                   "candidate_id": candidate.candidate_id if candidate else None,
                   "session_id": session.session_id if session else None,
                   "prepare_operation_id": development["operation_id"] if development else None}
        ref = EngineeringRef(kind="environment", object_id=environment_id, revision="1", authority="integration",
                             digest=canonical_digest(details), digest_algorithm="sha256")
        now = uow.connection.scalar(select(func.clock_timestamp()))
        record = PreviewEnvironmentRecord(environment_id=environment_id, project_id=task["project_id"],
            task_id=task["task_id"], purpose=purpose, revision=1, environment_ref=ref,
            policy_ref=declaration.human_test_policy_ref if session else declaration.resource_scope_ref,
            expires_at=now + timedelta(hours=6), state="preparing", resource_reservation_id=None,
            preview_mode=preview_mode, entry_service=entry_service, health_path=health_path, docs_path=docs_path,
            workspace_id=development["workspace_id"] if development else None,
            candidate_id=candidate.candidate_id if candidate else None,
            candidate_ref=(session.candidate_ref if session else
                candidate_reference("candidate", candidate.candidate_id, candidate.schema_revision, "integration", candidate) if candidate else None),
            input_set_ref=candidate.source_input_set_ref if candidate else None,
            artifact_ref=next((r for r in candidate.input_set.references
                               if r.kind == "artifact" and r.authority == "artifacts"), None) if candidate else None,
            human_test_session_id=session.session_id if session else None, test_round=1 if session else None)
        uow.connection.execute(insert(preview_environments).values(environment_id=environment_id,
            project_id=task["project_id"], task_id=task["task_id"], state=record.state,
            entry_origin=None, record_json=record.model_dump(mode="json")))
        payload = details | {"control_revision": task["control_revision"],
                             "input_validity_revision": task["input_validity_revision"]}
        if declared_entries:
            payload["preview_entries"] = [item.model_dump(mode="json") for item in declared_entries]
        if parameters:
            payload["parameters"] = dict(parameters)
        if memory_mib is not None:
            payload["memory_mib"] = memory_mib
        self._enqueue(uow, record, context.envelope.command_id, "prepare", payload)
        append_event(uow.connection, command_id=context.envelope.command_id, project_id=record.project_id,
                     aggregate_kind="preview", aggregate_id=environment_id, aggregate_version=1,
                     event_type="preview.requested", schema_version="preview-r1", payload=record)
        return record

    def prepare_human(self, uow, context, session):
        candidate = preview_candidate(uow.connection, context.task, session.candidate_id, session)
        profile = resolve_preview_profile(uow.connection, candidate)
        return self._create(uow, context, candidate=candidate, session=session, preview_profile=profile)

    def start(self, actor, task_id, request, *, idempotency_key, development=False):
        with UnitOfWork(self.engine) as uow:
            task, authorization = lock_task_access(uow, actor, task_id, "task.command")
            intent = CommandIntent(request_schema_revision="preview-r1", caller=actor.principal,
                scope=task_resource(task).scope, target=task_resource(task).target_scope,
                action="task.command", expected_resource_revision=request.expected_version)
            envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
                idempotency_key=idempotency_key, request_digest=request_digest(intent, request))
            existing = lock_and_get(uow.connection, envelope)
            if existing:
                return PreviewEnvironmentResult.model_validate(existing.result)
            require_ordinary_progress(uow.connection, task_id, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            context = TaskCommandContext(uow, actor, task, authorization, envelope)
            if development:
                from modules.sandboxes.development_queries import read_development_operation_record

                dev_intent, client_request, row, _, _ = read_development_operation_record(
                    uow.connection, request.prepare_operation_id,
                )
                if row["task_id"] != task_id or client_request.action != "prepare" or not client_request.preview:
                    raise TaskBoundaryError("preview_development_operation_invalid")
                dev_entries = _resolve_development_preview_entries(uow.connection, dev_intent, row)
                record = self._create(uow, context, development={
                    "operation_id": request.prepare_operation_id,
                    "workspace_id": row["workspace_id"],
                    "entries": dev_entries,
                })
            else:
                if request.binding_id is not None:
                    raise TaskBoundaryError("preview_environment_binding_forbidden", status_code=422)
                candidate = read_candidate_record(uow.connection, task, request.candidate_id)
                profile = resolve_preview_profile(uow.connection, candidate)
                blocker = self.start_blocker(uow)
                if blocker:
                    raise TaskBoundaryError(blocker)
                parameters = request.parameters
                if parameters:
                    from modules.common.text_safety import safe_context_text

                    # 启动意图会持久化，只允许用户在这里填写已声明的普通参数。
                    _, build = read_build_intent(uow.connection, candidate.build_operation_id)
                    content = read_build_content(uow.connection, build)
                    if content is None:
                        raise TaskBoundaryError("preview_profile_not_supported")
                    spec = build_runtime(build.fixed_inputs.definition, content.artifacts)
                    if parameters.keys() - spec.parameter_contract.keys():
                        raise TaskBoundaryError("preview_parameter_undeclared", status_code=422)
                    if any("secret://" in value or safe_context_text(f"{key}={value}") != f"{key}={value}"
                           for key, value in parameters.items()):
                        raise TaskBoundaryError("preview_parameters_contain_secret", status_code=422)
                record = self._create(
                    uow, context, candidate=candidate, preview_profile=profile,
                    parameters=parameters,
                    memory_mib=request.memory_mib,
                )
            update_task(context)
            result = PreviewEnvironmentResult(command_id=envelope.command_id, environment=self.view(uow, record))
            save_result(uow.connection, envelope, result, status_code=202, authorization=authorization.envelope)
            return result

    def view(self, uow, record: PreviewEnvironmentRecord, *, subject_id=None) -> PreviewEnvironmentView:
        reason = uow.connection.scalar(select(intents.c.reason).where(
            intents.c.environment_id == record.environment_id).order_by(intents.c.updated_at.desc()).limit(1))
        grants = uow.connection.scalars(select(preview_authorizations.c.record_json).where(
            preview_authorizations.c.environment_id == record.environment_id)).all()
        statuses = set()
        authorization_id = access = None
        for value in grants:
            grant = PreviewAuthorizationRecord.model_validate(value)
            if grant.revocation:
                statuses.add(revocation_status(self.clock.observe(grant).revocation))
            if grant.binding.subject_id == subject_id and grant.state != "revoked":
                authorization_id = grant.binding.authorization_id
                access = _access_state(grant, record, now_utc(uow.connection))
        if record.state == "ready":
            reason = ("preview_route_unconfigured" if self.installation is None else
                      "preview_clock_unavailable" if self.clock.sample() is None else None)
        return PreviewEnvironmentView(environment_id=record.environment_id, purpose=record.purpose,
            state=record.state, actual_revision=record.actual_revision,
            resource_reservation_id=record.resource_reservation_id, expires_at=record.expires_at.isoformat(),
            reason=reason, revocation_status=",".join(sorted(statuses)) or None,
            my_authorization_id=authorization_id, my_access=access,
            entry_origin=record.entry_origin,
            entries=record.all_entries(),
            client_route=record.client_route.route if record.client_route else None,
            preview_mode=record.preview_mode,
            entry_service=record.entry_service,
            health_path=record.health_path,
            docs_path=record.docs_path,
            management_start_url=(_origin(self.installation.management_origin) + "/preview/start/" + record.environment_id
                                  if self.installation else None))

    def list_for_task(self, actor, project_id: str, task_id: str) -> tuple[PreviewEnvironmentView, ...]:
        with UnitOfWork(self.control_engine) as uow:
            task, _ = lock_task_access(uow, actor, task_id, "resource.read")
            if task["project_id"] != project_id:
                raise TaskBoundaryError("task_not_found", status_code=404)
            rows = uow.connection.execute(
                select(preview_environments.c.environment_id, preview_environments.c.record_json)
                .where(
                    preview_environments.c.project_id == project_id,
                    preview_environments.c.task_id == task_id,
                )
                .order_by(preview_environments.c.created_at.desc(), preview_environments.c.environment_id.desc())
                .limit(64)
            ).mappings().all()
            views = []
            for row in rows:
                record = PreviewEnvironmentRecord.model_validate(row["record_json"])
                if record.state in {"preparing", "ready"}:
                    record = self.refresh_in_uow(uow, record.environment_id)
                views.append(self.view(uow, record, subject_id=actor.principal.subject_id))
            return tuple(views)

    def query(self, actor, environment_id, *, for_open=False):
        if for_open:
            require_preview_device(actor)
        with UnitOfWork(self.control_engine) as uow:
            initial = read_preview_environment_row(uow.connection, environment_id)
            task, _ = lock_task_access(uow, actor, initial.task_id, "resource.read")
            record = self.refresh_in_uow(uow, environment_id)
            if for_open:
                require_current_preview_access(uow, actor, task, record, lock=True)
            result = self.view(uow, record, subject_id=actor.principal.subject_id)
            if for_open and result.reason:
                raise TaskBoundaryError(result.reason)
            if for_open and result.my_authorization_id:
                raise TaskBoundaryError("preview_previous_authorization_open")
            return result

    def stop(self, actor, environment_id, request, *, idempotency_key):
        with UnitOfWork(self.control_engine) as uow:
            initial = read_preview_environment_row(uow.connection, environment_id)
            task, authorization = lock_task_access(uow, actor, initial.task_id, "operation.stop")
            record = read_preview_environment_row(uow.connection, environment_id, lock=True)
            resource = task_resource(task)
            intent = CommandIntent(request_schema_revision="preview-stop-r1", caller=actor.principal,
                scope=resource.scope, target=resource.target_scope, action="operation.stop",
                expected_resource_revision=request.expected_version)
            envelope = CommandEnvelope(**intent.model_dump(), command_id=uuid4().hex,
                idempotency_key=idempotency_key, request_digest=request_digest(intent, request))
            previous = lock_and_get(uow.connection, envelope)
            if previous is not None:
                return PreviewEnvironmentResult.model_validate(previous.result)
            check_task_revisions(task, expected_version=request.expected_version,
                expected_control_revision=request.expected_control_revision,
                expected_input_validity_revision=request.expected_input_validity_revision)
            if request.expected_environment_revision != record.revision:
                raise TaskBoundaryError("preview_environment_revision_conflict")
            self.stop_in_uow(uow, record, envelope.command_id)
            result = PreviewEnvironmentResult(command_id=envelope.command_id,
                environment=self.view(uow, read_preview_environment_row(uow.connection, environment_id)))
            save_result(uow.connection, envelope, result, status_code=202, authorization=authorization.envelope)
            return result

    def refresh_in_uow(self, uow, environment_id):
        record = read_preview_environment_row(uow.connection, environment_id, lock=True)
        if record.state in {"stopping", "stopped", "failed"}:
            return record
        row = uow.connection.execute(select(intents).where(intents.c.environment_id == environment_id,
            intents.c.action == "prepare")).mappings().one()
        observation = row["request_json"].get("observation", {})
        if observation.get("state") == "failed" and record.state != "failed":
            revoke_environment_in_uow(uow, environment_id, clock=self.clock)
            failed = record.model_copy(update={"state": "failed", "revision": record.revision + 1})
            save_environment(uow.connection, failed)
            self._schedule_invalidation(uow.connection, environment_id)
            return failed
        if not observation.get("ready"):
            return record
        from modules.tasks.records import reference_key
        from modules.integration.candidates import current_candidate_input

        task = read_task(uow.connection, record.task_id)
        payload = row["request_json"]
        if (task["cancel_requested_at"] is not None or task["input_status"] != "valid"
                or task["input_validity_revision"] != payload["input_validity_revision"]
                or task["control_revision"] != payload["control_revision"] and task["state"] != "completed"
                or task["state"] == "completed" and record.purpose != "human_test"):
            return record
        if record.candidate_id is not None and current_candidate_input(uow.connection, task) != reference_key(
                record.project_id, record.input_set_ref):
            return record
        descriptor = self.installation
        if descriptor is None or self.proxy_identity is None:
            return record
        upstreams = _parse_upstreams(observation)
        facts = {"environment_id": record.environment_id, "purpose": record.purpose,
                 "candidate_id": record.candidate_id, "actual_revision": observation["actual_revision"],
                 "data_revision": observation.get("data_revision"), "profile": _preview_profile(record)}
        metadata = EnvironmentMetadata(description="Controlled preview runtime " + record.environment_id,
                                       support_scope=("human_test",) if record.purpose == "human_test" else ("development_preview",))
        if record.purpose == "human_test":
            metadata = metadata.model_copy(update={"description": metadata.description + "; facts=" +
                                                    hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()})
        environment_ref = candidate_reference("environment", record.environment_id, "1", "integration", metadata)
        entry_origin, entries = _build_entry_endpoints(uow.connection, record, payload, descriptor, upstreams)
        changes = {"state": "ready", "actual_revision": observation["actual_revision"],
                   "resource_reservation_id": observation["reservation_id"], "environment_ref": environment_ref,
                   "entry_origin": entry_origin, "entries": entries,
                   "management_origin": _origin(descriptor.management_origin),
                   "client_route": descriptor.client_route, "required_proxies": (self.proxy_identity,),
                   "upstreams": upstreams}
        if record.state != "ready":
            resource_deadline = datetime.fromisoformat(observation["resource_deadline"])
            if record.purpose != "human_test":
                now = uow.connection.scalar(select(func.clock_timestamp()))
                changes["expires_at"] = min(now + timedelta(hours=4), resource_deadline)
            elif record.entry_origin is None:
                # 曾发布过的预览回退到 preparing 时保留原到期时间，避免无限续期。
                changes["expires_at"] = resource_deadline
        changed = PreviewEnvironmentRecord.model_validate(record.model_copy(update=changes).model_dump())
        if changed != record:
            if record.state == "ready" and (changed.environment_ref != record.environment_ref
                    or changed.required_proxies != record.required_proxies
                    or changed.upstreams != record.upstreams or changed.entries != record.entries):
                revoke_environment_in_uow(uow, environment_id, clock=self.clock)
                self._schedule_invalidation(uow.connection, environment_id)
                changed = changed.model_copy(update={"revision": record.revision + 1})
            save_environment(uow.connection, changed)
        return changed

    def readiness(self, uow, actor, session) -> tuple[str, EngineeringRef, datetime]:
        row = uow.connection.scalar(select(preview_environments.c.record_json).where(
            preview_environments.c.task_id == session.task_id,
            preview_environments.c.record_json["human_test_session_id"].astext == session.session_id))
        if row is None:
            raise TaskBoundaryError("human_test_preview_not_ready")
        record = self.refresh_in_uow(uow, row["environment_id"])
        now = now_utc(uow.connection)
        grants = uow.connection.scalars(select(preview_authorizations.c.record_json).where(
            preview_authorizations.c.environment_id == record.environment_id,
            preview_authorizations.c.subject_id == actor.principal.subject_id,
            preview_authorizations.c.state == "active")).all()
        if self.installation is None or self.clock.sample() is None:
            raise TaskBoundaryError("human_test_access_not_current")
        resource_deadline = _active_reservation_deadline(uow.connection, record.resource_reservation_id)
        if (record.state != "ready" or resource_deadline is None or now >= min(record.expires_at, resource_deadline)
                or not any(_access_state(PreviewAuthorizationRecord.model_validate(value), record, now) == "redeemed"
                           for value in grants)):
            raise TaskBoundaryError("human_test_preview_not_ready")
        from modules.tasks.records import store_reference_in_uow, read_registered_reference, reference_key
        from modules.tasks.tables import task_reference_records
        from modules.identity.actors import AuthoritativeResource
        from modules.identity.authorization import authorize_current
        import rfc8785

        task, _ = lock_task_access(uow, actor, session.task_id, "resource.read")
        source_id = _resolve_human_test_source_id(uow.connection, task, session, record)
        auth = authorize_current(uow, actor, AuthoritativeResource(session.project_id, "human_test_session",
            session.session_id, revision=session.revision, task_id=session.task_id), "human_test.enter")
        facts = {"environment_id": record.environment_id, "purpose": record.purpose,
                 "candidate_id": record.candidate_id, "actual_revision": record.actual_revision,
                 "data_revision": uow.connection.scalar(select(intents.c.request_json).where(
                     intents.c.environment_id == record.environment_id, intents.c.action == "prepare"))["observation"].get("data_revision"),
                 "profile": _preview_profile(record)}
        metadata = EnvironmentMetadata(description="Controlled preview runtime " + record.environment_id + "; facts=" +
            hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest(), support_scope=("human_test",))
        registration = RegisteredReference(project_id=session.project_id, registration_id="preview-runtime-" + record.environment_id,
            source_id=source_id, source_record_id=record.environment_id, reference=record.environment_ref,
            metadata=metadata, observed_at_utc=now)

        exists = uow.connection.scalar(select(task_reference_records.c.reference_key).where(
            task_reference_records.c.reference_key == reference_key(session.project_id, record.environment_ref)))
        if exists is None:
            store_reference_in_uow(uow.connection, registration, rfc8785.dumps(metadata.model_dump(mode="json")), auth.envelope)
        elif read_registered_reference(uow.connection, session.project_id, record.environment_ref).metadata != metadata:
            raise TaskBoundaryError("human_test_runtime_evidence_changed")
        if session.state == "preparing":
            if resource_deadline < now + HUMAN_TEST_INITIAL_DURATION:
                raise TaskBoundaryError("human_test_preview_not_ready")
            expires_at = min(now + HUMAN_TEST_MAX_DURATION, resource_deadline)
            save_environment(uow.connection, record.model_copy(update={"expires_at": expires_at}))
        return record.environment_id, record.environment_ref, now

    def stop_human(self, uow, session):
        values = uow.connection.scalars(select(preview_environments.c.record_json).where(
            preview_environments.c.record_json["human_test_session_id"].astext == session.session_id)).all()
        for value in values:
            self.stop_in_uow(uow, PreviewEnvironmentRecord.model_validate(value), session.command_id)

    def stop_in_uow(self, uow, record, command_id):
        if record.state in {"stopping", "stopped"}:
            return
        revoke_environment_in_uow(uow, record.environment_id, clock=self.clock)
        self._schedule_invalidation(uow.connection, record.environment_id)
        record = record.model_copy(update={"state": "stopping", "revision": record.revision + 1})
        save_environment(uow.connection, record)
        task = read_task(uow.connection, record.task_id)
        payload = {"environment_id": record.environment_id, "control_revision": task["control_revision"],
                   "input_validity_revision": task["input_validity_revision"]}
        self._enqueue(uow, record, command_id, "stop", payload,
                      operation_id="preview-stop-" + hashlib.sha256(record.environment_id.encode()).hexdigest()[:32])
        append_event(uow.connection, command_id=command_id, project_id=record.project_id,
            aggregate_kind="preview", aggregate_id=record.environment_id, aggregate_version=record.revision,
            event_type="preview.stop_requested", schema_version="preview-r1", payload=self.view(uow, record))

    def can_renew(self, uow, session):
        record = uow.connection.scalar(select(preview_environments.c.record_json).where(
            preview_environments.c.record_json["human_test_session_id"].astext == session.session_id))
        if record is None:
            return False
        environment = PreviewEnvironmentRecord.model_validate(record)
        if environment.state != "ready" or session.ready_at is None:
            return False
        resource_deadline = _active_reservation_deadline(uow.connection, environment.resource_reservation_id)
        return (resource_deadline is not None
                and min(environment.expires_at, resource_deadline) >= session.ready_at + HUMAN_TEST_MAX_DURATION)
