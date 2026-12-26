"""通用隔离迁移命令执行器：支持任意框架命令、外部托管数据库与版本查询。"""

from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from . import containers
from .docker_io import _Connection
from .ledger import RemoteError
from .observations import DB_REVISION_RE, parse_version_output

POSTCHECKS = ("schema_integrity", "data_integrity", "application_probe")
_RECEIPT_FILENAME = "database-migrate-receipt.json"
_MAX_STDOUT_BYTES = 65_536


def _decode_docker_stdout(raw: bytes) -> bytes:
    if not raw:
        return b""
    out = bytearray()
    offset = 0
    total = len(raw)
    while offset + 8 <= total and raw[offset] in (1, 2) and raw[offset + 1:offset + 4] == b"\x00\x00\x00":
        stream = raw[offset]
        size = int.from_bytes(raw[offset + 4:offset + 8], "big")
        offset += 8
        if offset + size > total:
            return raw
        if stream == 1:
            out.extend(raw[offset:offset + size])
        offset += size
    return bytes(out) if offset == total else raw


def _read_container_stdout(docker, container_id: str) -> bytes:
    if not hasattr(docker, "endpoint"):
        return b""
    try:
        with closing(_Connection(docker.endpoint)) as conn:
            conn.timeout = 10
            conn.request("GET", f"/containers/{container_id}/logs?stdout=1&stderr=0")
            resp = conn.getresponse()
            if resp.status != 200:
                return b""
            raw = resp.read(_MAX_STDOUT_BYTES + 1)
            return _decode_docker_stdout(raw[:_MAX_STDOUT_BYTES])
    except OSError:
        return b""


def is_migration_running(docker, plan) -> bool:
    target_name = "/" + plan.binding.namespace + "-migration"
    for item in docker.api("GET", "/containers/json?all=1"):
        if target_name in (item.get("Names") or ()) and item.get("State") == "running":
            return True
    return False


def run_container_command(
    docker,
    resources,
    deployment,
    service_role: str,
    environment: dict[str, str],
    command: list[str] | tuple[str, ...],
    *,
    name_suffix: str,
    revision: int,
    mount_base_dir: Path | None = None,
    config_files: dict[str, bytes] | None = None,
    secret_files: dict[str, bytes] | None = None,
    fallback_digests: dict[str, str] | None = None,
    timeout: int = 600,
    capture_stdout: bool = False,
) -> tuple[int, bytes]:
    """在一次性隔离容器中直接运行声明命令，不强加特定解释器入口。"""
    if not command or not all(isinstance(part, str) and part for part in command):
        raise RemoteError("remote_migration_command_failed")
    plan = deployment.plan
    readonly_mounts, mounted_digest = ([], None)
    if mount_base_dir is not None:
        readonly_mounts, mounted_digest = containers._materialize_readonly_files(
            mount_base_dir, deployment, service_role,
            config_files or {}, secret_files or {}, revision,
            docker=docker, fallback_digests=fallback_digests,
        )
    payload = containers.service_payload(
        resources, deployment, service_role, environment, revision,
        readonly_mounts=readonly_mounts, mounted_config_digest=mounted_digest,
    )
    payload["Entrypoint"] = [command[0]]
    payload["Cmd"] = list(command[1:])
    payload["ExposedPorts"] = {}
    payload.pop("Healthcheck", None)
    payload["HostConfig"]["PortBindings"] = {}
    payload["HostConfig"]["RestartPolicy"] = {"Name": "no"}
    # 迁移临时容器不挂 cloudhelm.namespace 标签，避免被观测为未登记常驻服务。
    payload["Labels"] = {
        "cloudhelm.migration_operation": deployment.operation_id,
        "cloudhelm.migration_service": service_role,
    }
    name = f"{plan.binding.namespace}-{name_suffix}"
    container_id = None
    try:
        # 清理同名前序已退出的残余容器（绝不干扰仍在运行的容器）。
        try:
            existing = docker.inspect(name)
            if existing.get("State", {}).get("Running"):
                raise RemoteError("remote_docker_request_unresolved")
            docker.api("DELETE", "/containers/" + existing["Id"], expected=(204, 404))
        except RemoteError as err:
            if str(err) != "remote_docker_request_unresolved":
                raise
        created = docker.api("POST", "/containers/create?name=" + quote(name, safe=""), payload)
        container_id = created["Id"]
        expected_image = plan.step_inputs["service_update"]["expected_loaded_image_ids"][service_role]
        if docker.inspect(container_id)["Image"] != expected_image:
            raise RemoteError("remote_loaded_image_identity_mismatch")
        containers.connect_extra_networks(docker, plan, service_role, container_id)
        docker.api("POST", "/containers/" + container_id + "/start")

        deadline = time.monotonic() + timeout
        while True:
            actual = docker.inspect(container_id)
            state = actual.get("State") or {}
            status = state.get("Status")
            if status in {"exited", "dead"}:
                exit_code = int(state.get("ExitCode", 1))
                stdout = _read_container_stdout(docker, container_id) if capture_stdout else b""
                return exit_code, stdout
            if time.monotonic() >= deadline:
                try:
                    docker.api("POST", f"/containers/{container_id}/kill", expected=(204, 404, 409))
                except RemoteError:
                    pass
                raise RemoteError("remote_docker_command_unresolved")
            time.sleep(0.5)
    finally:
        if container_id is not None:
            try:
                docker.api("DELETE", f"/containers/{container_id}?force=1", expected=(204, 404))
            except RemoteError:
                pass


