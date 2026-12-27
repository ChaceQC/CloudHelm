"""部署确认生效后的监测策略自动启用、首轮有效样本评估与交付唤醒。"""

from __future__ import annotations

from datetime import datetime
import hashlib
import re
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database.commands import commands
from modules.delivery.autopilot import make_bounded_dedupe_key
from modules.delivery.deployment_store import read_object
from modules.delivery.deployment_tables import deployment_approvals, environment_bindings
from modules.identity.autopilot import source_permission_revision
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import deployment_monitoring_observations, incidents, probe_policies
from modules.projects.tables import project_deliveries, projects
from modules.releases.requests import enqueue_delivery_advance_in_uow
from modules.releases.tables import releases
from modules.sync.events import append_event
from packages.contracts.deployments.records import DeploymentMonitoringObservationView, DeploymentPlan
from packages.contracts.operations.probes import ProbePolicyRevision, ProbeSettings

_COMMON_HTTP_OK_CODES = (200, 201, 202, 204, 206, 301, 302, 303, 304, 307, 308)
_SAFE_KEY_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")
_POLICY_EVENT_SCHEMA = "policy-event-r1"


def _view_from_row(row) -> DeploymentMonitoringObservationView:
    payload = row["value_json"] if isinstance(row["value_json"], dict) else {}
    return DeploymentMonitoringObservationView(
        operation_id=row["operation_id"],
        binding_id=row["binding_id"],
        delivery_id=row["delivery_id"],
        plan_id=row["plan_id"],
        release_id=row["release_id"],
        status=row["status"],
        reason_code=row["reason_code"],
        required_probe_keys=tuple(str(item) for item in (payload.get("required_probe_keys") or ())),
        passed_probe_keys=tuple(str(item) for item in (payload.get("passed_probe_keys") or ())),
        failed_probe_key=payload.get("failed_probe_key"),
        confirmed_at=row["confirmed_at"],
        passed_at=row["passed_at"],
    )


def resolve_monitoring_policy(
    connection,
    project_id: str,
    *,
    delivery_id: str | None = None,
    release_id: str | None = None,
    binding_id: str | None = None,
) -> str:
    """读取当前交付或项目的监测策略（'environment' 或 'disabled'）。"""
    d = project_deliveries.c
    if delivery_id is not None:
        policy_json = connection.scalar(
            select(d.policy_json).where(d.project_id == project_id, d.delivery_id == delivery_id)
        )
        if isinstance(policy_json, dict) and policy_json.get("monitoring") in {"environment", "disabled"}:
            return str(policy_json["monitoring"])

    if release_id is not None:
        rel_row = connection.execute(
            select(releases.c.delivery_id, releases.c.task_id).where(
                releases.c.project_id == project_id,
                releases.c.release_id == release_id,
            )
        ).one_or_none()
        conds = [d.release_id == release_id]
        if rel_row is not None and rel_row.delivery_id is not None:
            conds.append(d.delivery_id == rel_row.delivery_id)
        if rel_row is not None and rel_row.task_id is not None:
            conds.append(d.task_id == rel_row.task_id)
        rows = connection.execute(
            select(d.binding_ids, d.policy_json)
            .where(d.project_id == project_id, or_(*conds))
            .order_by(d.created_at.desc(), d.delivery_id.desc())
            .limit(16)
        ).mappings().all()
        for item in rows:
            if binding_id is not None and binding_id not in (item["binding_ids"] or ()):
                continue
            policy_json = item["policy_json"]
            if isinstance(policy_json, dict) and policy_json.get("monitoring") in {"environment", "disabled"}:
                return str(policy_json["monitoring"])

    project_policy = connection.scalar(
        select(projects.c.delivery_policy).where(projects.c.project_id == project_id)
    )
    if isinstance(project_policy, dict) and project_policy.get("monitoring") in {"environment", "disabled"}:
        return str(project_policy["monitoring"])
    return "environment"


