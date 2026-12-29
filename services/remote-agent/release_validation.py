"""在开发 Runner 的独立资源组中执行通用发布前验收，不连接远端目标。"""

from __future__ import annotations

import hashlib
import http.client
import os
import secrets
import time
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from json import JSONDecodeError
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

from modules.artifacts.content_store import ArtifactStore
from modules.common.errors import TaskBoundaryError
from modules.common.text_safety import safe_context_text
from modules.compose.compose import ComposeParseError, bind_environment_config
from modules.releases.node_runtime import runtime_recipe
from modules.execution.resource_envelopes import RUNTIME_BYTES
from modules.workflow.hooks import register_hook

from . import archive_receipts, archives, containers
from .backend import Backend
from .docker_io import Docker, _Connection
from .ledger import RemoteError
from .migration import POSTCHECKS

_DIAGNOSTIC_SCHEMA_REVISION = "release-validation-diagnostic-r1"
_MAX_DIAGNOSTIC_SERVICES = 8
_MAX_SERVICE_LOG_BYTES = 3072
_MAX_SERVICE_ERROR_CHARS = 512
_LOG_READ_LIMIT = 131_072
_REDACTED = "[REDACTED]"

_STEP_LABELS: dict[str, str] = {
    "preflight": "准备验证环境",
    "validate": "校验验证配方",
    "artifact_prepare": "加载镜像制品",
    "runtime_input_check": "核对运行配置与镜像",
    "database_prepare": "准备数据库与凭据",
    "database_migrate": "执行数据库迁移",
    "service_update": "启动服务容器",
    "health_verify": "健康与运行验证",
    "cleanup": "清理验证资源",
}

_REASON_LABELS: dict[str, str] = {
    "remote_health_failed": "服务健康检查未通过",
    "remote_service_failed": "服务容器启动或运行失败",
    "remote_service_update_failed": "服务容器启动或更新失败",
    "remote_migration_command_failed": "数据库迁移命令执行失败",
    "database_migration_version_mismatch": "迁移后数据库版本与预期不一致",
    "database_prepare_failed": "数据库准备失败",
    "database_credentials_unverified": "数据库凭据校验未通过",
    "remote_database_readiness_unresolved": "等待数据库就绪超时",
    "remote_database_secret_scope_invalid": "数据库连接配置或密钥范围无效",
    "remote_secret_reference_unavailable": "缺少必需的测试密钥引用",
    "remote_config_file_unavailable": "缺少必需的测试配置文件",
    "remote_secret_file_permissions_invalid": "机密文件权限不符合安全要求",
    "remote_secret_mount_ownership_unverified": "无法核实机密文件挂载属主",
    "remote_loaded_image_identity_mismatch": "加载后的镜像摘要与构建记录不一致",
    "remote_archive_deadline_exceeded": "加载镜像归档超时",
    "remote_docker_request_unresolved": "容器引擎执行请求失败",
    "remote_docker_connection_unresolved": "无法连接容器引擎",
    "remote_docker_command_unresolved": "容器命令执行失败或超时",
    "remote_recipe_unsupported": "编排配置不受支持",
    "release_validation_step_unconfirmed": "验证步骤未通过",
    "release_validation_service_unconfirmed": "服务容器未进入预期运行状态",
    "release_validation_health_incomplete": "健康检查持续时长或采样次数未达要求",
    "release_validation_migration_unconfirmed": "数据库迁移结果未能确认通过",
    "release_validation_state_changed": "验证过程中运行状态出现预期外变动",
    "release_validation_cleanup_unconfirmed": "验证资源清理结果尚未确认",
    "release_validation_resource_mismatch": "验证资源配额与宿主预留额度不一致",
    "release_validation_disk_exhausted": "验证临时磁盘剩余空间不足",
}


class _RunnerBudget:
    def __init__(self, resources, group, storage):
        self.resources, self.group, self.storage = resources, group, storage
        self.parent = group.unit
        self.mount = storage.admission.directory.parent
        self.initial_free = self._free()
        self.runtime_bytes = RUNTIME_BYTES

    def _free(self):
        stat = os.statvfs(self.mount)
        return stat.f_bavail * stat.f_frsize

    def verify(self, requested):
        allocation = self.group.request.resources
        if requested != allocation.hard_limits:
            raise RemoteError("release_validation_resource_mismatch")
        self.resources.application.check_start(allocation.identity.reservation_id)
        self.storage.observe()
        self.group.observe()
        free = self._free()
        remaining = requested.disk_bytes - self.runtime_bytes - max(0, self.initial_free - free)
        if min(free, remaining) <= 0:
            raise RemoteError("release_validation_disk_exhausted")
        return {"available_bytes": min(free, remaining)}

    def authorize_network(self, network_id, namespace):
        self.group.authorize_network(network_id)


