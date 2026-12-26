"""数据库前置准备步骤执行器：支持首装建库（init）与维护窗口凭据轮换（rotate）。"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import NamedTuple

from psycopg import sql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from . import archive_receipts, containers
from .ledger import RemoteError, private_directory

_RECEIPT_FILENAME = "database-prepare-receipt.json"
_ALLOWED_DB_DRIVERS = frozenset({
    "postgresql", "postgres", "mysql", "mariadb", "sqlite", "mssql", "oracle", "mongodb", "redis", "rediss",
})


class _CredentialTarget(NamedTuple):
    engine: str  # "postgresql" | "mysql"
    username: str
    database: str
    password: str
    port: int


def _parse_db_url(value: str):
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


def _sql_single_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _detect_engine(env: dict[str, str]) -> str | None:
    if any(key in env for key in ("POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB")):
        return "postgresql"
    if any(
        key in env
        for key in (
            "MYSQL_ROOT_PASSWORD", "MARIADB_ROOT_PASSWORD",
            "MYSQL_PASSWORD", "MARIADB_PASSWORD",
            "MYSQL_USER", "MARIADB_USER",
            "MYSQL_DATABASE", "MARIADB_DATABASE",
        )
    ):
        return "mysql"
    return None


def required_services(deployment) -> tuple[str, ...]:
    """返回 database_prepare 步骤最小化需要拉取运行输入的服务集合。"""
    plan = deployment.plan
    prep = plan.step_inputs["database_prepare"]
    database = prep["database_service"]
    roles: set[str] = {database}
    if prep.get("mode") == "rotate":
        contract = deployment.manifest.runtime.secret_reference_contract
        for slot_name in prep.get("rotated_secret_slots") or ():
            slot = contract.get(slot_name)
            if slot is not None:
                roles.update(slot.services)
    return tuple(sorted(role for role in roles if role in plan.normalized_spec.services))


def verify_tcp_credential(docker, container_name: str, target: _CredentialTarget, *, timeout: int = 15) -> bool:
    """强制经 TCP 127.0.0.1 验证数据库账号密码可用，口令仅经 stdin/环境变量传递，绝不进 argv。"""
    if not target.username or not target.password:
        return False
    if target.engine == "postgresql":
        db_name = target.database or target.username
        script = (
            'PGPASSWORD=$(cat); export PGPASSWORD; '
            'exec psql -X -h 127.0.0.1 -p "$1" -U "$2" -d "$3" -At -c "SELECT 1"'
        )
        try:
            output = docker.command(
                "exec", "-i", container_name, "sh", "-c", script,
                "sh", str(target.port), target.username, db_name,
                input_bytes=target.password.encode("utf-8"),
                timeout=timeout,
            ).decode("utf-8", errors="ignore").strip()
        except RemoteError:
            return False
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        return bool(lines and lines[-1] == "1")

    if target.engine == "mysql":
        script = (
            'MYSQL_PWD=$(cat); export MYSQL_PWD; '
            'bin=$(command -v mariadb || command -v mysql); '
            'exec "$bin" --protocol=tcp -h 127.0.0.1 -P "$1" -u "$2" -N -B -e "SELECT 1"'
        )
        try:
            output = docker.command(
                "exec", "-i", container_name, "sh", "-c", script,
                "sh", str(target.port), target.username,
                input_bytes=target.password.encode("utf-8"),
                timeout=timeout,
            ).decode("utf-8", errors="ignore").strip()
        except RemoteError:
            return False
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        return bool(lines and lines[-1] == "1")

    return False


def _collect_init_targets(desired_env: dict[str, str]) -> list[_CredentialTarget]:
    engine = _detect_engine(desired_env)
    targets: list[_CredentialTarget] = []
    if engine == "postgresql":
        pw = desired_env.get("POSTGRES_PASSWORD")
        if pw:
            user = desired_env.get("POSTGRES_USER") or "postgres"
            db_name = desired_env.get("POSTGRES_DB") or user
            targets.append(_CredentialTarget("postgresql", user, db_name, pw, 5432))
    elif engine == "mysql":
        root_pw = desired_env.get("MYSQL_ROOT_PASSWORD") or desired_env.get("MARIADB_ROOT_PASSWORD")
        if root_pw:
            targets.append(_CredentialTarget("mysql", "root", "", root_pw, 3306))
        app_user = desired_env.get("MYSQL_USER") or desired_env.get("MARIADB_USER")
        app_pw = desired_env.get("MYSQL_PASSWORD") or desired_env.get("MARIADB_PASSWORD")
        db_name = desired_env.get("MYSQL_DATABASE") or desired_env.get("MARIADB_DATABASE") or ""
        if app_user and app_pw:
            targets.append(_CredentialTarget("mysql", app_user, db_name, app_pw, 3306))
    return targets


def _collect_rotate_targets(
    backend,
    deployment,
    database: str,
    current_env: dict[str, str],
    desired_env: dict[str, str],
    prep_services: tuple[str, ...],
) -> tuple[str | None, list[_CredentialTarget]]:
    engine = _detect_engine(desired_env) or _detect_engine(current_env)
    targets: list[_CredentialTarget] = []
    seen: set[tuple[str, str]] = set()

    def _add(item: _CredentialTarget) -> None:
        key = (item.engine, item.username)
        if key not in seen:
            seen.add(key)
            targets.append(item)

    if engine == "postgresql":
        pg_user = desired_env.get("POSTGRES_USER") or current_env.get("POSTGRES_USER") or "postgres"
        pg_db = desired_env.get("POSTGRES_DB") or current_env.get("POSTGRES_DB") or pg_user
        new_owner_pw = desired_env.get("POSTGRES_PASSWORD")
        if new_owner_pw:
            _add(_CredentialTarget("postgresql", pg_user, pg_db, new_owner_pw, 5432))
        for role in prep_services:
            if role == database:
                continue
            svc_env = backend._environment(deployment, role)
            db_url_text = svc_env.get("DATABASE_URL")
            if not db_url_text:
                continue
            url = _parse_db_url(db_url_text)
            if url.host == database and url.username and url.password:
                _add(_CredentialTarget(
                    "postgresql",
                    url.username,
                    url.database or pg_db,
                    url.password,
                    url.port or 5432,
                ))
    elif engine == "mysql":
        new_root = desired_env.get("MYSQL_ROOT_PASSWORD") or desired_env.get("MARIADB_ROOT_PASSWORD")
        if new_root:
            _add(_CredentialTarget("mysql", "root", "", new_root, 3306))
        app_user = desired_env.get("MYSQL_USER") or desired_env.get("MARIADB_USER")
        app_pw = desired_env.get("MYSQL_PASSWORD") or desired_env.get("MARIADB_PASSWORD")
        db_name = desired_env.get("MYSQL_DATABASE") or desired_env.get("MARIADB_DATABASE") or ""
        if app_user and app_pw:
            _add(_CredentialTarget("mysql", app_user, db_name, app_pw, 3306))
        for role in prep_services:
            if role == database:
                continue
            svc_env = backend._environment(deployment, role)
            db_url_text = svc_env.get("DATABASE_URL")
            if not db_url_text:
                continue
            url = _parse_db_url(db_url_text)
            if url.host == database and url.username and url.password:
                _add(_CredentialTarget(
                    "mysql",
                    url.username,
                    url.database or db_name,
                    url.password,
                    url.port or 3306,
                ))
    return engine, targets


def record_prepare_receipt(receipt_dir: Path, deployment, step, grant_id: str | None, fact: dict) -> None:
    prep = deployment.plan.step_inputs["database_prepare"]
    receipt = {
        "operation_id": deployment.operation_id,
        "plan_digest": deployment.plan_digest,
        "step_id": step.step_id,
        "input_digest": step.input_digest,
        "grant_id": grant_id,
        "mode": prep["mode"],
        "database_service": prep["database_service"],
        "rotated_secret_slots": list(prep.get("rotated_secret_slots") or ()),
        "verified_roles": list(fact.get("verified_roles") or ()),
        "status": fact["status"],
        "reason_code": fact.get("reason_code"),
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


def read_prepare_receipt(receipt_dir: Path, deployment, step, grant_id: str | None = None) -> dict | None:
    path = receipt_dir / _RECEIPT_FILENAME
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    prep = deployment.plan.step_inputs["database_prepare"]
    if (
        data.get("operation_id") != deployment.operation_id
        or data.get("plan_digest") != deployment.plan_digest
        or data.get("step_id") != step.step_id
        or data.get("input_digest") != step.input_digest
        or data.get("mode") != prep["mode"]
        or data.get("database_service") != prep["database_service"]
    ):
        return None
    if grant_id is not None and data.get("grant_id") != grant_id:
        return None
    return data


def _apply_postgres_rotation(docker, name: str, admin_user: str, admin_db: str, admin_passwords: list[str], pending: list[_CredentialTarget]) -> None:
    statements: list[str] = []
    for target in pending:
        statements.append(
            sql.SQL(
                "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {user_lit}) THEN "
                "EXECUTE format('ALTER ROLE %I WITH PASSWORD %L', {user_lit}, {pw_lit}); "
                "ELSE RAISE EXCEPTION 'role_missing'; END IF; END $$;"
            )
            .format(user_lit=sql.Literal(target.username), pw_lit=sql.Literal(target.password))
            .as_string()
        )
    script_text = "\n".join(statements) + "\n"
    tried = [pw for pw in dict.fromkeys(admin_passwords) if pw]
    for admin_pw in tried:
        stdin_payload = (admin_pw + "\n" + script_text).encode("utf-8")
        try:
            docker.command(
                "exec", "-i", name, "sh", "-c",
                'IFS= read -r PGPASSWORD; export PGPASSWORD; exec psql -X -h 127.0.0.1 -v ON_ERROR_STOP=1 -U "$1" -d "$2" -f -',
                "sh", admin_user, admin_db,
                input_bytes=stdin_payload,
                timeout=30,
            )
            return
        except RemoteError:
            continue
    # 本机容器可能使用 trust/peer socket 认证，作为备选再次尝试。
    try:
        docker.command(
            "exec", "-i", name, "psql", "-X", "-v", "ON_ERROR_STOP=1",
            "-U", admin_user, "-d", admin_db, "-f", "-",
            input_bytes=script_text.encode("utf-8"),
            timeout=30,
        )
        return
    except RemoteError:
        raise RemoteError("database_prepare_failed") from None


def _apply_mysql_rotation(docker, name: str, admin_passwords: list[str], pending: list[_CredentialTarget]) -> None:
    sql_lines: list[str] = []
    for target in pending:
        pw_lit = _sql_single_quote(target.password)
        if target.username == "root":
            sql_lines.append(f"ALTER USER 'root'@'localhost' IDENTIFIED BY {pw_lit};")
            sql_lines.append(f"ALTER USER IF EXISTS 'root'@'%' IDENTIFIED BY {pw_lit};")
            sql_lines.append(f"ALTER USER IF EXISTS 'root'@'127.0.0.1' IDENTIFIED BY {pw_lit};")
        else:
            user_lit = _sql_single_quote(target.username)
            sql_lines.append(f"ALTER USER IF EXISTS {user_lit}@'%' IDENTIFIED BY {pw_lit};")
            sql_lines.append(f"ALTER USER IF EXISTS {user_lit}@'localhost' IDENTIFIED BY {pw_lit};")
            sql_lines.append(f"ALTER USER IF EXISTS {user_lit}@'127.0.0.1' IDENTIFIED BY {pw_lit};")
    sql_lines.append("FLUSH PRIVILEGES;")
    script_text = "\n".join(sql_lines) + "\n"
    tried = [pw for pw in dict.fromkeys(admin_passwords) if pw]
    for admin_pw in tried:
        stdin_payload = (admin_pw + "\n" + script_text).encode("utf-8")
        try:
            docker.command(
                "exec", "-i", name, "sh", "-c",
                'IFS= read -r MYSQL_PWD; export MYSQL_PWD; bin=$(command -v mariadb || command -v mysql); '
                'exec "$bin" --protocol=tcp -h 127.0.0.1 -u root',
                input_bytes=stdin_payload,
                timeout=30,
            )
            return
        except RemoteError:
            try:
                docker.command(
                    "exec", "-i", name, "sh", "-c",
                    'IFS= read -r MYSQL_PWD; export MYSQL_PWD; bin=$(command -v mariadb || command -v mysql); '
                    'exec "$bin" --protocol=socket -u root',
                    input_bytes=stdin_payload,
                    timeout=30,
                )
                return
            except RemoteError:
                continue
    raise RemoteError("database_prepare_failed")


def execute(backend, deployment, step, *, grant_id: str | None = None) -> dict:
    """执行 database_prepare 步骤（init 首装建库或 rotate 密码轮换）。"""
    plan = deployment.plan
    prep = plan.step_inputs["database_prepare"]
    mode = prep["mode"]
    database = prep["database_service"]
    if database not in plan.normalized_spec.services:
        raise RemoteError("database_prepare_failed")
    prep_services = required_services(deployment)
    backend._ensure_bundle_inputs(deployment, grant_id, services=prep_services)
    backend.check_local_gate()

    receipt_dir = private_directory(backend.directory / deployment.operation_id)
    name = plan.binding.namespace + "-" + database

    if mode == "init":
        containers.verify_images(
            backend.docker,
            plan.step_inputs["service_update"],
            (database,),
            local_tags=archive_receipts.local_tags(deployment),
        )
        containers.prepare_storage(backend.docker, deployment, backend.revision, backend.resources.authorize_network)
        desired_env = backend._environment(deployment, database)
        cfg_files, sec_files = backend._service_file_inputs(deployment, database)
        precomputed = containers.materialize_readonly_files(
            backend.directory, deployment, database, cfg_files, sec_files, backend.revision,
            docker=backend.docker, fallback_digests=getattr(backend, "_fallback_digests", None),
        )
        existing = any("/" + name in item["Names"] for item in containers.inventory(backend.docker, deployment))
        if not existing:
            containers.create_service(
                backend.docker, backend.resources, deployment, database,
                desired_env, backend.revision, precomputed_readonly=precomputed,
            )
        db_spec = plan.normalized_spec.services[database]
        condition = "service_healthy" if (db_spec.healthcheck and not db_spec.healthcheck.disable) else "service_started"
        actual = containers.wait_ready(
            backend.docker, name, condition=condition,
            deadline=time.monotonic() + min(120, int(step.max_runtime_seconds)),
            failure="remote_database_readiness_unresolved",
        )
        containers.check_database_mount(backend.docker, plan, actual)

        targets = _collect_init_targets(desired_env)
        deadline = time.monotonic() + 20
        verified: list[str] = []
        while True:
            missing = [item for item in targets if not verify_tcp_credential(backend.docker, name, item)]
            if not missing:
                verified = [item.username for item in targets]
                break
            if time.monotonic() >= deadline:
                fact = {"status": "failed_known", "reason_code": "database_credentials_unverified", "verified_roles": []}
                record_prepare_receipt(receipt_dir, deployment, step, grant_id, fact)
                raise RemoteError("database_credentials_unverified")
            time.sleep(1)

        fact = {
            "status": "succeeded",
            "mode": "init",
            "database_service": database,
            "verified_roles": verified,
        }
        record_prepare_receipt(receipt_dir, deployment, step, grant_id, fact)
        return fact

    if mode == "rotate":
        try:
            actual = backend.docker.inspect(name)
        except RemoteError:
            raise RemoteError("database_prepare_failed") from None
        if not (actual.get("State") or {}).get("Running"):
            raise RemoteError("database_prepare_failed")
        containers.check_database_mount(backend.docker, plan, actual)

        current_env = dict(
            item.split("=", 1) for item in ((actual.get("Config") or {}).get("Env") or ()) if "=" in item
        )
        desired_env = backend._environment(deployment, database)
        engine, targets = _collect_rotate_targets(backend, deployment, database, current_env, desired_env, prep_services)
        if engine is None or not targets:
            raise RemoteError("database_prepare_failed")

        # 幂等预检：先用新密码走 TCP 127.0.0.1 验证是否已生效。
        pending = [item for item in targets if not verify_tcp_credential(backend.docker, name, item)]
        if pending:
            try:
                if engine == "postgresql":
                    admin_user = current_env.get("POSTGRES_USER") or desired_env.get("POSTGRES_USER") or "postgres"
                    admin_db = current_env.get("POSTGRES_DB") or desired_env.get("POSTGRES_DB") or admin_user
                    admin_passwords = [
                        current_env.get("POSTGRES_PASSWORD") or "",
                        desired_env.get("POSTGRES_PASSWORD") or "",
                    ]
                    _apply_postgres_rotation(backend.docker, name, admin_user, admin_db, admin_passwords, pending)
                elif engine == "mysql":
                    admin_passwords = [
                        current_env.get("MYSQL_ROOT_PASSWORD") or current_env.get("MARIADB_ROOT_PASSWORD") or "",
                        desired_env.get("MYSQL_ROOT_PASSWORD") or desired_env.get("MARIADB_ROOT_PASSWORD") or "",
                    ]
                    _apply_mysql_rotation(backend.docker, name, admin_passwords, pending)
                else:
                    raise RemoteError("database_prepare_failed")
            except RemoteError:
                fact = {"status": "failed_known", "reason_code": "database_prepare_failed", "verified_roles": []}
                record_prepare_receipt(receipt_dir, deployment, step, grant_id, fact)
                raise

        # 强制逐角色用新密码走 TCP 127.0.0.1 验证连通后才落盘成功回执。
        for item in targets:
            if not verify_tcp_credential(backend.docker, name, item):
                fact = {"status": "failed_known", "reason_code": "database_credentials_unverified", "verified_roles": []}
                record_prepare_receipt(receipt_dir, deployment, step, grant_id, fact)
                raise RemoteError("database_credentials_unverified")

        fact = {
            "status": "succeeded",
            "mode": "rotate",
            "database_service": database,
            "rotated_secret_slots": list(prep.get("rotated_secret_slots") or ()),
            "verified_roles": [item.username for item in targets],
        }
        record_prepare_receipt(receipt_dir, deployment, step, grant_id, fact)
        return fact

    raise RemoteError("database_prepare_failed")


def query(backend, deployment, step, *, grant_id: str | None = None) -> dict:
    """重查 database_prepare：必须回执一致、数据库运行且实测全部新密码 TCP 连通才返回 succeeded。"""
    plan = deployment.plan
    prep = plan.step_inputs["database_prepare"]
    database = prep["database_service"]
    receipt = read_prepare_receipt(backend.directory / deployment.operation_id, deployment, step, grant_id=grant_id)
    if receipt is None:
        return {"status": "unknown"}
    if receipt["status"] == "failed_known":
        return {
            "status": "failed_known",
            "reason_code": receipt.get("reason_code") or "database_prepare_failed",
        }
    if receipt["status"] != "succeeded":
        return {"status": "unknown"}

    name = plan.binding.namespace + "-" + database
    try:
        actual = backend.docker.inspect(name)
        if not (actual.get("State") or {}).get("Running"):
            return {"status": "unknown"}
        containers.check_database_mount(backend.docker, plan, actual)
    except RemoteError:
        return {"status": "unknown"}

    prep_services = required_services(deployment)
    if not backend.has_managed_inputs(deployment, services=prep_services):
        return {"status": "unknown"}
    try:
        desired_env = backend._environment(deployment, database)
        if prep["mode"] == "init":
            targets = _collect_init_targets(desired_env)
        else:
            current_env = dict(
                item.split("=", 1) for item in ((actual.get("Config") or {}).get("Env") or ()) if "=" in item
            )
            _, targets = _collect_rotate_targets(backend, deployment, database, current_env, desired_env, prep_services)
    except RemoteError:
        return {"status": "unknown"}

    if any(not verify_tcp_credential(backend.docker, name, item) for item in targets):
        return {"status": "unknown"}

    return {
        "status": "succeeded",
        "mode": prep["mode"],
        "database_service": database,
        "verified_roles": [item.username for item in targets],
    }