def _active_probe_policies(connection, binding_id: str) -> list[ProbePolicyRevision]:
    p = probe_policies.c
    rows = connection.execute(
        select(probe_policies)
        .where(p.binding_id == binding_id)
        .distinct(p.probe_key)
        .order_by(p.probe_key, p.revision.desc())
    ).mappings().all()
    active: list[ProbePolicyRevision] = []
    for row in rows:
        settings_json = row["settings_json"]
        if not isinstance(settings_json, dict) or not settings_json.get("enabled", True):
            continue
        active.append(
            ProbePolicyRevision(
                command_id=row["command_id"],
                policy_id=row["policy_id"],
                probe_key=row["probe_key"],
                revision=row["revision"],
                settings=ProbeSettings.model_validate(settings_json),
                created_at=row["created_at"],
            )
        )
    active.sort(key=lambda item: item.probe_key)
    return active


def _bounded_expected_statuses(status_min: int | None, status_max: int | None) -> tuple[int, ...]:
    lo = 200 if status_min is None else max(100, min(599, int(status_min)))
    hi = 399 if status_max is None else max(lo, min(599, int(status_max)))
    if hi - lo + 1 <= 16:
        return tuple(range(lo, hi + 1))
    picked = [code for code in _COMMON_HTTP_OK_CODES if lo <= code <= hi]
    if lo not in picked and len(picked) < 16:
        picked.insert(0, lo)
    return tuple(sorted(set(picked)))[:16] or (lo,)


def _deterministic_probe_key(service: str, kind: str, port: int, *, path: str | None = None, duplicate: bool = False) -> str:
    safe_service = _SAFE_KEY_CHARS_RE.sub("-", service).strip("-") or "svc"
    base = f"auto-{safe_service}-{kind}-{port}"
    if duplicate and path:
        suffix = hashlib.sha256(path.encode("utf-8")).hexdigest()[:6]
        base = f"{base}-{suffix}"
    return base[:160]


def _build_default_probe_settings(plan: DeploymentPlan) -> list[ProbeSettings]:
    health = plan.step_inputs.get("health_verify") or {}
    raw_probes = list(health.get("probes") or ())
    entry_endpoints = list(health.get("entry_endpoints") or ())
    services = plan.normalized_spec.services

    candidates: list[dict] = []
    seen_specs: set[tuple] = set()
    for probe in raw_probes:
        if not isinstance(probe, dict):
            continue
        kind = probe.get("kind")
        service = probe.get("service")
        port = probe.get("port")
        if kind not in {"http", "tcp"} or not isinstance(service, str) or service not in services:
            continue
        if not isinstance(port, int) or not (1 <= port <= 65535):
            continue
        path = probe.get("path") or "/" if kind == "http" else None
        spec_key = (service, kind, port, path)
        if spec_key in seen_specs:
            continue
        seen_specs.add(spec_key)
        candidates.append({
            "service": service,
            "kind": kind,
            "port": port,
            "path": path,
            "status_min": probe.get("status_min"),
            "status_max": probe.get("status_max"),
            "timeout_seconds": probe.get("timeout_seconds"),
        })

    if not candidates:
        for ep in entry_endpoints:
            if not isinstance(ep, dict):
                continue
            service = ep.get("service")
            port = ep.get("target_port")
            if not isinstance(service, str) or service not in services:
                continue
            if not isinstance(port, int) or not (1 <= port <= 65535):
                continue
            spec_key = (service, "tcp", port, None)
            if spec_key in seen_specs:
                continue
            seen_specs.add(spec_key)
            candidates.append({
                "service": service,
                "kind": "tcp",
                "port": port,
                "path": None,
                "status_min": None,
                "status_max": None,
                "timeout_seconds": 5,
            })

    combo_counts: dict[tuple[str, str, int], int] = {}
    for item in candidates:
        key = (item["service"], item["kind"], item["port"])
        combo_counts[key] = combo_counts.get(key, 0) + 1

    built: list[ProbeSettings] = []
    seen_keys: set[str] = set()
    for item in candidates:
        combo = (item["service"], item["kind"], item["port"])
        probe_key = _deterministic_probe_key(
            item["service"],
            item["kind"],
            item["port"],
            path=item["path"],
            duplicate=combo_counts[combo] > 1,
        )
        if probe_key in seen_keys:
            continue
        seen_keys.add(probe_key)
        timeout_s = max(1, min(30, int(item["timeout_seconds"] or 5)))
        if item["kind"] == "http":
            built.append(
                ProbeSettings(
                    probe_key=probe_key,
                    source="internal_http",
                    kind="http",
                    service=item["service"],
                    port=item["port"],
                    path=item["path"] or "/",
                    expected_statuses=_bounded_expected_statuses(item["status_min"], item["status_max"]),
                    interval_seconds=30,
                    timeout_seconds=timeout_s,
                    failure_threshold=3,
                    recovery_seconds=60,
                    enabled=True,
                )
            )
        else:
            built.append(
                ProbeSettings(
                    probe_key=probe_key,
                    source="internal_tcp",
                    kind="tcp",
                    service=item["service"],
                    port=item["port"],
                    path=None,
                    interval_seconds=30,
                    timeout_seconds=timeout_s,
                    failure_threshold=3,
                    recovery_seconds=60,
                    enabled=True,
                )
            )
    return built


