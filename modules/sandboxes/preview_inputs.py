"""仅为本次候选预览或人工测试装配参数、临时凭据和专用测试文件。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import secrets
from typing import Annotated

from pydantic import Field, TypeAdapter, ValidationError

from modules.delivery.compose_fields import validate_parameter_value
from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p1.environment_secrets import MAX_CONFIG_FILE_BYTES, MAX_SECRET_BYTES

_TestFilename = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")]


class _PreviewFiles(Contract):
    secrets: dict[Identifier, _TestFilename] = Field(default_factory=dict)
    config_files: dict[Identifier, _TestFilename] = Field(default_factory=dict)


_TEST_INPUTS = TypeAdapter(dict[Identifier, dict[Identifier, _PreviewFiles]])


def _load_test_files(record, release_spec):
    """只读安装清单中为该项目、该候选指定的同目录文件。仓库和请求都不提供路径。"""
    source = os.environ.get("CLOUDHELM_PREVIEW_TEST_INPUTS_FILE")
    if not source or not (release_spec.secret_reference_contract or release_spec.config_file_contract):
        return {}, {}
    path = Path(source)
    if not path.is_absolute():
        raise ValueError("preview_test_inputs_invalid")
    try:
        index = _TEST_INPUTS.validate_json(path.read_text(encoding="utf-8"))
        files = index.get(record.project_id, {}).get(record.candidate_id)
        if files is None:
            return {}, {}
        if (files.secrets.keys() - release_spec.secret_reference_contract.keys()
                or files.config_files.keys() - release_spec.config_file_contract.keys()):
            raise ValueError("preview_test_inputs_invalid")

        def read_file(name, limit):
            target = path.with_name(name)
            if target == path or target.is_symlink() or not target.is_file():
                raise ValueError("preview_test_file_unavailable")
            with target.open("rb") as stream:
                data = stream.read(limit + 1)
            if not data or len(data) > limit:
                raise ValueError("preview_test_file_invalid")
            return data

        return (
            {key: read_file(name, MAX_SECRET_BYTES) for key, name in files.secrets.items()},
            {key: read_file(name, MAX_CONFIG_FILE_BYTES) for key, name in files.config_files.items()},
        )
    except (OSError, ValidationError, UnicodeError):
        raise ValueError("preview_test_inputs_invalid") from None


def _parameter_env(release_spec, parameters):
    """只把声明过的普通参数传给指定服务，缺值时不替用户编造。"""
    if parameters.keys() - release_spec.parameter_contract.keys():
        raise ValueError("preview_parameter_undeclared")
    if any("secret://" in value for spec in release_spec.services.values() for value in spec.environment.values()):
        raise ValueError("preview_parameters_contain_secret")

    def invalid_parameter(path, code):
        raise ValueError("preview_parameter_invalid")

    runtime_env: dict[str, dict[str, str]] = {}
    for name, slot in release_spec.parameter_contract.items():
        value = parameters.get(name, slot.default)
        if value is None:
            raise ValueError("preview_parameter_required")
        if "secret://" in value:
            raise ValueError("preview_parameters_contain_secret")
        validate_parameter_value(slot, value, f"$.parameters.{name}", invalid_parameter)
        for service in slot.services:
            runtime_env.setdefault(service, {})[name] = value
    return runtime_env


def _synthesize_connection_url(slot_name, slot, release_spec, runtime_env, definition, supplied) -> str:
    """仅为当前预览内的数据库或缓存服务生成临时连接串。"""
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
    upper_name = slot_name.upper()
    wants_redis = "REDIS" in upper_name or "VALKEY" in upper_name
    wants_mysql = "MYSQL" in upper_name or "MARIADB" in upper_name

    for dep in candidates:
        dep_spec = release_spec.services[dep]
        dep_env = dict(dep_spec.environment) | runtime_env.get(dep, {})
        # 生成连接串不能把只授予数据库服务的测试凭据转交给调用方。
        if any(not target_set.issubset(release_spec.secret_reference_contract[key].services)
               for key in supplied.keys() & dep_env.keys()):
            continue
        image_lower = dep_spec.image.lower()
        if any(name in image_lower for name in ("redis", "valkey")) or "REDIS_PASSWORD" in dep_env:
            if wants_redis or "CACHE" in upper_name:
                password = dep_env.get("REDIS_PASSWORD")
                auth = f":{password}@" if password else ""
                return f"redis://{auth}{dep}:6379/0"
            continue
        if wants_redis:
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
            password = (dep_env.get("MYSQL_PASSWORD") or dep_env.get("MARIADB_PASSWORD")
                        or dep_env.get("MYSQL_ROOT_PASSWORD") or dep_env.get("MARIADB_ROOT_PASSWORD"))
            if not password:
                password = secrets.token_hex(24)
                runtime_env.setdefault(dep, {})["MYSQL_ROOT_PASSWORD"] = password
            return f"mysql://{user}:{password}@{dep}:3306/{dbname}"
    raise ValueError("preview_test_secret_required")


def _secret_inputs(release_spec, supplied, runtime_env, definition, *, materialize):
    secret_files: dict[str, list[dict]] = {}
    deferred_urls = []
    for name, slot in release_spec.secret_reference_contract.items():
        content = supplied.get(name)
        if slot.kind == "file":
            if materialize and content is None:
                raise ValueError("preview_test_secret_required")
            for service in slot.services:
                secret_files.setdefault(service, []).append({
                    "target": slot.target, "content": content, "mode": slot.mode,
                })
        elif materialize:
            if content is not None:
                try:
                    value = content.decode("utf-8").rstrip("\r\n")
                except UnicodeDecodeError:
                    raise ValueError("preview_test_file_invalid") from None
                if not value or "\x00" in value or "secret://" in value:
                    raise ValueError("preview_test_file_invalid")
            elif name.upper().endswith(("_URL", "_URI", "_DSN")):
                deferred_urls.append((name, slot))
                continue
            else:
                value = secrets.token_hex(24)
            for service in slot.services:
                runtime_env.setdefault(service, {})[name] = value
    for name, slot in deferred_urls:
        value = _synthesize_connection_url(name, slot, release_spec, runtime_env, definition, supplied)
        for service in slot.services:
            runtime_env.setdefault(service, {})[name] = value
    return secret_files


def preview_runtime_inputs(record, release_spec, definition, payload, *, materialize):
    parameters = definition.preview.parameters | payload.get("parameters", {})
    runtime_env = _parameter_env(release_spec, parameters)
    if materialize:
        supplied, configs = _load_test_files(record, release_spec)
        # 记录启动时的文件摘要。后续核对或停止只需恢复挂载清单，不再读测试文件。
        manifest = {
            kind: {name: hashlib.sha256(content).hexdigest() for name, content in data.items()}
            for kind, data in (("secrets", supplied), ("config_files", configs)) if data
        }
        if "test_inputs" in payload and payload["test_inputs"] != manifest:
            raise ValueError("preview_test_inputs_changed")
    else:
        manifest = payload.get("test_inputs", {})
        supplied, configs = {}, dict.fromkeys(manifest.get("config_files", {}))

    secret_files = _secret_inputs(release_spec, supplied, runtime_env, definition, materialize=materialize)
    config_files: dict[str, list[dict]] = {}
    for name, slot in release_spec.config_file_contract.items():
        if name not in configs:
            if slot.required and materialize:
                raise ValueError("preview_config_file_unavailable")
            continue
        for service in slot.services:
            config_files.setdefault(service, []).append({
                "target": slot.target, "content": configs[name], "mode": slot.mode,
            })
    return runtime_env, secret_files, config_files, manifest
