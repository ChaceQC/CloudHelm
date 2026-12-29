"""发布前运行验证失败留证、诊断事件持久化、详情透传与任务提醒一致性专项测试。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import json
import os
from pathlib import Path
import socket
import socketserver
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.collaboration.project_inputs import create_bound_task, project_checks
from modules.common.errors import TaskBoundaryError
from modules.delivery.deployment_application import DeliveryApplication
from modules.execution.operation_index import register_operation
from modules.queries.operations import get_project_operation, list_project_operations
from modules.queries.project_operation_support import format_release_validation_reason
from modules.queries.task_progress_eval import TaskStageInputs, evaluate_task_progress
from modules.releases.commands import ReleaseApplication
from modules.releases.tables import release_validations
from modules.releases.validation import execute_release_validation
from modules.releases.validation_results import (
    RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE,
    RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA,
    read_release_validation,
)
from modules.compose.validation_recipe import delivery_digest
from modules.sync.tables import event_log
from modules.tasks.records import contract_digest
from modules.tasks.tables import task_completion_reports, tasks
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.records import EnvironmentState
from packages.contracts.execution.protocol import (
    DEVELOPMENT_BACKEND,
    LIFECYCLE_PROTOCOL,
    ExecutorReceipt,
    PoolRegistration,
    RunnerRegistration,
)
from packages.contracts.execution.resources import HostResourcePool, ResourceVector
from packages.contracts.identity.auth import (
    CommandEnvelope,
    ResourceScope,
    request_digest as auth_request_digest,
)
from packages.contracts.releases.compose import ComposeEnvironmentConfig
from packages.contracts.releases.validations import (
    ReleaseValidationRecord,
    StartReleaseValidationRequest,
)
from packages.contracts.tasks.control import (
    TASK_CONTROL_SCHEMA,
    CompletionBasis,
    HumanTestCompletionFact,
    TaskCompletionReport,
    TaskControlCommand,
    TaskControlRequest,
)
from tests.fixtures.hub import _save_seed_command, isolated_hub, services
from tests.fixtures.runner import configuration as runner_configuration
from tests.fixtures.workspace import engineering
from tests.integration.execution.resource_access import register_host
from tests.integration.queries._support import (
    API_SCHEMA,
    build_queries_app,
    create_project,
    create_secret_key_file,
    register_synthetic_source,
)
from tests.integration.releases.source_build_and_release import (
    COMPOSE_AUTO_V1,
    DESCRIPTOR_AUTO_NONE,
    SAMPLE_DOCKERFILE,
    _complete_build_in_hub,
    _execute_import_or_fetch,
    _init_git_repo,
    _publish_oci_to_store,
)
from modules.artifacts.content_store import ArtifactStore
from modules.builds.commands import BuildApplication
from modules.repositories.commands import RepositoryApplication
from packages.contracts.projects.sources import ImportGitSourceRequest
from packages.contracts.releases.build_requests import RequestBuildRequest

REMOTE_VAL_MOD = importlib.import_module("services.remote-agent.release_validation")
ERROR_CATALOG_MOD = importlib.import_module("services.hub-api.error_catalog")
LIMITS_MOD = importlib.import_module("services.dev-runner.resource_limits")
RESOURCE_CHANNEL_MOD = importlib.import_module("services.dev-runner.resource_channel")
AUTH_MOD = importlib.import_module("services.hub-api.auth")

DEFAULT_QUOTA = ResourceVector(memory_mib=256, cpu_millicores=500, disk_bytes=512 * 1024**2, pids=64)


def _sha256_text(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _make_tree_writable(root: Path) -> None:
    if not root.exists():
        return
    for current, dirs, files in os.walk(root, topdown=True):
        cur_path = Path(current)
        try:
            os.chmod(cur_path, 0o700)
        except OSError:
            pass
        for name in files:
            try:
                os.chmod(cur_path / name, 0o600)
            except OSError:
                pass
        for name in dirs:
            try:
                os.chmod(cur_path / name, 0o700)
            except OSError:
                pass


def _docker_frame(stream_id: int, payload: bytes) -> bytes:
    return bytes([stream_id, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


class _UnixHTTPServer(socketserver.UnixStreamServer):
    allow_reuse_address = True


@contextmanager
def _fake_docker_unix_server(
    *,
    containers_list: list[dict],
    inspects: dict[str, dict],
    logs_by_id: dict[str, bytes],
    fail_logs: bool = False,
):
    """基于真实 Unix socket 启动轻量 Mock Docker API，记录采集与清理调用顺序。"""
    events: list[tuple[str, str]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            events.append(("GET", self.path))
            if self.path.startswith("/containers/json"):
                self._send(200, json.dumps(containers_list).encode("utf-8"))
                return
            if self.path.startswith("/containers/") and "/logs" in self.path:
                cid = self.path.split("/")[2]
                if fail_logs:
                    self._send(500, b"boom", "text/plain")
                    return
                self._send(200, logs_by_id.get(cid, b""), "application/octet-stream")
                return
            if self.path.startswith("/containers/") and self.path.endswith("/json"):
                cid = self.path.split("/")[2]
                if cid in inspects:
                    self._send(200, json.dumps(inspects[cid]).encode("utf-8"))
                else:
                    self._send(404, b"{}")
                return
            if self.path.startswith("/volumes"):
                self._send(200, json.dumps({"Volumes": []}).encode("utf-8"))
                return
            if self.path.startswith("/networks"):
                self._send(200, json.dumps([]).encode("utf-8"))
                return
            self._send(404, b"{}")

        def do_POST(self):  # noqa: N802
            events.append(("POST", self.path))
            length = int(self.headers.get("Content-Length") or "0")
            if length > 0:
                self.rfile.read(length)
            if self.path.endswith("/update"):
                self._send(200, json.dumps({}).encode("utf-8"))
                return
            if "/stop" in self.path:
                self._send(204, b"")
                return
            self._send(200, json.dumps({}).encode("utf-8"))

        def do_DELETE(self):  # noqa: N802
            events.append(("DELETE", self.path))
            if self.path.startswith("/images/"):
                self._send(200, json.dumps([]).encode("utf-8"))
                return
            self._send(204, b"")

    with TemporaryDirectory(prefix="ch-rv-docker-") as tmp_dir:
        sock_path = Path(tmp_dir) / "docker.sock"
        server = _UnixHTTPServer(str(sock_path), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield sock_path, events
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def test_remote_agent_failure_diagnostic_and_cleanup_order() -> list[str]:
    """验证 release_validation.py 失败前留证、8 字节帧头剥离、密钥脱敏、上限裁剪与清理保障。"""
    passed: list[str] = []
    namespace = "ch-val-op-diag-1"
    group_unit = "cloudhelm-test.slice"
    synthesized_secret = "SynthValPass_998877665544332211"

    containers_list = [
        {
            "Id": "cid-web",
            "Names": [f"/{namespace}-web"],
            "State": "exited",
            "Labels": {"cloudhelm.namespace": namespace, "cloudhelm.service": "web"},
        },
        {
            "Id": "cid-worker",
            "Names": [f"/{namespace}-worker"],
            "State": "running",
            "Labels": {"cloudhelm.namespace": namespace, "cloudhelm.service": "worker"},
        },
    ]
    for idx in range(9):
        containers_list.append({
            "Id": f"cid-extra-{idx}",
            "Names": [f"/{namespace}-extra{idx}"],
            "State": "running",
            "Labels": {"cloudhelm.namespace": namespace, "cloudhelm.service": f"extra{idx}"},
        })

    inspects = {
        "cid-web": {
            "State": {
                "Status": "exited",
                "ExitCode": 1,
                "OOMKilled": False,
                "Error": "startup failed with Authorization: Bearer secret-token-abcdef1234567890",
                "Health": {"Status": "unhealthy"},
            },
            "Config": {"Tty": False},
            "HostConfig": {"CgroupParent": group_unit},
        },
        "cid-worker": {
            "State": {
                "Status": "running",
                "ExitCode": 0,
                "OOMKilled": True,
                "Error": "",
            },
            "Config": {"Tty": True},
            "HostConfig": {"CgroupParent": group_unit},
        },
    }
    for idx in range(9):
        inspects[f"cid-extra-{idx}"] = {
            "State": {"Status": "running", "ExitCode": 0, "OOMKilled": False, "Error": ""},
            "Config": {"Tty": False},
            "HostConfig": {"CgroupParent": group_unit},
        }

    # 构造超过 3072 字节的 Docker 8 字节多路复用流（含 stdout/stderr 混合、各类密钥与尾部报错）
    noise_line = ("INFO boot-check line padding 0123456789abcdef\n" * 90).encode("utf-8")
    secret_lines = (
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcw\n-----END PRIVATE KEY-----\n"
        "connecting to postgresql://appuser:VeryHighEntropyPass987654!@db.prod.example.com:5432/app\n"
        "Authorization: Bearer tok_super_secret_value_1234567890\n"
        f"using validation token={synthesized_secret}\n"
        "ERROR Traceback: RuntimeError: failed to bind port 8080\n"
    ).encode("utf-8")
    web_logs = _docker_frame(1, noise_line) + _docker_frame(2, secret_lines)
    worker_logs = b"worker plain tty log: OOM detected while loading cache\n"

    plan = SimpleNamespace(
        binding=SimpleNamespace(namespace=namespace),
        normalized_spec=SimpleNamespace(
            services={
                "web": SimpleNamespace(stop_grace_period="5s", environment={}, depends_on={}),
                "worker": SimpleNamespace(stop_grace_period="5s", environment={}, depends_on={}),
            },
            volumes={},
            networks={},
            secret_file_mounts={},
            config_file_mounts={},
            workloads={},
        ),
        configuration=SimpleNamespace(
            configuration=SimpleNamespace(config_revision_id="validation-op-1", secret_refs={}, config_files={}),
            secret_digests={},
            resources=DEFAULT_QUOTA,
        ),
        steps=[
            SimpleNamespace(step_id="artifact_prepare", kind="artifact_prepare", input_digest=_sha256_text("s1")),
            SimpleNamespace(step_id="health_verify", kind="health_verify", input_digest=_sha256_text("s2")),
        ],
        step_inputs={
            "health_verify": {"window_seconds": 10},
            "service_update": {},
        },
        release_id="rel-test-1",
    )
    deployment = SimpleNamespace(
        operation_id="op-diag-1",
        plan=plan,
        manifest=SimpleNamespace(
            runtime=SimpleNamespace(secret_reference_contract={}, config_file_contract={}),
        ),
    )

    with TemporaryDirectory(prefix="ch-rv-run-") as work_root:
        work_path = Path(work_root)
        archive_root = work_path / "artifacts"
        workspace_root = work_path / "workspaces"
        archive_root.mkdir(mode=0o700)
        workspace_root.mkdir(mode=0o700)
        storage = SimpleNamespace(
            archive_root=work_path,
            workspace_root=workspace_root,
            admission=SimpleNamespace(directory=workspace_root),
            observe=lambda: None,
        )
        resources = SimpleNamespace(application=SimpleNamespace(check_start=lambda _rid: None))

        with _fake_docker_unix_server(
            containers_list=containers_list,
            inspects=inspects,
            logs_by_id={"cid-web": web_logs, "cid-worker": worker_logs},
        ) as (sock_path, events):
            @contextmanager
            def _ctx():
                yield

            group = SimpleNamespace(
                unit=group_unit,
                socket=str(sock_path),
                binding="binding-1",
                request=SimpleNamespace(resources=SimpleNamespace(hard_limits=DEFAULT_QUOTA, identity=SimpleNamespace(reservation_id="res-1"))),
                context=_ctx,
                observe=lambda: None,
                authorize_network=lambda _nid: None,
            )

            def _fake_execute(self, dep, step, revision):
                self.last_state = EnvironmentState(environment_revision=1)
                if step.kind == "artifact_prepare":
                    return {"status": "succeeded", "archives": {}}
                return {"status": "failed_known", "reason_code": "remote_health_failed"}

            with (
                patch.object(REMOTE_VAL_MOD, "runtime_recipe", return_value=deployment),
                patch.object(REMOTE_VAL_MOD.archive_receipts, "local_tags", return_value={}),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "validate", lambda self, dep: None),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "check_current", lambda self, dep: None),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "execute", _fake_execute),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "validation_secret_values", lambda self: (synthesized_secret,)),
            ):
                try:
                    REMOTE_VAL_MOD.run(
                        resources, storage, group, "op-diag-1", SimpleNamespace(), SimpleNamespace(), lambda _s: None,
                    )
                except TaskBoundaryError as err:
                    caught = err
                else:
                    raise AssertionError("Expected TaskBoundaryError on health_verify failure")

            assert caught.code == "release_validation_step_unconfirmed", caught.code
            diag = caught.details
            assert diag["schema_revision"] == RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA
            assert diag["failed_step"] == "health_verify"
            assert diag["step_label"] == "健康与运行验证"
            assert diag["reason_code"] == "release_validation_step_unconfirmed"
            assert diag["underlying_reason_code"] == "remote_health_failed"
            assert "健康与运行验证" in diag["summary"]
            assert "服务健康检查未通过" in diag["summary"]
            assert "web" in diag["summary"] and "exited" in diag["summary"] and "退出码 1" in diag["summary"]

            # 最多 8 个服务，且异常容器 web 与 worker 均优先保留
            assert len(diag["services"]) == 8, len(diag["services"])
            by_svc = {item["service"]: item for item in diag["services"]}
            assert "web" in by_svc and "worker" in by_svc
            web = by_svc["web"]
            assert web["state"] == "exited" and web["exit_code"] == 1 and web["oom_killed"] is False
            assert web["health_status"] == "unhealthy"
            assert "secret-token-abcdef1234567890" not in (web["error"] or "")
            assert "[REDACTED]" in (web["error"] or "")

            # 验证 8 字节帧头剥离、<=3072 字节截断、尾部报错保留、零密钥泄漏
            logs_tail = web["logs_tail"]
            assert len(logs_tail.encode("utf-8")) <= 3072, len(logs_tail.encode("utf-8"))
            assert "\x00" not in logs_tail
            assert "RuntimeError: failed to bind port 8080" in logs_tail
            for leaked in (
                "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcw",
                "VeryHighEntropyPass987654!",
                "tok_super_secret_value_1234567890",
                synthesized_secret,
            ):
                assert leaked not in logs_tail, f"日志泄漏了敏感信息: {leaked}"
                assert leaked not in diag["summary"], f"摘要泄漏了敏感信息: {leaked}"

            # 验证 TTY 纯文本日志正常保留
            assert "OOM detected while loading cache" in by_svc["worker"]["logs_tail"]
            assert by_svc["worker"]["oom_killed"] is True

            # 验证严格顺序：日志抓取发生在 DELETE /containers/ 清理之前，且所有容器均被彻底清理
            log_indices = [idx for idx, (m, p) in enumerate(events) if m == "GET" and "/logs" in p]
            delete_indices = [idx for idx, (m, p) in enumerate(events) if m == "DELETE" and p.startswith("/containers/")]
            assert log_indices and delete_indices
            assert max(log_indices) < min(delete_indices), (log_indices, delete_indices)
            deleted_cids = {p.split("/")[2] for m, p in events if m == "DELETE" and p.startswith("/containers/")}
            assert "cid-web" in deleted_cids and "cid-worker" in deleted_cids
            passed.append("remote_agent_diagnostic_capture_redact_truncate_and_cleanup_order")

        # 验证采集异常时绝不阻断 _cleanup()
        with _fake_docker_unix_server(
            containers_list=containers_list[:2],
            inspects=inspects,
            logs_by_id={},
            fail_logs=True,
        ) as (sock_path, events):
            group = SimpleNamespace(
                unit=group_unit,
                socket=str(sock_path),
                binding="binding-1",
                request=SimpleNamespace(resources=SimpleNamespace(hard_limits=DEFAULT_QUOTA, identity=SimpleNamespace(reservation_id="res-2"))),
                context=_ctx,
                observe=lambda: None,
                authorize_network=lambda _nid: None,
            )

            def _fake_execute_fail(self, dep, step, revision):
                raise REMOTE_VAL_MOD.RemoteError("remote_service_failed")

            with (
                patch.object(REMOTE_VAL_MOD, "runtime_recipe", return_value=deployment),
                patch.object(REMOTE_VAL_MOD.archive_receipts, "local_tags", return_value={}),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "validate", lambda self, dep: None),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "check_current", lambda self, dep: None),
                patch.object(REMOTE_VAL_MOD._LocalBackend, "execute", _fake_execute_fail),
            ):
                try:
                    REMOTE_VAL_MOD.run(
                        resources, storage, group, "op-diag-2", SimpleNamespace(), SimpleNamespace(), lambda _s: None,
                    )
                except TaskBoundaryError as err:
                    assert err.code == "remote_service_failed"
                else:
                    raise AssertionError("Expected TaskBoundaryError")
            deleted_cids = {p.split("/")[2] for m, p in events if m == "DELETE" and p.startswith("/containers/")}
            assert deleted_cids == {"cid-web", "cid-worker"}, deleted_cids
            passed.append("diagnostic_capture_error_never_blocks_cleanup")

    return passed


def test_task_progress_eval_unit_and_error_catalog() -> list[str]:
    """纯内存验证 _evaluate_completed_progress 失败原因透传及 error_catalog 补全。"""
    passed: list[str] = []
    now = datetime.now(UTC)
    completed_task = {
        "task_id": "task-rv-1",
        "project_id": "proj-rv-1",
        "state": "completed",
        "version": 4,
        "control_revision": 2,
        "input_validity_revision": 1,
        "input_status": "valid",
        "cancel_requested_at": None,
        "ordinary_progress_closed": True,
    }
    rv_failed = ReleaseValidationRecord(
        operation_id="rv-op-unit-1",
        command_id="cmd-rv-unit-1",
        project_id="proj-rv-1",
        source_kind="task_merge",
        source_revision_id="srev-1",
        build_operation_id="build-op-1",
        task_id="task-rv-1",
        state="failed",
        stage="finished",
        reason_code="release_validation_step_unconfirmed",
        created_at=now,
        updated_at=now,
        finished_at=now,
    )

    # 1. 有诊断摘要时优先写入 attention.summary
    diag_summary = "在「健康与运行验证」步骤失败（服务健康检查未通过），容器 web 当前状态 exited（退出码 1）。"
    stage, att = evaluate_task_progress(TaskStageInputs(
        task=completed_task,
        work_items=(),
        has_release=False,
        latest_release_validation=rv_failed,
        latest_release_validation_summary=diag_summary,
    ))
    assert stage == "needs_attention" and att is not None
    assert att.kind == "blocked"
    assert att.code == "release_validation_step_unconfirmed"
    assert "发布前运行验证未通过" in att.summary
    assert "健康与运行验证" in att.summary and "web" in att.summary and "未能自动生成 Release" in att.summary
    assert att.next_action == "点击「查看验证失败原因」查看具体步骤与容器日志，修复后重新发起发布验证。"
    passed.append("unit_completed_progress_with_diagnostic_summary")

    # 2. 无诊断摘要（旧记录）时回退为 reason_code 中文说明 + 原因码
    fallback_stage, fallback_att = evaluate_task_progress(TaskStageInputs(
        task=completed_task,
        work_items=(),
        has_release=False,
        latest_release_validation=rv_failed.model_copy(update={"reason_code": "release_validation_health_incomplete"}),
        latest_release_validation_summary=None,
    ))
    assert fallback_stage == "needs_attention" and fallback_att is not None
    assert fallback_att.code == "release_validation_health_incomplete"
    assert "健康检查持续时长或采样次数未达要求" in fallback_att.summary
    assert "release_validation_health_incomplete" in fallback_att.summary
    passed.append("unit_completed_progress_without_diagnostic_fallback")

    # 3. 验证 format_release_validation_reason 与 error_catalog 完整覆盖
    required_codes = (
        "release_validation_step_unconfirmed",
        "release_validation_service_unconfirmed",
        "release_validation_health_incomplete",
        "release_validation_migration_unconfirmed",
        "release_validation_cleanup_unconfirmed",
        "release_validation_state_changed",
        "release_validation_reconciliation_required",
        "release_validation_failed",
        "release_validation_revoked",
        "release_autopilot_failed",
        "release_action_required",
        "remote_health_failed",
        "remote_service_failed",
    )
    for code in required_codes:
        msg, hint = ERROR_CATALOG_MOD.lookup_error(code)
        assert isinstance(msg, str) and msg.strip(), f"error_catalog 缺少 {code}"
        assert isinstance(hint, str) and hint.strip(), f"error_catalog 缺少 {code} 的排查建议"
    assert "服务容器未进入预期运行状态" in format_release_validation_reason("release_validation_service_unconfirmed")
    passed.append("error_catalog_and_reason_formatter_complete")

    return passed


def test_db_validation_diagnostic_persistence_queries_and_task_consistency() -> list[str]:
    """真实隔离 PostgreSQL 验证：诊断事件落盘、digest 兼容、preflight 诊断、详情/列表透传与任务单查/批查一致性。"""
    passed: list[str] = []
    with TemporaryDirectory(prefix="ch-rv-diag-db-") as root:
        root_path = Path(root)
        delivery_key = create_secret_key_file(root_path, "delivery-secret.key")
        with patch.dict(os.environ, {
            "CLOUDHELM_STATE_ROOT": root,
            "CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(delivery_key),
        }):
            with isolated_hub() as source, services(*source) as hub:
                fixture, _ = source
                admin_engine = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
                try:
                    project_id = "rv-diag-proj"
                    proj = create_project(hub, project_id, "发布验证诊断集成项目")
                    proj_rev = proj.project.revision

                    # 注册宿主资源池与本地开发 Runner
                    with UnitOfWork(admin_engine) as uow:
                        process_runner, backing_runner = register_host(
                            uow, runner_configuration().registrations[0], preview=True,
                        )

                    # 导入真实源码并完成一次独立源码构建
                    repo_dir = root_path / "sample-repo"
                    _init_git_repo(repo_dir, {
                        "compose.yaml": COMPOSE_AUTO_V1,
                        "cloudhelm.project.json": json.dumps(DESCRIPTOR_AUTO_NONE, ensure_ascii=False, indent=2),
                        "Dockerfile": SAMPLE_DOCKERFILE,
                        "app.py": "print('hello')\n",
                    })
                    repo_app = RepositoryApplication(hub.api.normal, hub.api.control)
                    imp = repo_app.import_git_repository(
                        hub.actor,
                        project_id,
                        ImportGitSourceRequest(
                            source_kind="git_url",
                            repository_url="https://example.invalid/org/rv-diag-app.git",
                            git_ref="main",
                            expected_project_revision=proj_rev,
                        ),
                        idempotency_key="imp-rv-diag-1",
                    )
                    assert imp.status_code == 202, imp.body
                    imp_state, _, imp_reg = _execute_import_or_fetch(hub, imp.body.operation_id, repo_dir)
                    assert imp_state == "registered" and imp_reg is not None
                    source_revision_id = imp_reg.source_revision_id

                    build_app = BuildApplication(hub.api.normal, hub.api.control)
                    from modules.builds.definition import definition_for_source_revision

                    definition = definition_for_source_revision(
                        {
                            "compose.yaml": COMPOSE_AUTO_V1.encode("utf-8"),
                            "cloudhelm.project.json": json.dumps(DESCRIPTOR_AUTO_NONE).encode("utf-8"),
                            "Dockerfile": SAMPLE_DOCKERFILE.encode("utf-8"),
                            "app.py": b"print('hello')\n",
                        },
                        platform="linux/amd64",
                    )
                    build_res = build_app.request(
                        hub.actor,
                        project_id,
                        RequestBuildRequest(
                            source_kind="source_revision",
                            source_revision_id=source_revision_id,
                            definition=definition,
                            build_args={},
                        ),
                        idempotency_key="build-rv-diag-1",
                    )
                    assert build_res.status_code == 202, build_res.body
                    build_op_id = build_res.body.operation_id

                    hub_artifacts_dir = hub.directory / "artifacts"
                    hub_artifacts_dir.mkdir(mode=0o700, exist_ok=True)
                    with ArtifactStore(hub_artifacts_dir) as store:
                        api_content, _ = _publish_oci_to_store(store, root_path, "rv-diag-api")
                        _complete_build_in_hub(hub, store, build_op_id, {"api": api_content})

                    from modules.projects.tables import projects as projects_table

                    with hub.api.control.connect() as conn:
                        cur_proj_rev = int(conn.scalar(
                            select(projects_table.c.revision).where(projects_table.c.project_id == project_id)
                        ))

                    releases_app = ReleaseApplication(hub.api.normal, hub.api.control, autopilot_client=hub.client)
                    start_rv = releases_app.start_validation(
                        hub.actor,
                        project_id,
                        StartReleaseValidationRequest(
                            build_operation_id=build_op_id,
                            source_kind="source_revision",
                            expected_project_revision=cur_proj_rev,
                        ),
                        idempotency_key="start-rv-diag-1",
                    )
                    rv_op_id = start_rv.operation_id

                    # 场景 2a：执行器失败抛出带诊断详情的 TaskBoundaryError（故意掺入明文 Bearer 验证二次脱敏）
                    receipts: dict[str, ExecutorReceipt] = {}

                    class _Channel:
                        def __init__(self, registration):
                            self.registration = registration

                        def accept(self, request, *, backend):
                            self.request = request
                            receipts[request.identity.reservation_id] = ExecutorReceipt(
                                protocol_revision=LIFECYCLE_PROTOCOL,
                                identity=request.identity,
                                request_digest=request.request_digest,
                                sequence=1,
                                state="accepted",
                            )

                        def start(self, key, check):
                            check()
                            receipts[key] = receipts[key].model_copy(update={
                                "sequence": 2,
                                "state": "running",
                                "process_binding": LIMITS_MOD.process_binding(self.request),
                            })

                        def query(self, key):
                            return receipts.get(key)

                        def stop(self, key):
                            cur = receipts[key]
                            receipts[key] = cur.model_copy(update={
                                "sequence": cur.sequence + 1,
                                "state": "stopped",
                                "disk_reclaimed": True,
                                "disk_remaining_bytes": 0,
                                "evidence": {
                                    "process_group_removed": True,
                                    "runtime_tmpfs_reclaimed": True,
                                    "backing_owner_retained": True,
                                },
                            })

                    raw_diag_from_executor = {
                        "schema_revision": RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA,
                        "failed_step": "health_verify",
                        "step_label": "健康与运行验证",
                        "reason_code": "release_validation_step_unconfirmed",
                        "underlying_reason_code": "remote_health_failed",
                        "summary": "在「健康与运行验证」步骤失败（服务健康检查未通过），容器 api 当前状态 exited（退出码 1）。",
                        "services": [
                            {
                                "service": "api",
                                "state": "exited",
                                "exit_code": 1,
                                "oom_killed": False,
                                "health_status": "unhealthy",
                                "error": "Authorization: Bearer leaked-in-error-1234567890",
                                "logs_tail": "line1\nAuthorization: Bearer leaked-in-log-1234567890\nERROR port 8080 failed",
                            }
                        ],
                    }

                    def _failing_run(*_args, **_kwargs):
                        raise TaskBoundaryError("release_validation_step_unconfirmed", details=raw_diag_from_executor)

                    with engineering(hub) as worker_rt:
                        worker_rt.resources._configuration = lambda: (process_runner, backing_runner)
                        worker_rt.registry.storage.archive_root = hub.directory / "artifacts"
                        worker_rt.registry.storage.admission = SimpleNamespace(
                            directory=hub.directory,
                            snapshot=SimpleNamespace(accounted_backing_bytes=backing_runner.maximum.disk_bytes),
                        )
                        with (
                            patch.object(RESOURCE_CHANNEL_MOD, "ResourceChannel", _Channel),
                            patch.object(REMOTE_VAL_MOD, "run", side_effect=_failing_run),
                        ):
                            settled = execute_release_validation(worker_rt, rv_op_id)

                    assert settled.state == "failed" and settled.stage == "finished"
                    assert settled.reason_code == "release_validation_step_unconfirmed"

                    # 校验 digest 完全兼容 & event_log 存在 release.validation_diagnostic 且二次脱敏生效
                    with UnitOfWork(hub.api.control) as uow:
                        reloaded = read_release_validation(uow.connection, project_id, rv_op_id)
                        assert reloaded is not None and reloaded.state == "failed"
                        row = uow.connection.execute(
                            select(release_validations).where(release_validations.c.operation_id == rv_op_id)
                        ).mappings().one()
                        assert delivery_digest(reloaded) == row["digest"]

                        ev_rows = uow.connection.execute(
                            select(event_log.c.event_type, event_log.c.schema_version, event_log.c.aggregate_version, event_log.c.payload)
                            .where(
                                event_log.c.project_id == project_id,
                                event_log.c.aggregate_kind == "release_validation",
                                event_log.c.aggregate_id == rv_op_id,
                            )
                            .order_by(event_log.c.aggregate_version.asc())
                        ).mappings().all()
                        ev_types = [r["event_type"] for r in ev_rows]
                        assert "release.validation_failed" in ev_types
                        assert RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE in ev_types
                        diag_row = next(r for r in ev_rows if r["event_type"] == RELEASE_VALIDATION_DIAGNOSTIC_EVENT_TYPE)
                        assert diag_row["schema_version"] == RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA
                        diag_payload = diag_row["payload"]
                        assert diag_payload["failed_step"] == "health_verify"
                        assert diag_payload["underlying_reason_code"] == "remote_health_failed"
                        assert "leaked-in-log-1234567890" not in json.dumps(diag_payload)
                        assert "leaked-in-error-1234567890" not in json.dumps(diag_payload)
                        assert "line1\n" in diag_payload["services"][0]["logs_tail"]

                    # 校验操作详情与列表透传
                    detail = get_project_operation(hub.api.control, hub.actor, project_id, rv_op_id)
                    assert detail.summary.state == "failed"
                    assert detail.summary.code == "release_validation_step_unconfirmed"
                    assert "健康与运行验证" in (detail.summary.summary or "")
                    assert "api" in (detail.summary.summary or "")
                    assert detail.detail["diagnostic"]["schema_revision"] == RELEASE_VALIDATION_DIAGNOSTIC_SCHEMA
                    assert detail.detail["diagnostic"]["services"][0]["service"] == "api"
                    assert "ERROR port 8080 failed" in detail.detail["diagnostic"]["services"][0]["logs_tail"]
                    assert "\n" in detail.detail["diagnostic"]["services"][0]["logs_tail"]

                    listed = list_project_operations(hub.api.control, hub.actor, project_id, kind="release_check")
                    matched = next(item for item in listed.items if item.operation_id == rv_op_id)
                    assert matched.summary == detail.summary.summary
                    passed.append("db_runtime_failure_diagnostic_persisted_and_projected")

                    # 场景 2b：执行器启动前 preflight 失败同样记录轻量诊断事件
                    start_rv_pre = releases_app.start_validation(
                        hub.actor,
                        project_id,
                        StartReleaseValidationRequest(
                            build_operation_id=build_op_id,
                            source_kind="source_revision",
                            expected_project_revision=cur_proj_rev,
                        ),
                        idempotency_key="start-rv-diag-preflight",
                    )
                    rv_pre_id = start_rv_pre.operation_id

                    with engineering(hub) as worker_rt:
                        with patch(
                            "modules.releases.validation_runner.verify_validation_basis",
                            side_effect=TaskBoundaryError("release_build_not_verified"),
                        ):
                            settled_pre = execute_release_validation(worker_rt, rv_pre_id)
                    assert settled_pre.state == "failed" and settled_pre.reason_code == "release_build_not_verified"
                    pre_detail = get_project_operation(hub.api.control, hub.actor, project_id, rv_pre_id)
                    assert pre_detail.detail["diagnostic"]["failed_step"] == "preflight"
                    assert pre_detail.detail["diagnostic"]["reason_code"] == "release_build_not_verified"
                    assert "源构建尚未成功" in pre_detail.detail["diagnostic"]["summary"]
                    passed.append("db_preflight_failure_records_lightweight_diagnostic")

                    # 场景 2c & 场景 3：历史无诊断事件旧记录 + 任务进度单查/批查/收件箱 100% 一致性
                    src_ref = register_synthetic_source(hub.api.normal, hub.actor, project_id, repo_id="repo-rv-task")
                    with UnitOfWork(hub.api.normal) as uow:
                        now = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)

                        # 已完成任务 A：关联有诊断事件的 failed release_validation
                        t_with_diag = create_bound_task(
                            uow, hub.actor, project_id, cur_proj_rev, "rv-task-diag", src_ref, project_checks(None),
                            title="带诊断失败发布验证的任务", goal="验证任务提醒展示详细失败摘要",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id

                        # 已完成任务 B：关联历史旧记录（无 release.validation_diagnostic 事件）
                        t_legacy = create_bound_task(
                            uow, hub.actor, project_id, cur_proj_rev, "rv-task-legacy", src_ref, project_checks(None),
                            title="无诊断旧失败发布验证的任务", goal="验证历史无诊断事件兼容回退",
                            budget={"amount": "2", "currency": "USD"}, human_test="disabled", client=hub.client,
                        ).task.task_id
                        legacy_env, legacy_auth = _save_seed_command(uow, hub.actor, project_id, "seed-legacy-rv-r1", "legacy")
                        legacy_op_id = f"rv-legacy-{uuid4().hex[:12]}"
                        legacy_rec = ReleaseValidationRecord(
                            operation_id=legacy_op_id,
                            command_id=legacy_env.command_id,
                            project_id=project_id,
                            source_kind="task_merge",
                            source_revision_id=source_revision_id,
                            build_operation_id=build_op_id,
                            task_id=t_legacy,
                            state="failed",
                            stage="finished",
                            reason_code="release_validation_service_unconfirmed",
                            created_at=now,
                            updated_at=now,
                            finished_at=now,
                        )
                        uow.connection.execute(insert(release_validations).values(
                            operation_id=legacy_op_id,
                            command_id=legacy_env.command_id,
                            project_id=project_id,
                            source_kind="task_merge",
                            source_revision_id=source_revision_id,
                            build_operation_id=build_op_id,
                            task_id=t_legacy,
                            delivery_id=None,
                            state="failed",
                            stage="finished",
                            reservation_id=None,
                            acceptance_ref_json=None,
                            human_test_ref_json=None,
                            artifacts_digest=None,
                            verification_config_digest=None,
                            value_json=legacy_rec.model_dump(mode="json"),
                            digest=delivery_digest(legacy_rec),
                            authorization_decision_id=legacy_auth.decision_id,
                            revoked_at=None,
                            revoked_reason=None,
                            created_at=now,
                            updated_at=now,
                            finished_at=now,
                        ))
                        register_operation(
                            uow.connection,
                            operation_id=legacy_op_id,
                            project_id=project_id,
                            kind="release_check",
                            owner_kind="task",
                            owner_id=t_legacy,
                            command_id=legacy_env.command_id,
                            request_digest=_sha256_text(legacy_op_id),
                            record_id=legacy_op_id,
                            authorization_action="project.manage",
                            input_version=source_revision_id,
                            task_id=t_legacy,
                            control_revision=1,
                        )

                    # 使用维护权限为两个测试任务写入合规完成报告并置为 completed，并将 rv_op_id 绑定到任务 A（同步更新 digest）
                    from database.commands import commands as commands_table

                    with UnitOfWork(admin_engine) as uow:
                        now_comp = uow.connection.scalar(select(func.clock_timestamp())).astimezone(UTC)
                        for tid, tag in ((t_with_diag, "diag"), (t_legacy, "legacy")):
                            t_row = uow.connection.execute(
                                select(tasks).where(tasks.c.task_id == tid)
                            ).mappings().one()
                            cur_ver = int(t_row["version"])
                            cur_ctrl = int(t_row["control_revision"])
                            cur_inv = int(t_row["input_validity_revision"])
                            comp_req = TaskControlRequest(
                                action="complete_task",
                                expected_control_revision=cur_ctrl,
                                expected_input_validity_revision=cur_inv,
                            )
                            task_scope = ResourceScope(project_id=project_id, resource_kind="task", resource_id=tid)
                            comp_cmd_id = f"cmd-comp-{tag}-{uuid4().hex[:10]}"
                            base_env = CommandEnvelope(
                                command_id=comp_cmd_id,
                                idempotency_key=f"idem-comp-{tag}-{uuid4().hex[:8]}",
                                caller=hub.actor.principal,
                                scope=task_scope,
                                target=task_scope,
                                action="task.command",
                                request_schema_revision=TASK_CONTROL_SCHEMA,
                                expected_resource_revision=cur_ver,
                                request_digest=_sha256_text("placeholder"),
                            )
                            comp_env = base_env.model_copy(
                                update={"request_digest": auth_request_digest(base_env, comp_req)}
                            )
                            _, comp_auth = _save_seed_command(uow, hub.actor, project_id, f"seed-comp-auth-{tag}-r1", tid)
                            uow.connection.execute(insert(commands_table).values(
                                command_id=comp_env.command_id,
                                caller_kind=comp_env.caller.kind,
                                subject_id=comp_env.caller.subject_id,
                                delegator_id=comp_env.caller.delegator_id,
                                project_id=project_id,
                                resource_kind=comp_env.scope.resource_kind,
                                resource_id=comp_env.scope.resource_id,
                                idempotency_key=comp_env.idempotency_key,
                                request_schema_revision=comp_env.request_schema_revision,
                                request_digest=comp_env.request_digest,
                                envelope_json=comp_env.model_dump(mode="json"),
                                status_code=200,
                                result_json={"outcome": "completed", "task_id": tid},
                                audit_session_id=hub.actor.session_id,
                                authorization_decision_id=comp_auth.decision_id,
                            ))
                            rep_id = f"report-{tag}-{uuid4().hex[:10]}"
                            ref = lambda kind, oid, rev="1": EngineeringRef(
                                kind=kind, object_id=oid, revision=rev, authority="tasks",
                                digest=_sha256_text(f"{kind}:{oid}:{rev}"), digest_algorithm="sha256",
                            )
                            report = TaskCompletionReport(
                                report_id=rep_id,
                                task_id=tid,
                                completion_command=TaskControlCommand(envelope=comp_env, request=comp_req),
                                committed_version=cur_ver + 1,
                                committed_control_revision=cur_ctrl + 1,
                                committed_at_utc=now_comp,
                                basis=CompletionBasis(
                                    requirement_ref=ref("requirement", f"req-{tag}"),
                                    acceptance_assets_ref=ref("acceptance_assets", f"acc-{tag}"),
                                    final_candidate_ref=ref("candidate", f"cand-{tag}"),
                                    integrated_source_ref=ref("source", f"src-{tag}", "a" * 40),
                                    input_set_ref=ref("input_set", f"inp-{tag}"),
                                    input_validity_revision=cur_inv,
                                    required_check_ids=("build_verified",),
                                    required_evidence_refs=(ref("evidence", f"ev-{tag}"),),
                                    human_test=HumanTestCompletionFact(
                                        policy_ref=ref("policy", f"ht-{tag}"),
                                        is_completion_gate=False,
                                        policy_current=True,
                                    ),
                                ),
                            )
                            uow.connection.execute(insert(task_completion_reports).values(
                                report_id=rep_id,
                                task_id=tid,
                                command_id=comp_env.command_id,
                                report_json=report.model_dump(mode="json"),
                                report_digest=contract_digest(report),
                            ))
                            uow.connection.execute(
                                update(tasks)
                                .where(tasks.c.task_id == tid)
                                .values(
                                    state="completed",
                                    version=cur_ver + 1,
                                    control_revision=cur_ctrl + 1,
                                    ordinary_progress_closed=True,
                                    completion_report_id=rep_id,
                                )
                            )
                        reloaded_a = read_release_validation(uow.connection, project_id, rv_op_id)
                        assert reloaded_a is not None
                        bound_a = reloaded_a.model_copy(update={"source_kind": "task_merge", "task_id": t_with_diag})
                        uow.connection.execute(
                            update(release_validations)
                            .where(release_validations.c.operation_id == rv_op_id)
                            .values(
                                source_kind="task_merge",
                                task_id=t_with_diag,
                                value_json=bound_a.model_dump(mode="json"),
                                digest=delivery_digest(bound_a),
                            )
                        )

                    # 校验历史旧记录操作详情兼容且有清晰中文说明
                    legacy_detail = get_project_operation(hub.api.control, hub.actor, project_id, legacy_op_id)
                    assert "diagnostic" not in legacy_detail.detail
                    assert "服务容器未进入预期运行状态" in (legacy_detail.summary.summary or "")
                    assert "release_validation_service_unconfirmed" in (legacy_detail.summary.summary or "")
                    passed.append("db_legacy_record_without_diagnostic_compatible")

                    # 校验两个任务在任务详情（单查）、任务列表（批查）与收件箱 100% 一致
                    delivery_app = DeliveryApplication(
                        hub.api.normal, hub.api.control,
                        enqueue_deployment=lambda *_a, **_k: None,
                        autopilot_client=hub.client,
                    )
                    with ExitStack() as stack:
                        app = build_queries_app(
                            hub,
                            delivery_app=delivery_app,
                            releases_app=releases_app,
                            sync_epoch="rv-diag-sync-epoch",
                        )
                        app.dependency_overrides[AUTH_MOD.normal_actor] = lambda: hub.actor
                        app.dependency_overrides[AUTH_MOD.control_actor] = lambda: hub.actor
                        api = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
                        stack.callback(api.close)

                        listed_tasks = {
                            item["task_id"]: item
                            for item in api.get(f"/api/projects/{project_id}/tasks", params={"limit": 50}).json()["items"]
                        }

                        for tid, expected_code, expected_fragment in (
                            (t_with_diag, "release_validation_step_unconfirmed", "健康与运行验证"),
                            (t_legacy, "release_validation_service_unconfirmed", "服务容器未进入预期运行状态"),
                        ):
                            detail_resp = api.get(f"/api/tasks/{tid}")
                            assert detail_resp.status_code == 200, detail_resp.text
                            detail_task = detail_resp.json()
                            batch_task = listed_tasks[tid]

                            assert detail_task["stage"] == batch_task["stage"] == "needs_attention"
                            assert detail_task["attention"] == batch_task["attention"], (
                                tid, detail_task["attention"], batch_task["attention"],
                            )
                            att = detail_task["attention"]
                            assert att["kind"] == "blocked"
                            assert att["code"] == expected_code
                            assert expected_fragment in att["summary"], att["summary"]
                            assert "发布前运行验证未通过" in att["summary"] and "未能自动生成 Release" in att["summary"]
                            assert att["next_action"] == "点击「查看验证失败原因」查看具体步骤与容器日志，修复后重新发起发布验证。"

                    passed.append("db_task_attention_single_and_batch_100_percent_consistent")
                finally:
                    admin_engine.dispose()
                    _make_tree_writable(hub.directory)

    return passed


def main() -> int:
    report = {
        "status": "passed",
        "remote_agent_checks": test_remote_agent_failure_diagnostic_and_cleanup_order(),
        "unit_checks": test_task_progress_eval_unit_and_error_catalog(),
        "db_checks": test_db_validation_diagnostic_persistence_queries_and_task_consistency(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