def _service_declared_ports(plan: DeploymentPlan, service: str) -> set[int]:
    spec = plan.normalized_spec.services.get(service)
    if spec is None:
        return set()
    ports: set[int] = {item.target for item in spec.ports}
    if spec.expose:
        ports.update(spec.expose)
    health = plan.step_inputs.get("health_verify") or {}
    for probe in health.get("probes") or ():
        if isinstance(probe, dict) and probe.get("service") == service and isinstance(probe.get("port"), int):
            ports.add(probe["port"])
    for ep in health.get("entry_endpoints") or ():
        if isinstance(ep, dict) and ep.get("service") == service and isinstance(ep.get("target_port"), int):
            ports.add(ep["target_port"])
    return ports


def _policies_match_plan(plan: DeploymentPlan, active_policies: list[ProbePolicyRevision]) -> bool:
    services = plan.normalized_spec.services
    for policy in active_policies:
        settings = policy.settings
        if settings.service not in services:
            return False
        if settings.source in {"internal_http", "internal_tcp"}:
            declared_ports = _service_declared_ports(plan, settings.service)
            if declared_ports and settings.port not in declared_ports:
                return False
    return True


def _upsert_auto_probe_policy(
    connection,
    *,
    project_id: str,
    binding_id: str,
    settings: ProbeSettings,
    command_id: str,
    now: datetime,
) -> None:
    p = probe_policies.c
    latest = connection.execute(
        select(probe_policies)
        .where(p.binding_id == binding_id, p.probe_key == settings.probe_key)
        .order_by(p.revision.desc())
        .limit(1)
    ).mappings().first()
    dumped = settings.model_dump(mode="json")
    if latest is not None and latest["settings_json"] == dumped:
        return
    revision = int(latest["revision"]) + 1 if latest is not None else 1
    policy_id = "probe-policy-" + uuid4().hex
    connection.execute(
        insert(probe_policies).values(
            policy_id=policy_id,
            binding_id=binding_id,
            probe_key=settings.probe_key,
            source=settings.source,
            revision=revision,
            settings_json=dumped,
            created_at=now,
            command_id=command_id,
        )
    )
    from modules.operations.sampling import sync_probe_schedule

    sync_probe_schedule(
        connection,
        policy_id=policy_id,
        binding_id=binding_id,
        probe_key=settings.probe_key,
        source=settings.source,
        settings=dumped,
        now=now,
    )
    payload = ProbePolicyRevision(
        command_id=command_id,
        policy_id=policy_id,
        probe_key=settings.probe_key,
        revision=revision,
        settings=settings,
        created_at=now,
    )
    append_event(
        connection,
        command_id=command_id,
        project_id=project_id,
        aggregate_kind="probe-policy",
        aggregate_id=binding_id,
        aggregate_version=revision,
        event_type="probe-policy.saved",
        schema_version=_POLICY_EVENT_SCHEMA,
        payload=payload,
    )