class _RunnerDocker(Docker):
    def __init__(self, directory, group):
        super().__init__(directory, group.socket)
        self.group = group

    def api(self, method, path, payload=None, **kwargs):
        if method == "POST" and path == "/networks/create":
            payload["Labels"]["cloudhelm.resource-binding"] = self.group.binding
        return super().api(method, path, payload, **kwargs)


class _WorkArea:
    """观察服务时只承认本次已登记启动意图的步骤。"""

    def __init__(self, directory, operation_id):
        self.directory, self.operation_id = directory, operation_id
        self.intents = {}

    def step(self, operation, step):
        if operation != self.operation_id or step not in self.intents:
            return None
        return {"operation": operation, "step": step, "digest": self.intents[step]}


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _match_canonical_payload(expected_sha: str | None, slot: str, target: str, *, is_secret: bool) -> bytes | None:
    if not expected_sha:
        return None
    candidates = [
        b"",
        b"\n",
        b"{}",
        b"{}\n",
        b"# validation\n",
        f"# validation {slot}\n".encode("utf-8"),
        f"# cloudhelm validation {slot}\n".encode("utf-8"),
        f"validation-secret:{slot}\n".encode("utf-8"),
        b"validation-secret\n",
    ]
    for item in candidates:
        if _sha256(item) == expected_sha:
            return item
    return None


def _default_file_bytes(slot: str, target: str, *, is_secret: bool) -> bytes:
    if is_secret:
        return f"cloudhelm-validation-{slot}-{secrets.token_urlsafe(24)}\n".encode("utf-8")
    if target.endswith(".json"):
        return b"{}\n"
    if target.endswith((".yaml", ".yml")):
        return b"validation: true\n"
    return f"# cloudhelm release validation config for {slot}\n".encode("utf-8")


