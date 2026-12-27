"""纯内存健康探针组装：供步骤规划与独立 Remote Agent 离线复算共用。"""

from __future__ import annotations

from modules.common.errors import TaskBoundaryError


def _duration_seconds(duration: str | None, default: int = 5) -> int:
    if not duration:
        return default
    unit = duration.lstrip("0123456789")
    digits = duration.removesuffix(unit)
    if not digits.isdigit():
        return default
    value = int(digits)
    if unit == "h":
        return max(1, value * 3600)
    if unit == "m":
        return max(1, value * 60)
    if unit == "s":
        return max(1, value)
    if unit == "ms":
        return max(1, value // 1000)
    if unit == "us":
        return max(1, value // 1_000_000)
    if unit == "ns":
        return max(1, value // 1_000_000_000)
    return default


def _default_service_port(definition, normalized, role: str) -> int | None:
    service = normalized.services[role]
    if service.ports:
        return service.ports[0].target
    if service.expose:
        return service.expose[0]
    spec = definition.services.get(role)
    if spec is not None and spec.ports:
        return spec.ports[0]
    if definition.preview.mode != "none":
        for entry in definition.preview.all_entries():
            if entry.service == role:
                return entry.container_port
    return None


def _make_probe(
    *,
    service: str,
    kind: str,
    port: int | None = None,
    path: str | None = None,
    status_min: int | None = None,
    status_max: int | None = None,
    command: list[str] | None = None,
    timeout_seconds: int = 5,
) -> dict:
    return {
        "service": service,
        "kind": kind,
        "port": port,
        "path": path,
        "status_min": status_min,
        "status_max": status_max,
        "command": command,
        "timeout_seconds": timeout_seconds,
    }


def _collect_entry_endpoints(definition, normalized, order) -> list[dict]:
    primary_entry = definition.entry_service or (
        definition.preview.entry_service if definition.preview.mode != "none" else None
    )
    entry_order = list(order)
    if primary_entry in entry_order:
        entry_order.remove(primary_entry)
        entry_order.insert(0, primary_entry)
    return [
        {
            "service": role,
            "target_port": port.target,
            "published_port": port.published,
            "host_ip": port.host_ip,
        }
        for role in entry_order
        for port in normalized.services[role].ports
    ]


def _compose_healthcheck_command(compose_hc) -> list[str]:
    if compose_hc is None or compose_hc.disable or compose_hc.test == ("NONE",):
        return []
    if compose_hc.test[0] == "CMD":
        return list(compose_hc.test[1:])
    if compose_hc.test[0] == "CMD-SHELL":
        return ["sh", "-c", " ".join(compose_hc.test[1:])]
    return list(compose_hc.test)


def _add_declared_healthcheck(role: str, definition, normalized, add_probe) -> bool:
    service_spec = definition.services.get(role)
    declared_hc = service_spec.healthcheck if service_spec is not None else None
    if declared_hc is None or declared_hc.kind == "none":
        return False
    if declared_hc.kind == "http":
        port = declared_hc.port or _default_service_port(definition, normalized, role)
        if port is None:
            return False
        add_probe(_make_probe(
            service=role,
            kind="http",
            port=port,
            path=declared_hc.path or "/",
            status_min=declared_hc.status_min,
            status_max=declared_hc.status_max,
            timeout_seconds=declared_hc.timeout_seconds,
        ))
        return True
    if declared_hc.kind == "tcp":
        add_probe(_make_probe(
            service=role,
            kind="tcp",
            port=declared_hc.port,
            timeout_seconds=declared_hc.timeout_seconds,
        ))
        return True
    if declared_hc.kind == "exec":
        add_probe(_make_probe(
            service=role,
            kind="exec",
            command=list(declared_hc.command),
            timeout_seconds=declared_hc.timeout_seconds,
        ))
        return True
    return False


def _add_worker_probes(role: str, definition, normalized, workload, add_probe) -> None:
    """为非 HTTP Worker 生成 readiness_command、Compose healthcheck 或 heartbeat 探针，绝不退化为 process。"""
    if _add_declared_healthcheck(role, definition, normalized, add_probe):
        return
    if workload.readiness_command:
        add_probe(_make_probe(
            service=role,
            kind="exec",
            command=list(workload.readiness_command),
            timeout_seconds=5,
        ))
        return
    compose_hc = normalized.services[role].healthcheck
    cmd = _compose_healthcheck_command(compose_hc)
    if cmd:
        add_probe(_make_probe(
            service=role,
            kind="exec",
            command=cmd,
            timeout_seconds=_duration_seconds(compose_hc.timeout, 5),
        ))
        return
    if workload.heartbeat_file:
        add_probe({
            "service": role,
            "kind": "heartbeat",
            "path": workload.heartbeat_file,
            "max_age_seconds": workload.heartbeat_max_age_seconds,
            "timeout_seconds": 5,
        })
        return
    raise TaskBoundaryError("compose_worker_readiness_required", status_code=422)


def _add_standard_probes(
    role: str,
    definition,
    normalized,
    primary_entry: str | None,
    acceptance_checks,
    preview_entries,
    add_probe,
    probes_list: list[dict],
) -> None:
    before_count = len(probes_list)
    if _add_declared_healthcheck(role, definition, normalized, add_probe):
        return

    compose_hc = normalized.services[role].healthcheck
    cmd = _compose_healthcheck_command(compose_hc)
    if cmd:
        add_probe(_make_probe(
            service=role,
            kind="exec",
            command=cmd,
            timeout_seconds=_duration_seconds(compose_hc.timeout, 5),
        ))

    http_added = False
    for check in acceptance_checks:
        target_role = check.service or primary_entry
        if target_role != role:
            continue
        port = _default_service_port(definition, normalized, role)
        if port is not None:
            add_probe(_make_probe(
                service=role,
                kind="http",
                port=port,
                path=check.path,
                status_min=min(check.expected_statuses),
                status_max=max(check.expected_statuses),
                timeout_seconds=5,
            ))
            http_added = True

    if not http_added and preview_entries:
        for entry in preview_entries:
            if entry.service != role:
                continue
            add_probe(_make_probe(
                service=role,
                kind="http",
                port=entry.container_port,
                path=entry.health_path,
                status_min=200,
                status_max=399,
                timeout_seconds=5,
            ))
            http_added = True

    if len(probes_list) == before_count:
        default_port = _default_service_port(definition, normalized, role)
        if default_port is not None:
            add_probe(_make_probe(
                service=role,
                kind="tcp",
                port=default_port,
                timeout_seconds=5,
            ))
        else:
            add_probe(_make_probe(
                service=role,
                kind="process",
                timeout_seconds=5,
            ))


def _health_checks(
    definition,
    normalized,
    order,
    *,
    init_services: list[str],
    target_revision: str | None,
    migration_service: str | None,
    database_service: str | None,
) -> dict:
    init_set = set(init_services)
    required_services = [role for role in order if role not in init_set]
    entry_endpoints = _collect_entry_endpoints(definition, normalized, order)
    primary_entry = (
        entry_endpoints[0]["service"]
        if entry_endpoints
        else (
            definition.entry_service
            or (definition.preview.entry_service if definition.preview.mode != "none" else None)
        )
    )
    preview_entries = definition.preview.all_entries() if definition.preview.mode != "none" else ()
    acceptance_checks = (
        definition.acceptance.http_checks
        if definition.acceptance.mode == "http_checks" or definition.acceptance.http_checks
        else ()
    )
    workloads = getattr(normalized, "workloads", None) or {}

    probes: list[dict] = []
    seen_keys: set[tuple] = set()

    def _add_probe(item: dict) -> None:
        key = (
            item["service"],
            item["kind"],
            item.get("port"),
            item.get("path"),
            tuple(item["command"]) if item.get("command") is not None else None,
            item.get("max_age_seconds"),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            probes.append(item)

    for role in required_services:
        workload = workloads.get(role)
        if workload is not None and workload.kind == "worker":
            _add_worker_probes(role, definition, normalized, workload, _add_probe)
        else:
            _add_standard_probes(
                role, definition, normalized, primary_entry,
                acceptance_checks, preview_entries, _add_probe, probes,
            )

    checks = {
        "window_seconds": 30,
        "required_services": required_services,
        "init_services": init_services,
        "database_revision": target_revision,
        "entry_service": primary_entry,
        "entry_endpoints": entry_endpoints,
        "probes": probes,
        "on_failure": "stop_and_reconcile",
    }
    if migration_service is not None:
        checks["migration_service"] = migration_service
    if database_service is not None:
        checks["database_service"] = database_service
    return checks


build_health_checks = _health_checks