def activate_post_deployment_monitoring(
    connection,
    *,
    project_id: str,
    binding_id: str,
    operation_id: str,
    plan: DeploymentPlan,
    confirmed_at: datetime,
    executor_instance: str,
    generation: int,
    delivery_id: str | None = None,
    command_id: str,
    client=None,
) -> DeploymentMonitoringObservationView | None:
    """部署确认生效后核对或幂等生成机内探针，并创建首轮有效样本等待记录。"""
    del client  # 首轮样本尚未回传，唤醒动作由样本到达时触发。
    plan_val = plan.value if hasattr(plan, "value") else plan
    policy_mode = resolve_monitoring_policy(
        connection,
        project_id,
        delivery_id=delivery_id,
        release_id=plan_val.release_id,
        binding_id=binding_id,
    )
    if policy_mode == "disabled":
        return None

    existing = connection.execute(
        select(deployment_monitoring_observations).where(
            deployment_monitoring_observations.c.operation_id == operation_id,
        )
    ).mappings().one_or_none()
    if existing is not None:
        return _view_from_row(existing)

    now = connection.scalar(select(func.clock_timestamp()))
    active_policies = _active_probe_policies(connection, binding_id)

    status = "pending_first_sample"
    reason_code: str | None = None
    required_keys: tuple[str, ...] = ()

    if not active_policies:
        generated = _build_default_probe_settings(plan_val)
        if not generated:
            status = "gap"
            reason_code = "monitoring_probe_unconfigured"
            required_keys = ()
        else:
            for item in generated:
                _upsert_auto_probe_policy(
                    connection,
                    project_id=project_id,
                    binding_id=binding_id,
                    settings=item,
                    command_id=command_id,
                    now=now,
                )
            required_keys = tuple(sorted(item.probe_key for item in generated))
    else:
        required_keys = tuple(sorted(item.probe_key for item in active_policies))
        if not _policies_match_plan(plan_val, active_policies):
            status = "gap"
            reason_code = "monitoring_entry_mismatch"

    payload = {
        "required_probe_keys": list(required_keys),
        "passed_probe_keys": [],
        "failed_probe_key": None,
    }
    connection.execute(
        pg_insert(deployment_monitoring_observations)
        .values(
            operation_id=operation_id,
            project_id=project_id,
            binding_id=binding_id,
            delivery_id=delivery_id,
            plan_id=plan_val.plan_id,
            release_id=plan_val.release_id,
            executor_instance=executor_instance,
            generation=generation,
            confirmed_at=confirmed_at,
            status=status,
            reason_code=reason_code,
            value_json=payload,
            updated_at=now,
            passed_at=None,
        )
        .on_conflict_do_nothing(index_elements=[deployment_monitoring_observations.c.operation_id])
    )
    row = connection.execute(
        select(deployment_monitoring_observations).where(
            deployment_monitoring_observations.c.operation_id == operation_id,
        )
    ).mappings().one()
    return _view_from_row(row)