class _LocalBackend(Backend):
    """动态遍历发布契约并合成合法测试密钥与配置文件的本地验收执行后端。"""

    def __init__(self, ledger, docker, resources, store, deployment):
        super().__init__(ledger, docker, resources, store)
        self._env_by_ref: dict[str, str] = {}
        self._env_by_slot: dict[str, str] = {}
        self._secret_files: dict[str, bytes] = {}
        self._config_files: dict[str, bytes] = {}
        self._fallback_digests: dict[str, str] = {}
        self._synthesize_validation_inputs(deployment)

    def _detect_db_context(self, plan) -> tuple[str | None, str, str, str]:
        db_role = containers.database_service(plan)
        services = plan.normalized_spec.services
        if db_role is None:
            for role, spec in services.items():
                env = spec.environment
                if any(k in env for k in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
                                          "MYSQL_DATABASE", "MYSQL_ROOT_PASSWORD", "MARIADB_ROOT_PASSWORD")):
                    db_role = role
                    break
        if db_role is None or db_role not in services:
            return None, "postgres", "app", "postgresql"
        env = services[db_role].environment
        if any(k in env for k in ("MYSQL_DATABASE", "MYSQL_USER", "MYSQL_ROOT_PASSWORD",
                                  "MARIADB_DATABASE", "MARIADB_USER", "MARIADB_ROOT_PASSWORD")) and "POSTGRES_USER" not in env:
            user = env.get("MYSQL_USER") or env.get("MARIADB_USER") or "root"
            db_name = env.get("MYSQL_DATABASE") or env.get("MARIADB_DATABASE") or "app"
            return db_role, user, db_name, "mysql"
        user = env.get("POSTGRES_USER") or "postgres"
        db_name = env.get("POSTGRES_DB") or user
        return db_role, user, db_name, "postgresql"

    def _synthesize_env_value(
        self,
        slot_name: str,
        env_key: str,
        *,
        db_role: str | None,
        db_user: str,
        db_name: str,
        db_kind: str,
        db_password: str,
        redis_host: str | None,
    ) -> str:
        upper = env_key.upper()
        if upper in {"DATABASE_URL", "DB_URL", "SQLALCHEMY_DATABASE_URI", "POSTGRES_URL", "MYSQL_URL"} or upper.endswith("_DATABASE_URL"):
            if db_kind == "mysql" and db_role is not None:
                return f"mysql+pymysql://{db_user}:{db_password}@{db_role}:3306/{db_name}"
            host = db_role or "127.0.0.1"
            return f"postgresql+psycopg://{db_user}:{db_password}@{host}:5432/{db_name}"
        if upper in {"REDIS_URL", "CELERY_BROKER_URL"} or upper.endswith("_REDIS_URL"):
            host = redis_host or "127.0.0.1"
            return f"redis://{host}:6379/0"
        if upper.endswith(("_URL", "_URI", "_ENDPOINT")):
            return f"https://validation.local/{slot_name.lower()}"
        return secrets.token_urlsafe(24)

    def _synthesize_validation_inputs(self, deployment) -> None:
        plan = deployment.plan
        runtime = deployment.manifest.runtime
        config = plan.configuration.configuration
        secret_digests = plan.configuration.secret_digests
        db_role, db_user, db_name, db_kind = self._detect_db_context(plan)
        redis_host = next((role for role in plan.normalized_spec.services if "redis" in role.lower()), None)
        db_password = secrets.token_urlsafe(24)

        # 第一遍：优先为数据库密码槽生成稳定测试口令，供 DATABASE_URL 一致拼接。
        db_pw_slots = {"POSTGRES_PASSWORD", "MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "MARIADB_ROOT_PASSWORD", "MARIADB_PASSWORD"}
        for slot_name, slot in runtime.secret_reference_contract.items():
            if slot.kind != "env":
                continue
            env_key = slot.target.removeprefix("environment.")
            if env_key in db_pw_slots or slot_name in db_pw_slots:
                self._env_by_slot[slot_name] = db_password
                if ref := config.secret_refs.get(slot_name):
                    self._env_by_ref[ref] = db_password

        # 第二遍：覆盖全部声明的 env/file 密钥槽。
        for slot_name, slot in runtime.secret_reference_contract.items():
            ref = config.secret_refs.get(slot_name)
            if slot.kind == "env":
                if slot_name not in self._env_by_slot:
                    env_key = slot.target.removeprefix("environment.")
                    val = self._synthesize_env_value(
                        slot_name, env_key,
                        db_role=db_role, db_user=db_user, db_name=db_name,
                        db_kind=db_kind, db_password=db_password, redis_host=redis_host,
                    )
                    self._env_by_slot[slot_name] = val
                if ref:
                    self._env_by_ref[ref] = self._env_by_slot[slot_name]
            else:
                expected_sha = secret_digests.get(slot_name)
                data = _match_canonical_payload(expected_sha, slot_name, slot.target, is_secret=True)
                if data is None:
                    data = _default_file_bytes(slot_name, slot.target, is_secret=True)
                self._secret_files[slot_name] = data
                actual_sha = _sha256(data)
                if actual_sha != expected_sha:
                    self._fallback_digests[f"secret:{slot_name}"] = actual_sha

        # 遍历全部已声明或已绑定的机密文件挂载与环境配置文件挂载。
        for mounts in plan.normalized_spec.secret_file_mounts.values():
            for mount in mounts:
                if mount.slot not in self._secret_files:
                    expected_sha = secret_digests.get(mount.slot)
                    data = _match_canonical_payload(expected_sha, mount.slot, mount.target, is_secret=True)
                    if data is None:
                        data = _default_file_bytes(mount.slot, mount.target, is_secret=True)
                    self._secret_files[mount.slot] = data
                    actual_sha = _sha256(data)
                    if actual_sha != expected_sha:
                        self._fallback_digests[f"secret:{mount.slot}"] = actual_sha

        for slot_name, slot in runtime.config_file_contract.items():
            file_ref = config.config_files.get(slot_name)
            expected_sha = file_ref.content_sha256 if file_ref is not None else None
            data = _match_canonical_payload(expected_sha, slot_name, slot.target, is_secret=False)
            if data is None:
                data = _default_file_bytes(slot_name, slot.target, is_secret=False)
            self._config_files[slot_name] = data
            actual_sha = _sha256(data)
            if actual_sha != expected_sha:
                self._fallback_digests[f"config:{slot_name}"] = actual_sha

        for mounts in plan.normalized_spec.config_file_mounts.values():
            for mount in mounts:
                if mount.slot not in self._config_files:
                    data = _match_canonical_payload(mount.content_sha256, mount.slot, mount.target, is_secret=False)
                    if data is None:
                        data = _default_file_bytes(mount.slot, mount.target, is_secret=False)
                    self._config_files[mount.slot] = data
                    actual_sha = _sha256(data)
                    if actual_sha != mount.content_sha256:
                        self._fallback_digests[f"config:{mount.slot}"] = actual_sha

    def has_managed_inputs(self, deployment, *, services=None) -> bool:
        return True

    def validation_secret_values(self) -> tuple[str, ...]:
        """返回本次验证合成的敏感口令文本，供日志采集做额外脱敏剔除。"""
        values: set[str] = set()
        for raw in (*self._env_by_slot.values(), *self._env_by_ref.values()):
            if isinstance(raw, str) and len(raw) >= 6:
                values.add(raw)
        for blob in self._secret_files.values():
            try:
                decoded = blob.decode("utf-8").strip()
            except UnicodeDecodeError:
                continue
            if len(decoded) >= 6:
                values.add(decoded)
        return tuple(sorted(values, key=len, reverse=True))

    def _environment(self, deployment, role: str) -> dict[str, str]:
        result = dict(deployment.plan.normalized_spec.services[role].environment)
        secret_refs = deployment.plan.configuration.configuration.secret_refs
        for env_key, slot_name in self._service_env_secret_slots(deployment, role).items():
            ref = secret_refs.get(slot_name)
            if slot_name in self._env_by_slot:
                result[env_key] = self._env_by_slot[slot_name]
            elif ref and ref in self._env_by_ref:
                result[env_key] = self._env_by_ref[ref]
            else:
                raise RemoteError("remote_secret_reference_unavailable")
        return result

    def _service_file_inputs(self, deployment, role: str) -> tuple[dict[str, bytes], dict[str, bytes]]:
        config_files = {
            mount.slot: self._config_files[mount.slot]
            for mount in deployment.plan.normalized_spec.config_file_mounts.get(role, ())
            if mount.slot in self._config_files
        }
        secret_files = {
            mount.slot: self._secret_files[mount.slot]
            for mount in deployment.plan.normalized_spec.secret_file_mounts.get(role, ())
            if mount.slot in self._secret_files
        }
        return config_files, secret_files

    def validate(self, deployment):
        plan = deployment.plan
        try:
            expected = bind_environment_config(deployment.manifest.runtime, plan.configuration.configuration)
            if expected != plan.normalized_spec:
                raise RemoteError("remote_recipe_unsupported")
        except ComposeParseError:
            raise RemoteError("remote_recipe_unsupported") from None
        # 本地单制品无库验证可能使用简化 step_inputs，其余情况走标准配方核对。
        if "order" in (plan.step_inputs.get("service_update") or {}):
            super().validate(deployment)
            return
        if self.current is None or self.current.operation_id != deployment.operation_id:
            self.last_state = None
        self.current = deployment
        self.check_current(deployment)

    def check_current(self, deployment):
        # 本机权限、租期和资源由 Runner 预留控制，不签发远端部署许可。
        self.check_local_gate()
        if self.last_state is not None and self.observe(deployment) != self.last_state:
            raise RemoteError("release_validation_state_changed")

    def download(self, operation, artifact, output, *, resume_offset, work_deadline):
        if operation != self.current.operation_id:
            raise RemoteError("release_validation_operation_mismatch")
        with self.channel.open_archive(artifact.storage_id) as source:
            source.seek(resume_offset)
            while block := source.read(1024 * 1024):
                if time.monotonic() >= work_deadline:
                    raise RemoteError("remote_archive_deadline_exceeded")
                output.write(block)

    def _artifacts(self, deployment, step, *, grant_id=None):
        directory = self.directory / deployment.operation_id
        directory.mkdir(mode=0o700, exist_ok=True)
        deadline = time.monotonic() + step.max_runtime_seconds

        def available():
            if time.monotonic() >= deadline:
                raise RemoteError("remote_archive_deadline_exceeded")
            return self.resources.verify(deployment.plan.configuration.resources)

        facts = archives.prepare(
            self, self.docker, deployment, directory,
            check_resources=available, work_deadline=deadline,
        )
        available()
        return {"status": "succeeded", "archives": facts}

    def _probe(self, deployment, *, deadline=None, restart_baseline=None):
        health = deployment.plan.step_inputs["health_verify"]
        # 若单制品无库配方仅提供 path 而未提供 probes，则就地构造标准 HTTP 探针。
        if not health.get("probes") and health.get("path"):
            role = health["required_services"][0]
            ports = deployment.plan.normalized_spec.services[role].ports
            target_port = ports[0].target if ports else 80
            original = health.get("probes")
            health["probes"] = [{
                "service": role,
                "kind": "http",
                "port": target_port,
                "path": health["path"],
                "status_min": 200,
                "status_max": 399,
                "timeout_seconds": 5,
            }]
            try:
                return super()._probe(deployment, deadline=deadline, restart_baseline=restart_baseline)
            finally:
                if original is None:
                    health.pop("probes", None)
                else:
                    health["probes"] = original
        return super()._probe(deployment, deadline=deadline, restart_baseline=restart_baseline)


def _is_docker_multiplexed_stream(data: bytes) -> bool:
    if not data:
        return False
    offset = 0
    frames = 0
    total = len(data)
    while offset < total:
        if offset + 8 > total:
            return False
        stream_id = data[offset]
        if stream_id not in (0, 1, 2) or data[offset + 1 : offset + 4] != b"\x00\x00\x00":
            return False
        size = int.from_bytes(data[offset + 4 : offset + 8], "big")
        offset += 8
        if size == 0 and offset == total:
            return frames > 0
        if offset + size > total:
            return total >= _LOG_READ_LIMIT and stream_id in (1, 2)
        offset += size
        frames += 1
        if frames >= 8:
            return True
    return frames > 0


def _decode_docker_log_bytes(raw: bytes, *, is_tty: bool | None = None) -> str:
    if not raw:
        return ""
    if is_tty is True or not _is_docker_multiplexed_stream(raw):
        return raw.decode("utf-8", errors="replace").replace("\x00", "")
    out = bytearray()
    offset = 0
    total = len(raw)
    while offset + 8 <= total:
        stream_id = raw[offset]
        if stream_id not in (0, 1, 2) or raw[offset + 1 : offset + 4] != b"\x00\x00\x00":
            out.extend(raw[offset:])
            break
        size = int.from_bytes(raw[offset + 4 : offset + 8], "big")
        offset += 8
        if offset + size > total:
            out.extend(raw[offset:])
            break
        out.extend(raw[offset : offset + size])
        offset += size
    return bytes(out).decode("utf-8", errors="replace").replace("\x00", "")


def _redact_diagnostic_text(text: str, secret_values: Iterable[str] = ()) -> str:
    cleaned = text.replace("\x00", "")
    for secret in secret_values:
        if isinstance(secret, str) and len(secret) >= 6 and secret in cleaned:
            cleaned = cleaned.replace(secret, _REDACTED)
    return safe_context_text(cleaned)


def _truncate_utf8_tail(text: str, max_bytes: int = _MAX_SERVICE_LOG_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    prefix = "...(已截断前面日志)\n".encode("utf-8")
    budget = max(0, max_bytes - len(prefix))
    tail = encoded[-budget:] if budget else b""
    start = 0
    while start < len(tail) and (tail[start] & 0xC0) == 0x80:
        start += 1
    return (prefix + tail[start:]).decode("utf-8", errors="ignore")


def _read_container_logs_tail(
    docker,
    container_id: str,
    *,
    is_tty: bool | None = None,
    secret_values: Iterable[str] = (),
) -> str:
    raw = b""
    path = f"/containers/{quote(str(container_id), safe='')}/logs?stdout=1&stderr=1&tail=40"
    try:
        endpoint = getattr(docker, "endpoint", None)
        if endpoint:
            with closing(_Connection(endpoint)) as conn:
                conn.timeout = 5
                conn.request("GET", path)
                resp = conn.getresponse()
                if resp.status == 200:
                    raw = resp.read(_LOG_READ_LIMIT)
        elif callable(getattr(docker, "read_logs", None)):
            fetched = docker.read_logs(container_id, tail=40)
            raw = fetched.encode("utf-8") if isinstance(fetched, str) else bytes(fetched or b"")
    except Exception:
        return ""
    if not raw:
        return ""
    decoded = _decode_docker_log_bytes(raw, is_tty=is_tty).strip()
    if not decoded:
        return ""
    redacted = _redact_diagnostic_text(decoded, secret_values)
    return _truncate_utf8_tail(redacted, _MAX_SERVICE_LOG_BYTES)


def _resolve_container_service(item: dict[str, Any], namespace: str, roles: tuple[str, ...]) -> str:
    labels = item.get("Labels") or {}
    for key in ("cloudhelm.service", "cloudhelm.migration_service"):
        val = labels.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:128]
    item_names = set(item.get("Names") or ())
    for role in roles:
        if "/" + namespace + "-" + role in item_names:
            return role[:128]
    prefix = "/" + namespace + "-"
    for name in sorted(item_names):
        if isinstance(name, str) and name.startswith(prefix):
            return name.removeprefix(prefix)[:128] or "unknown"
    return str(item.get("Id") or "unknown")[:12]


def _container_priority(entry: dict[str, Any]) -> tuple[int, str]:
    unhealthy = (
        entry["oom_killed"]
        or entry["state"] not in {"running", "completed"}
        or (entry["exit_code"] is not None and entry["exit_code"] != 0)
        or entry["health_status"] == "unhealthy"
        or bool(entry["error"])
    )
    return (0 if unhealthy else 1, entry["service"])


def _build_diagnostic_summary(
    *,
    failed_step: str,
    step_label: str,
    reason_code: str,
    underlying_reason_code: str | None,
    extra_summary: str | None,
    services: list[dict[str, Any]],
) -> str:
    cause_code = underlying_reason_code or reason_code
    cause_text = _REASON_LABELS.get(cause_code) or _REASON_LABELS.get(reason_code) or cause_code
    highlights: list[str] = []
    for svc in services:
        role = svc["service"]
        if svc["oom_killed"]:
            code_part = f"，退出码 {svc['exit_code']}" if svc["exit_code"] is not None else ""
            highlights.append(f"容器 {role} 发生内存溢出（OOMKilled{code_part}）")
        elif svc["state"] != "running":
            code_part = f"（退出码 {svc['exit_code']}）" if svc["exit_code"] is not None else ""
            highlights.append(f"容器 {role} 当前状态 {svc['state']}{code_part}")
        elif svc["health_status"] and svc["health_status"] != "healthy":
            highlights.append(f"容器 {role} 健康状态 {svc['health_status']}")
        elif svc["error"]:
            highlights.append(f"容器 {role} 报错：{svc['error'][:100]}")
        if len(highlights) >= 2:
            break
    parts = [f"在「{step_label}」步骤失败（{cause_text}）"]
    if highlights:
        parts.append("，".join(highlights))
    if extra_summary:
        parts.append(extra_summary)
    summary = "，".join(parts) + "。"
    return summary[:480]


def _collect_failure_diagnostic(
    docker,
    deployment,
    *,
    failed_step: str,
    reason_code: str,
    underlying_reason_code: str | None = None,
    extra_summary: str | None = None,
    secret_values: Iterable[str] = (),
) -> dict[str, Any]:
    """在清理验证容器前采集脱敏后的容器状态与末尾日志，绝不抛出异常阻断清理。"""
    step_key = failed_step if isinstance(failed_step, str) and failed_step else "preflight"
    step_label = _STEP_LABELS.get(step_key, step_key)
    collected: list[dict[str, Any]] = []
    try:
        plan = deployment.plan
        namespace = plan.binding.namespace
        service_roles = tuple(plan.normalized_spec.services)
        roles = (*service_roles, "migration", "migration-query", "migration-version")
        names = {"/" + namespace + "-" + role for role in roles}
        raw_containers = docker.api("GET", "/containers/json?all=1") or []
        matched: list[dict[str, Any]] = []
        for item in raw_containers:
            if not isinstance(item, dict):
                continue
            item_names = set(item.get("Names") or ())
            item_labels = item.get("Labels") or {}
            if names.isdisjoint(item_names) and item_labels.get("cloudhelm.namespace") != namespace:
                continue
            matched.append(item)

        for item in matched:
            cid = item.get("Id")
            if not cid:
                continue
            service_name = _resolve_container_service(item, namespace, roles)
            inspected: dict[str, Any] = {}
            try:
                inspected = docker.inspect(cid) or {}
            except Exception:
                inspected = {}
            state_obj = inspected.get("State") if isinstance(inspected, dict) else None
            if not isinstance(state_obj, dict):
                state_obj = {}
            raw_state = state_obj.get("Status") or item.get("State") or "unknown"
            state = str(raw_state).strip().lower() or "unknown"
            raw_exit = state_obj.get("ExitCode")
            exit_code = int(raw_exit) if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
            oom_killed = bool(state_obj.get("OOMKilled", False))
            health_obj = state_obj.get("Health")
            raw_health = health_obj.get("Status") if isinstance(health_obj, dict) else None
            health_status = str(raw_health).strip().lower() if isinstance(raw_health, str) and raw_health.strip() else None
            raw_error = state_obj.get("Error")
            error_text: str | None = None
            if isinstance(raw_error, str) and raw_error.strip():
                error_text = _redact_diagnostic_text(raw_error.strip(), secret_values)[:_MAX_SERVICE_ERROR_CHARS]
            config_obj = inspected.get("Config") if isinstance(inspected, dict) else None
            is_tty = bool(config_obj.get("Tty")) if isinstance(config_obj, dict) and "Tty" in config_obj else None
            collected.append({
                "service": service_name,
                "state": state,
                "exit_code": exit_code,
                "oom_killed": oom_killed,
                "health_status": health_status,
                "error": error_text,
                "_cid": cid,
                "_is_tty": is_tty,
            })

        collected.sort(key=_container_priority)
        collected = collected[:_MAX_DIAGNOSTIC_SERVICES]
        for entry in collected:
            cid = entry.pop("_cid")
            is_tty = entry.pop("_is_tty")
            entry["logs_tail"] = _read_container_logs_tail(
                docker, cid, is_tty=is_tty, secret_values=secret_values,
            )
    except Exception:
        collected = []

    clean_extra = (
        _redact_diagnostic_text(extra_summary.strip(), secret_values)[:200]
        if isinstance(extra_summary, str) and extra_summary.strip()
        else None
    )
    summary_text = _redact_diagnostic_text(
        _build_diagnostic_summary(
            failed_step=step_key,
            step_label=step_label,
            reason_code=reason_code,
            underlying_reason_code=underlying_reason_code,
            extra_summary=clean_extra,
            services=collected,
        ),
        secret_values,
    )
    return {
        "schema_revision": _DIAGNOSTIC_SCHEMA_REVISION,
        "failed_step": step_key,
        "step_label": step_label,
        "reason_code": reason_code,
        "underlying_reason_code": underlying_reason_code,
        "summary": summary_text,
        "services": collected,
    }


def _migrate(backend, deployment, step, *, context: dict[str, Any] | None = None):
    try:
        result = backend.execute(deployment, step, 1)
    except RemoteError as err:
        if context is not None and str(err):
            context["underlying_reason_code"] = str(err)
        result = {"status": "unknown"}
    except JSONDecodeError:
        result = {"status": "unknown"}
    if result["status"] != "succeeded":
        if context is not None and isinstance(result.get("reason_code"), str) and result["reason_code"]:
            context["underlying_reason_code"] = result["reason_code"]
        # 只查询原操作，绝不再次执行迁移。
        backend.check_local_gate()
        try:
            result = backend.query(deployment, step)
            backend.last_state = backend.observe(deployment)
        except RemoteError as err:
            if context is not None and str(err):
                context["underlying_reason_code"] = str(err)
            raise TaskBoundaryError("release_validation_migration_unconfirmed") from None
        except JSONDecodeError:
            raise TaskBoundaryError("release_validation_migration_unconfirmed") from None
    target = deployment.plan.step_inputs[step.kind].get("target_database_revision")
    if (
        result["status"] != "succeeded"
        or result.get("database_operation_id") != deployment.operation_id
        or result.get("database_input_digest") != step.input_digest
        or set(result.get("database_postchecks") or ()) != set(POSTCHECKS)
        or (target is not None and backend.last_state.database_revision != target)
    ):
        if context is not None and isinstance(result.get("reason_code"), str) and result["reason_code"]:
            context["underlying_reason_code"] = result["reason_code"]
        raise TaskBoundaryError("release_validation_migration_unconfirmed")
    return result


def _steps(backend, deployment, progress, *, context: dict[str, Any] | None = None):
    ctx = context if context is not None else {}
    ctx["step"] = "validate"
    backend.validate(deployment)
    plan, results = deployment.plan, {}
    init_roles = containers.init_services(plan)
    for step in plan.steps:
        ctx["step"] = step.kind
        ctx["underlying_reason_code"] = None
        ctx["extra_summary"] = None
        progress(step.kind)
        backend.check_current(deployment)
        backend.ledger.intents[step.step_id] = step.input_digest
        result = (
            _migrate(backend, deployment, step, context=ctx)
            if step.kind == "database_migrate"
            else backend.execute(deployment, step, 1)
        )
        state = backend.last_state
        if result["status"] != "succeeded" or state.unregistered_resources:
            if isinstance(result.get("reason_code"), str) and result["reason_code"]:
                ctx["underlying_reason_code"] = result["reason_code"]
            if state.unregistered_resources:
                ctx["extra_summary"] = "检测到未登记的容器或网络资源"
            raise RemoteError("release_validation_step_unconfirmed")
        expected_db_rev = plan.step_inputs["health_verify"].get("database_revision")
        states_ok = all(
            service.state == ("completed" if role in init_roles else "running")
            for role, service in state.services.items()
        )
        if step.kind in {"service_update", "health_verify"} and (
            state.environment_revision != 1
            or state.release_id != plan.release_id
            or state.config_revision_id != plan.configuration.configuration.config_revision_id
            or (expected_db_rev is not None and state.database_revision != expected_db_rev)
            or set(state.services) != set(plan.normalized_spec.services)
            or not states_ok
        ):
            raise RemoteError("release_validation_service_unconfirmed")
        results[step.kind] = result
    ctx["step"] = "health_verify"
    ctx["underlying_reason_code"] = None
    ctx["extra_summary"] = None
    health = results["health_verify"]
    start, end = (datetime.fromisoformat(health[key]) for key in ("health_started_at", "health_finished_at"))
    if health["health_samples"] < 2 or (end - start).total_seconds() < plan.step_inputs["health_verify"]["window_seconds"]:
        raise RemoteError("release_validation_health_incomplete")
    backend.check_local_gate()
    postchecks = (
        tuple(results["database_migrate"]["database_postchecks"])
        if "database_migrate" in results
        else ()
    )
    return dict(
        step_input_digests=backend.ledger.intents,
        archive_digests=results["artifact_prepare"]["archives"],
        configuration_digest=results["runtime_input_check"]["configuration_digest"],
        database_postchecks=postchecks,
        state=backend.last_state,
        health_started_at=start,
        health_finished_at=end,
        health_samples=health["health_samples"],
    )


def _cleanup(docker, deployment):
    plan = deployment.plan
    namespace = plan.binding.namespace
    services = plan.normalized_spec.services
    roles = (*services, "migration", "migration-query", "migration-version")
    names = {"/" + namespace + "-" + role for role in roles}
    for item in docker.api("GET", "/containers/json?all=1"):
        item_names = set(item.get("Names") or ())
        item_labels = item.get("Labels") or {}
        if names.isdisjoint(item_names) and item_labels.get("cloudhelm.namespace") != namespace:
            continue
        inspected = docker.inspect(item["Id"])
        if inspected["HostConfig"]["CgroupParent"] != docker.group.unit:
            raise RemoteError("release_validation_cleanup_unconfirmed")
        matched_role = next(
            (role for role in services if "/" + namespace + "-" + role in item_names),
            None,
        )
        timeout = (
            containers.parse_duration_seconds(services[matched_role].stop_grace_period, default=10)
            if matched_role is not None
            else 10
        )
        path = "/containers/" + item["Id"]
        docker.api("POST", path + "/update", {"RestartPolicy": {"Name": "no"}})
        docker.api("POST", f"{path}/stop?t={timeout}", expected=(204, 304, 404))
        docker.api("DELETE", path, expected=(204, 404))

    expected_volumes = {namespace + "-" + name for name in plan.normalized_spec.volumes}
    if expected_volumes:
        volumes = docker.api("GET", "/volumes").get("Volumes") or []
        for item in volumes:
            if item["Name"] in expected_volumes:
                if (item.get("Labels") or {}).get("cloudhelm.operation") != deployment.operation_id:
                    raise RemoteError("release_validation_cleanup_unconfirmed")
                docker.api("DELETE", "/volumes/" + quote(item["Name"], safe=""))

    expected_networks = {namespace + "-" + name for name in plan.normalized_spec.networks}
    if expected_networks:
        for item in docker.api("GET", "/networks"):
            if item["Name"] in expected_networks:
                if (item.get("Labels") or {}).get("cloudhelm.operation") != deployment.operation_id:
                    raise RemoteError("release_validation_cleanup_unconfirmed")
                docker.api("DELETE", "/networks/" + item["Id"])

    for tag in archive_receipts.local_tags(deployment).values():
        docker.api("DELETE", "/images/" + quote(tag, safe=""), expected=(200, 404))


def run(resources, storage, group, operation_id, build, configuration, progress):
    deployment = runtime_recipe(operation_id, build, configuration, group.request.resources)
    budget = _RunnerBudget(resources, group, storage)
    with (
        group.context(),
        ArtifactStore(storage.archive_root / "artifacts") as store,
        TemporaryDirectory(prefix="release-" + operation_id + "-", dir=storage.workspace_root) as work,
    ):
        area = _WorkArea(Path(work), operation_id)
        docker = _RunnerDocker(area.directory / "docker", group)
        backend = _LocalBackend(area, docker, budget, store, deployment)
        step_ctx: dict[str, Any] = {
            "step": "preflight",
            "underlying_reason_code": None,
            "extra_summary": None,
        }
        collected_diagnostic: dict[str, Any] | None = None
        try:
            facts = _steps(backend, deployment, progress, context=step_ctx)
            step_ctx["step"] = "cleanup"
            progress("cleanup")
            return facts
        except (RemoteError, TaskBoundaryError) as error:
            reason_code = error.code if isinstance(error, TaskBoundaryError) else str(error)
            collected_diagnostic = _collect_failure_diagnostic(
                docker,
                deployment,
                failed_step=step_ctx.get("step") or "preflight",
                reason_code=reason_code,
                underlying_reason_code=step_ctx.get("underlying_reason_code"),
                extra_summary=step_ctx.get("extra_summary"),
                secret_values=backend.validation_secret_values(),
            )
            raise TaskBoundaryError(reason_code, details=collected_diagnostic) from None
        finally:
            try:
                _cleanup(docker, deployment)
            except RemoteError:
                raise TaskBoundaryError(
                    "release_validation_cleanup_unconfirmed",
                    details=collected_diagnostic,
                ) from None


def _execute_local_release_validation(resources, storage, group, operation_id, build, configuration, progress):
    return run(resources, storage, group, operation_id, build, configuration, progress)


register_hook("releases.execute_local_validation", _execute_local_release_validation)