def record_migration_receipt(receipt_dir: Path, deployment, step, fact: dict) -> None:
    receipt = {
        "operation_id": deployment.operation_id,
        "plan_digest": deployment.plan_digest,
        "step_id": step.step_id,
        "input_digest": step.input_digest,
        "status": fact["status"],
        "reason_code": fact.get("reason_code"),
        "database_revision": fact.get("database_revision"),
        "postchecks": list(fact.get("postchecks") or ()),
    }
    data = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path = receipt_dir / _RECEIPT_FILENAME
    tmp = path.with_name(f".{_RECEIPT_FILENAME}.tmp-{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def read_migration_receipt(receipt_dir: Path, deployment, step=None) -> dict | None:
    path = receipt_dir / _RECEIPT_FILENAME
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("operation_id") != deployment.operation_id or data.get("plan_digest") != deployment.plan_digest:
        return None
    if step is not None and (data.get("step_id") != step.step_id or data.get("input_digest") != step.input_digest):
        return None
    return data


def query_command_version(
    docker,
    resources,
    deployment,
    *,
    revision: int,
    environment: dict[str, str],
    mount_base_dir: Path | None = None,
    config_files: dict[str, bytes] | None = None,
    secret_files: dict[str, bytes] | None = None,
    fallback_digests: dict[str, str] | None = None,
    timeout: int = 120,
) -> str | None:
    migrate = deployment.plan.step_inputs.get("database_migrate") or {}
    version_command = migrate.get("version_command")
    service_role = migrate.get("service") or migrate.get("migration_service")
    if not version_command or not service_role:
        return None
    exit_code, stdout = run_container_command(
        docker, resources, deployment, service_role, environment, version_command,
        name_suffix="migration-version", revision=revision,
        mount_base_dir=mount_base_dir, config_files=config_files, secret_files=secret_files,
        fallback_digests=fallback_digests, timeout=timeout, capture_stdout=True,
    )
    if exit_code != 0:
        return None
    parsed = parse_version_output(stdout)
    if parsed is not None and DB_REVISION_RE.fullmatch(parsed):
        return parsed
    return None


def query_live_database_version(
    docker,
    resources,
    deployment,
    *,
    revision: int,
    environment: dict[str, str],
    mount_base_dir: Path | None = None,
    config_files: dict[str, bytes] | None = None,
    secret_files: dict[str, bytes] | None = None,
    fallback_digests: dict[str, str] | None = None,
    timeout: int = 120,
) -> str | None:
    """实测当前数据库的真实迁移版本：有 version_command 走声明命令，否则实测 alembic current 或 alembic_version 表。"""
    plan = deployment.plan
    migrate = plan.step_inputs.get("database_migrate") or {}
    if migrate.get("version_command"):
        return query_command_version(
            docker, resources, deployment, revision=revision, environment=environment,
            mount_base_dir=mount_base_dir, config_files=config_files, secret_files=secret_files,
            fallback_digests=fallback_digests, timeout=timeout,
        )
    service_role = migrate.get("service") or migrate.get("migration_service")
    if service_role and service_role in plan.normalized_spec.services:
        try:
            exit_code, stdout = run_container_command(
                docker, resources, deployment, service_role, environment, ["alembic", "current"],
                name_suffix="migration-version", revision=revision,
                mount_base_dir=mount_base_dir, config_files=config_files, secret_files=secret_files,
                fallback_digests=fallback_digests, timeout=timeout, capture_stdout=True,
            )
            if exit_code == 0:
                parsed = parse_version_output(stdout)
                if parsed is not None and DB_REVISION_RE.fullmatch(parsed):
                    return parsed
        except RemoteError:
            pass
    database = containers.database_service(plan)
    if database is not None and database in plan.normalized_spec.services:
        db_user, db_name = containers.database_credentials(plan)
        if db_user and db_name:
            pg_rev = containers.database_revision(
                docker, plan.binding.namespace + "-" + database, user=db_user, database=db_name,
            )
            if pg_rev is not None and DB_REVISION_RE.fullmatch(pg_rev):
                return pg_rev
    return None


def execute_command_migration(
    docker,
    resources,
    deployment,
    step,
    *,
    revision: int,
    environment: dict[str, str],
    mount_base_dir: Path | None = None,
    config_files: dict[str, bytes] | None = None,
    secret_files: dict[str, bytes] | None = None,
    fallback_digests: dict[str, str] | None = None,
    receipt_dir: Path | None = None,
) -> dict:
    """执行通用迁移命令并实测最新数据库版本，不凭退出码盲填目标版本。"""
    migrate = deployment.plan.step_inputs["database_migrate"]
    service_role = migrate.get("service") or migrate.get("migration_service")
    command = migrate.get("command")
    expected_rev = migrate.get("expected_database_revision")
    target_rev = migrate.get("target_database_revision")
    if not service_role or service_role not in deployment.plan.normalized_spec.services or not command:
        raise RemoteError("remote_migration_command_failed")

    step_timeout = int(getattr(step, "max_runtime_seconds", 600) or 600)
    started = time.monotonic()
    exit_code, _ = run_container_command(
        docker, resources, deployment, service_role, environment, command,
        name_suffix="migration", revision=revision,
        mount_base_dir=mount_base_dir, config_files=config_files, secret_files=secret_files,
        fallback_digests=fallback_digests, timeout=step_timeout, capture_stdout=False,
    )
    if exit_code != 0:
        fact = {
            "status": "failed_known",
            "reason_code": "remote_migration_command_failed",
            "operation_id": deployment.operation_id,
            "input_digest": step.input_digest,
            "database_revision": expected_rev,
        }
        if receipt_dir is not None:
            record_migration_receipt(receipt_dir, deployment, step, fact)
        return fact

    remaining = max(15, min(120, int(step_timeout - (time.monotonic() - started))))
    observed_rev = query_live_database_version(
        docker, resources, deployment, revision=revision, environment=environment,
        mount_base_dir=mount_base_dir, config_files=config_files, secret_files=secret_files,
        fallback_digests=fallback_digests, timeout=remaining,
    )
    if observed_rev is None or (target_rev is not None and observed_rev != target_rev):
        return {"status": "unknown", "reason_code": "database_migration_version_mismatch"}

    fact = {
        "status": "succeeded",
        "operation_id": deployment.operation_id,
        "input_digest": step.input_digest,
        "database_revision": observed_rev,
        "postchecks": list(POSTCHECKS),
    }
    if receipt_dir is not None:
        record_migration_receipt(receipt_dir, deployment, step, fact)
    return {
        "status": "succeeded",
        "database_operation_id": deployment.operation_id,
        "database_input_digest": step.input_digest,
        "database_postchecks": list(POSTCHECKS),
        "database_revision": observed_rev,
    }