def _wake_deliveries_on_monitoring_passed(connection, obs_row, *, client) -> None:
    if client is None:
        return
    project_id = obs_row["project_id"]
    binding_id = obs_row["binding_id"]
    release_id = obs_row["release_id"]
    operation_id = obs_row["operation_id"]
    explicit_delivery_id = obs_row["delivery_id"]

    d = project_deliveries.c
    rel_row = connection.execute(
        select(releases.c.delivery_id, releases.c.task_id).where(
            releases.c.project_id == project_id,
            releases.c.release_id == release_id,
        )
    ).one_or_none()
    conds = [d.release_id == release_id]
    if explicit_delivery_id is not None:
        conds.append(d.delivery_id == explicit_delivery_id)
    if rel_row is not None and rel_row.delivery_id is not None:
        conds.append(d.delivery_id == rel_row.delivery_id)
    if rel_row is not None and rel_row.task_id is not None:
        conds.append(d.task_id == rel_row.task_id)

    rows = connection.execute(
        select(d.delivery_id, d.command_id, d.binding_ids)
        .where(d.project_id == project_id, or_(*conds))
        .order_by(d.created_at.desc(), d.delivery_id.desc())
        .limit(32)
    ).mappings().all()

    approval_cmd = connection.scalar(
        select(deployment_approvals.c.command_id).where(
            deployment_approvals.c.project_id == project_id,
            deployment_approvals.c.plan_id == obs_row["plan_id"],
        )
    )

    seen_deliveries: set[str] = set()
    for row in rows:
        delivery_id = row["delivery_id"]
        if delivery_id in seen_deliveries:
            continue
        seen_deliveries.add(delivery_id)
        binding_ids = list(row["binding_ids"] or ())
        if binding_id not in binding_ids:
            continue
        idx = binding_ids.index(binding_id)
        if idx + 1 >= len(binding_ids):
            continue
        next_binding_id = binding_ids[idx + 1]
        source_cmd = row["command_id"]
        cmd_ok = connection.scalar(
            select(commands.c.command_id).where(
                commands.c.command_id == source_cmd,
                commands.c.project_id == project_id,
                commands.c.status_code >= 200,
                commands.c.status_code < 300,
            )
        )
        effective_cmd = source_cmd if cmd_ok is not None else approval_cmd
        if not effective_cmd:
            continue
        dedupe_key = make_bounded_dedupe_key(
            "auto-next-env", delivery_id, release_id, next_binding_id, operation_id,
        )
        uow_proxy = SimpleNamespace(connection=connection)
        permission_revision = source_permission_revision(uow_proxy, project_id, effective_cmd)
        enqueue_delivery_advance_in_uow(
            uow_proxy,
            client,
            project_id=project_id,
            delivery_id=delivery_id,
            source_command_id=effective_cmd,
            permission_revision=permission_revision,
            action="release.prepare_deployments",
            dedupe_key=dedupe_key,
            subject_kind="delivery",
            subject_id=delivery_id,
            trigger_kind="monitoring_passed",
            related_object_kind="deployment_operation",
            related_object_id=operation_id,
        )


def evaluate_monitoring_observation_on_sample(
    connection,
    *,
    binding_id: str,
    probe_key: str,
    passed: bool,
    observed_at: datetime,
    executor_instance: str | None,
    generation: int | None,
    client=None,
) -> DeploymentMonitoringObservationView | None:
    """收到探针样本后推进部署后首轮监测观察，全部必需探针通过时在同事务唤醒下一环境。"""
    t = deployment_monitoring_observations.c
    row = connection.execute(
        select(deployment_monitoring_observations)
        .where(t.binding_id == binding_id)
        .order_by(t.confirmed_at.desc(), t.operation_id.desc())
        .limit(1)
        .with_for_update()
    ).mappings().first()
    if row is None or row["status"] != "pending_first_sample":
        return None
    if observed_at < row["confirmed_at"]:
        return None
    if executor_instance is not None or generation is not None:
        if executor_instance != row["executor_instance"] or generation != row["generation"]:
            return None

    payload = dict(row["value_json"] or {})
    required_keys = [str(item) for item in (payload.get("required_probe_keys") or ())]
    if probe_key not in required_keys:
        return None

    now = connection.scalar(select(func.clock_timestamp()))
    passed_keys = [str(item) for item in (payload.get("passed_probe_keys") or ())]

    if not passed:
        payload["failed_probe_key"] = probe_key
        connection.execute(
            update(deployment_monitoring_observations)
            .where(t.operation_id == row["operation_id"])
            .values(
                status="failed",
                reason_code="monitoring_first_sample_failed",
                value_json=payload,
                updated_at=now,
            )
        )
        if client is not None:
            from modules.operations.remediation import enqueue_auto_remediation

            waiting_incidents = connection.execute(
                select(incidents.c.incident_id, incidents.c.project_id)
                .select_from(
                    incidents.join(
                        incident_remediation_states,
                        incident_remediation_states.c.incident_id == incidents.c.incident_id,
                    )
                )
                .where(
                    incidents.c.binding_id == binding_id,
                    incidents.c.status.in_(("investigating", "observing")),
                    incident_remediation_states.c.status == "waiting_observation",
                )
                .order_by(incidents.c.opened_at.asc(), incidents.c.incident_id.asc())
            ).all()
            for inc_id, inc_project_id in waiting_incidents:
                enqueue_auto_remediation(
                    connection,
                    client=client,
                    project_id=inc_project_id,
                    incident_id=inc_id,
                    trigger_key=f"mon-failed-{row['operation_id']}-{probe_key}",
                    command_id=None,
                    now=now,
                    trigger_kind="monitoring_failed",
                    related_object_kind="deployment_operation",
                    related_object_id=row["operation_id"],
                )
    else:
        if probe_key not in passed_keys:
            passed_keys.append(probe_key)
            passed_keys.sort()
        payload["passed_probe_keys"] = passed_keys
        all_passed = bool(required_keys) and set(required_keys) <= set(passed_keys)
        connection.execute(
            update(deployment_monitoring_observations)
            .where(t.operation_id == row["operation_id"])
            .values(
                status="passed" if all_passed else "pending_first_sample",
                reason_code=None,
                value_json=payload,
                updated_at=now,
                passed_at=observed_at if all_passed else None,
            )
        )
        if all_passed:
            _wake_deliveries_on_monitoring_passed(connection, row, client=client)

    updated = connection.execute(
        select(deployment_monitoring_observations).where(t.operation_id == row["operation_id"])
    ).mappings().one()
    return _view_from_row(updated)


