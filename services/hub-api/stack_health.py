"""Read-only Hub stack health probe (DB baseline, Worker lock, ResourceHost, Remote targets)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import socket

from sqlalchemy import func, select

from database.readiness import DatabaseNotReady, assert_schema_ready
from database.uow import UnitOfWork
from modules.delivery.deployment_tables import delivery_targets, environment_bindings, target_observations
from modules.platform_paths import resource_control_socket, state_path
from modules.projects.queries import list_projects
from packages.contracts.deployments.records import EnvironmentBinding
from packages.contracts.queries.stack_health import (
    StackDatabaseHealth,
    StackHealthView,
    StackRemoteChannelHealth,
    StackResourceHostHealth,
    StackWorkerHealth,
)


def _probe_worker_lock(installation_id: str | None) -> StackWorkerHealth:
    if os.name != "posix":
        return StackWorkerHealth(online=False, detail="unsupported_platform")
    if not installation_id:
        return StackWorkerHealth(online=False, detail="lock_unavailable")
    import fcntl

    lock_file = state_path("worker-locks") / (hashlib.sha256(installation_id.encode("utf-8")).hexdigest() + ".lock")
    if not lock_file.is_file():
        return StackWorkerHealth(online=False, detail="lock_not_held")
    fd: int | None = None
    try:
        fd = os.open(lock_file, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return StackWorkerHealth(online=True, detail="lock_active")
        fcntl.flock(fd, fcntl.LOCK_UN)
        return StackWorkerHealth(online=False, detail="lock_not_held")
    except OSError:
        return StackWorkerHealth(online=False, detail="lock_unavailable")
    finally:
        if fd is not None:
            os.close(fd)


def _probe_resource_host() -> StackResourceHostHealth:
    sock_path = resource_control_socket()
    configured = Path(sock_path).is_socket()
    if not configured:
        return StackResourceHostHealth(configured=False, reachable=False)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            probe.connect(sock_path)
        return StackResourceHostHealth(configured=True, reachable=True)
    except OSError:
        return StackResourceHostHealth(configured=True, reachable=False)


def read_stack_health(runtime, actor) -> StackHealthView:
    now = datetime.now(timezone.utc)
    warnings: list[str] = []
    installation_id: str | None = None
    db_health = StackDatabaseHealth(ready=False)
    remote_health = StackRemoteChannelHealth(target_count=0, online_target_count=0, stale_target_count=0)

    try:
        with UnitOfWork(runtime.pools.control) as uow:
            baseline = assert_schema_ready(uow.connection)
            installation_id = baseline.installation_id
            db_health = StackDatabaseHealth(
                ready=True,
                installation_id=baseline.installation_id,
                business_revision=baseline.business_revision,
                application_version=baseline.application_version,
            )
            page = list_projects(uow, actor, limit=100)
            project_ids = [item.project_id for item in page.items]
            if project_ids:
                db_now = uow.connection.scalar(select(func.clock_timestamp()))
                targets = uow.connection.execute(
                    select(delivery_targets.c.project_id, delivery_targets.c.target_id, delivery_targets.c.installation_id)
                    .where(delivery_targets.c.project_id.in_(project_ids))
                ).mappings().all()
                bindings = uow.connection.execute(
                    select(environment_bindings.c.binding_id, environment_bindings.c.project_id, environment_bindings.c.value_json)
                    .where(environment_bindings.c.project_id.in_(project_ids))
                ).mappings().all()
                binding_map: dict[tuple[str, str, str], list[str]] = {}
                for b in bindings:
                    val = EnvironmentBinding.model_validate(b["value_json"])
                    binding_map.setdefault((b["project_id"], val.target_id, val.installation_id), []).append(b["binding_id"])
                online_count = 0
                stale_count = 0
                for t in targets:
                    bids = binding_map.get((t["project_id"], t["target_id"], t["installation_id"]), [])
                    last_obs = None
                    if bids:
                        last_obs = uow.connection.scalar(
                            select(func.max(target_observations.c.observed_at))
                            .where(target_observations.c.binding_id.in_(bids))
                        )
                    if last_obs is not None and last_obs <= db_now < last_obs + timedelta(seconds=60):
                        online_count += 1
                    else:
                        stale_count += 1
                remote_health = StackRemoteChannelHealth(
                    target_count=len(targets),
                    online_target_count=online_count,
                    stale_target_count=stale_count,
                )
    except DatabaseNotReady:
        warnings.append("database_not_ready")

    worker_health = _probe_worker_lock(installation_id)
    resource_health = _probe_resource_host()
    engineering_registered = bool(getattr(runtime.agents, "engineering_registration", None) is not None)

    if not worker_health.online:
        warnings.append("hub_worker_offline")
    if engineering_registered and not resource_health.reachable:
        warnings.append("resource_host_unreachable")
    if remote_health.target_count > 0 and remote_health.stale_target_count > 0:
        warnings.append("remote_targets_stale")

    overall = "healthy" if (db_health.ready and worker_health.online) else "degraded"
    return StackHealthView(
        status=overall,
        checked_at=now,
        database=db_health,
        worker=worker_health,
        resource_host=resource_health,
        remote_channel=remote_health,
        engineering_registered=engineering_registered,
        hub_monitor_configured=os.environ.get("CLOUDHELM_HUB_MONITOR_CONFIGURED") == "1",
        warnings=tuple(warnings),
    )