def latest_monitoring_observation(
    connection,
    binding_id: str,
    *,
    operation_id: str | None = None,
) -> DeploymentMonitoringObservationView | None:
    """读取环境最近一次（或指定操作）的部署后监测观察记录。"""
    t = deployment_monitoring_observations.c
    query = select(deployment_monitoring_observations).where(t.binding_id == binding_id)
    if operation_id is not None:
        query = query.where(t.operation_id == operation_id)
    row = connection.execute(
        query.order_by(t.confirmed_at.desc(), t.operation_id.desc()).limit(1)
    ).mappings().first()
    return _view_from_row(row) if row is not None else None


def refresh_monitoring_gap_on_policy_change(
    connection,
    project_id: str,
    binding_id: str,
) -> DeploymentMonitoringObservationView | None:
    """当用户新增或修正探针策略后，若最新部署监测处于缺口状态且现已对齐当前计划，则恢复等待首轮样本。"""
    t = deployment_monitoring_observations.c
    row = connection.execute(
        select(deployment_monitoring_observations)
        .where(t.project_id == project_id, t.binding_id == binding_id)
        .order_by(t.confirmed_at.desc(), t.operation_id.desc())
        .limit(1)
        .with_for_update()
    ).mappings().first()
    if row is None or row["status"] != "gap":
        return None
    confirmed_op = connection.scalar(
        select(environment_bindings.c.confirmed_operation_id).where(
            environment_bindings.c.project_id == project_id,
            environment_bindings.c.binding_id == binding_id,
        )
    )
    if confirmed_op != row["operation_id"]:
        return None
    plan = read_object(connection, project_id, "plan", row["plan_id"]).value
    active_policies = _active_probe_policies(connection, binding_id)
    if not active_policies or not _policies_match_plan(plan, active_policies):
        return _view_from_row(row)
    now = connection.scalar(select(func.clock_timestamp()))
    payload = {
        "required_probe_keys": sorted(item.probe_key for item in active_policies),
        "passed_probe_keys": [],
        "failed_probe_key": None,
    }
    connection.execute(
        update(deployment_monitoring_observations)
        .where(t.operation_id == row["operation_id"])
        .values(
            status="pending_first_sample",
            reason_code=None,
            value_json=payload,
            updated_at=now,
            passed_at=None,
        )
    )
    updated = connection.execute(
        select(deployment_monitoring_observations).where(t.operation_id == row["operation_id"])
    ).mappings().one()
    return _view_from_row(updated)
