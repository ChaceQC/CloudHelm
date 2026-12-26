"""第 4 组（AUTO-06）：三组端到端无人值守验收场景（真实 DBOS Worker + 离线模拟模型 + 模拟 Remote Agent + 真实重启 Worker）。"""

from __future__ import annotations

import base64
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
from functools import partial
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
from threading import Thread
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dbos import DBOS
from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
from sqlalchemy import func, select, update
import yaml

from database.connection import create_business_pools, create_engine_from_settings
from database.settings import DatabaseSettings
from database.uow import UnitOfWork
from modules.agent_runtime import application as agent_app_mod
from modules.agent_runtime.model_config_application import ModelConfigApplication
from modules.builds.commands import settle_build_delivery_in_uow
from modules.builds.queries import read_build_intent
from modules.builds.receipts import (
    _CONTENT_PROOF,
    _EXECUTION_PROOF,
    _VerifiedBuildContent,
    _VerifiedBuildObservation,
    register_verified_build_content,
    register_verified_build_observation,
)
from modules.collaboration.application import TaskApplication
from modules.collaboration.tables import task_completion_reports, tasks
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_tables import delivery_config_todos
from modules.delivery.preauthorization import environment_authorization
from modules.delivery.remote_application import RemoteApplication
from modules.execution.registry import register_pool_in_uow, register_runner_in_uow
from modules.integration import final_verification
from modules.integration.human_tests import HumanTestApplication
from modules.integration.merge_builds import read_snapshot_bytes
from modules.operations.incidents import evaluate as evaluate_incidents
from modules.operations.sampling import next_remote_probes, record_remote_probes
from modules.operations.repair_tables import incident_repairs
from modules.operations.response_tables import incident_remediation_states
from modules.operations.tables import incidents, probe_samples, probe_schedules
from modules.projects.commands import ProjectApplication
from modules.projects.deployment_adoption import create_project_task
from modules.projects.tables import project_deliveries, projects
from modules.queries.delivery_progress import delivery_progress
from modules.releases.tables import release_validations, releases
from modules.repositories.tables import repositories
from modules.sandboxes.preview_profiles import describe_preview_profile
from modules.sync.tables import event_log
from modules.workflow.tables import autopilot_jobs, workflow_bindings
from modules.workspaces.git_objects import managed_repository_slot
from packages.contracts.agent.model_configs import UpsertModelConfigRequest
from packages.contracts.common.primitives import delivery_digest
from packages.contracts.common.references import EngineeringRef
from packages.contracts.deployments.preauthorization import EnvironmentScope, SetEnvironmentAuthorization
from packages.contracts.deployments.records import EnvironmentState, ObservedService
from packages.contracts.deployments.requests import (
    ApproveDeploymentPlanRequest,
    CreateEnvironmentConfigRequest,
)
from packages.contracts.execution.protocol import (
    ExecutorReceipt,
    LIFECYCLE_PROTOCOL,
    RunnerRegistration,
)
from packages.contracts.execution.resources import ResourceVector
from packages.contracts.integration.human_tests import HumanTestConclusionRequest, StartHumanTestRequest
from packages.contracts.integration.verification import VerificationReport
from packages.contracts.nodes.remote_channel import RemotePoll
from packages.contracts.operations.probes import ProbeReport, ProbeResult, ProbeSettings
from packages.contracts.projects.settings import (
    DeliveryPolicy,
    ProjectAutomationSettings,
    UpdateProjectAutomationRequest,
)
from packages.contracts.releases.artifacts import (
    ArtifactContent,
    OCI_CONFIG,
    OCI_LAYER,
    OCI_MANIFEST,
    OciDescriptor,
)
from packages.contracts.releases.build_records import (
    BuildExecutionArtifact,
    BuildExecutionObservation,
    build_artifact_record,
)
from packages.contracts.releases.compose import COMPOSE_CONTRACT, ComposeEnvironmentConfig
from packages.contracts.tasks.requests import CreateProjectTask
from packages.contracts.workspaces.git import RegisteredGitSource
from tests.fixtures.agent_mock import FastDevRouter, QUEUES, _extract_round_state, _sse_tool_call
from tests.fixtures.hub import client_for, guard
from tests.fixtures.runner import configuration as runner_configuration
from tests.fixtures.samples.__main__ import export as export_sample, git, start as init_git
from tests.fixtures.workspace import engineering
from tests.integration.delivery.deployment_requirements import _import as import_handbook_source
from tests.integration.execution.resource_access import register_host
from tests.integration.operations import phase6_operations as p6
from tests.integration.queries._support import (
    API_SCHEMA,
    DEFAULT_QUOTA,
    HOST_CAPACITY,
    build_queries_app,
    create_project,
    create_secret_key_file,
    create_target_and_env,
    fake_inspect_delivery,
    utc_now_iso,
)

ENG_REGISTRY_MOD = importlib.import_module("services.dev-runner.engineering_registry")
WORKER_RUNTIME_MOD = importlib.import_module("services.hub-worker.runtime")
RESOURCE_CHANNEL_MOD = importlib.import_module("services.dev-runner.resource_channel")
REMOTE_VAL_MOD = importlib.import_module("services.remote-agent.release_validation")
LIMITS_MOD = importlib.import_module("services.dev-runner.resource_limits")

PAGE_PATH = "site/src/index.html"
COMPOSE_PATH = "compose.yaml"
BANNER_CHECK_TEXT = "观星指南：远离光污染"
HOTFIX_TEXT = "HOTFIX_V1_RESOLVED"
UNRELEASED_MAIN_MARKER = "UNRELEASED_MAIN_FEATURE_ONLY"


def _sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _wait_for(predicate, *, timeout: float = 90.0, label: str = "condition", debug=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(0.15)
    info = debug() if callable(debug) else ""
    raise AssertionError(f"等待 {label} 超时（>{timeout}s）：{info}")


def _fast_build_e2e(executor, operation_id: str) -> dict[str, object]:
    """按构建定义登记完全合法的构建内容（含 artifact_catalog）和执行观测，并同事务唤醒源码交付。"""
    with UnitOfWork(executor.engine) as uow:
        _, record = read_build_intent(uow.connection, operation_id)
        now = datetime.now(UTC)
        artifacts = []
        exec_artifacts = []
        contents = []
        for role in record.fixed_inputs.definition.output_roles:
            arch_digest = _sha(f"e2e-arch:{operation_id}:{role}")
            man_digest = _sha(f"e2e-man:{operation_id}:{role}")
            cfg_digest = _sha(f"e2e-cfg:{operation_id}:{role}")
            layer_digest = _sha(f"e2e-layer:{operation_id}:{role}")
            storage_id = "oci-" + arch_digest.removeprefix("sha256:")
            content = ArtifactContent(
                storage_id=storage_id,
                archive_digest=arch_digest,
                archive_bytes=4096,
                platform=record.fixed_inputs.definition.platform,
                manifest=OciDescriptor(media_type=OCI_MANIFEST, digest=man_digest, size_bytes=256),
                config=OciDescriptor(media_type=OCI_CONFIG, digest=cfg_digest, size_bytes=256),
                image_id=cfg_digest,
                layers=(OciDescriptor(media_type=OCI_LAYER, digest=layer_digest, size_bytes=1024),),
            )
            contents.append(content)
            artifacts.append(build_artifact_record(role, content))
            exec_artifacts.append(BuildExecutionArtifact(
                role=role,
                storage_id=storage_id,
                manifest_digest=man_digest,
                config_digest=cfg_digest,
                loaded_image_id=cfg_digest,
                docker_identity_kind="oci_config",
                platform=record.fixed_inputs.definition.platform,
            ))
        register_verified_build_content(
            uow,
            operation_id,
            _VerifiedBuildContent(
                operation_id=operation_id,
                build_input_digest=record.build_input_digest,
                artifacts=tuple(artifacts),
                observed_at=now,
                _proof=_CONTENT_PROOF,
                contents=tuple(contents),
            ),
        )
        method_ref = EngineeringRef(
            kind="method",
            object_id="e2e-fast-build",
            revision="1",
            authority="execution",
            digest=_sha("e2e-fast-build"),
            digest_algorithm="sha256",
        )
        obs = BuildExecutionObservation(
            observation_id="obs-" + uuid4().hex,
            operation_id=operation_id,
            request_digest=record.request_digest,
            build_input_digest=record.build_input_digest,
            executor_instance_id="e2e-builder-1",
            executor_generation=1,
            closure="ended_reconciled",
            exit_code=0,
            artifacts=tuple(exec_artifacts),
            method_ref=method_ref,
            observed_at=now,
        )
        register_verified_build_observation(
            uow, operation_id, _VerifiedBuildObservation(observation=obs, _proof=_EXECUTION_PROOF),
        )
        settle_build_delivery_in_uow(uow, record, state="succeeded", autopilot_client=executor.client)
    return {"operation_id": operation_id, "state": "succeeded"}


@contextmanager
def _serve_site_e2e(executor, _resources, build, entry, *_):
    snapshot = build.record.fixed_inputs.candidate
    with executor.registry.admit(0) as storage:
        files = read_snapshot_bytes(executor, storage, entry, snapshot)
    routes = {
        "/": files[PAGE_PATH],
        "/help": files[PAGE_PATH],
        "/app.js": files.get("site/src/app.js", b""),
    }

    class _SiteHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path in routes else 404)
            self.end_headers()
            self.wfile.write(routes.get(self.path, b""))

        def log_message(self, format, *args):
            return

    with HTTPServer(("127.0.0.1", 0), _SiteHandler) as server, ExitStack() as stack:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        address, port = server.server_address
        target = {"ipv4": address, "port": port}
        instance = SimpleNamespace(
            ready={"targets": {"site": target}},
            prepare_phase=lambda phase: {"phase": phase, "commit": snapshot.candidate_commit},
        )
        yield instance, f"http://{address}:{port}"


class _ModelStateStore:
    """在主进程与独立 Worker 子进程之间安全共享离线模型模式和只读核验记录。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        if not self.path.exists():
            self._write({"mode": "safe_default_param", "repair_seen_files": [], "repair_seen_page": ""})

    def _read(self) -> dict:
        with self.path.open("r", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            try:
                return json.load(fh)
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                fh.truncate()
                json.dump(data, fh, ensure_ascii=False)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def update(self, **fields) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                raw = fh.read().strip()
                data = json.loads(raw) if raw else {}
                data.update(fields)
                fh.seek(0)
                fh.truncate()
                json.dump(data, fh, ensure_ascii=False)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    @property
    def mode(self) -> str:
        return str(self._read().get("mode", "safe_default_param"))

    @mode.setter
    def mode(self, value: str) -> None:
        self.update(mode=value)

    @property
    def repair_seen_files(self) -> list[str]:
        return list(self._read().get("repair_seen_files") or ())

    @repair_seen_files.setter
    def repair_seen_files(self, value: list[str]) -> None:
        self.update(repair_seen_files=list(value))

    @property
    def repair_seen_page(self) -> str:
        return str(self._read().get("repair_seen_page") or "")

    @repair_seen_page.setter
    def repair_seen_page(self, value: str) -> None:
        self.update(repair_seen_page=value)


class _OfflineAutopilotModel(FastDevRouter):
    """覆盖全自动开发、只读故障调查、隔离修复和故意失败返工的确定性离线模型。"""

    def __init__(self, state_store: _ModelStateStore) -> None:
        super().__init__()
        self._state = state_store

    @property
    def mode(self) -> str:
        return self._state.mode

    @property
    def repair_seen_files(self) -> list[str]:
        return self._state.repair_seen_files

    @repair_seen_files.setter
    def repair_seen_files(self, value: list[str]) -> None:
        self._state.repair_seen_files = value

    @property
    def repair_seen_page(self) -> str:
        return self._state.repair_seen_page

    @repair_seen_page.setter
    def repair_seen_page(self, value: str) -> None:
        self._state.repair_seen_page = value

    def respond(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        tool_names = {tool["function"]["name"] for tool in body.get("tools", ())}

        # 1. 只读故障调查 Agent（operator）
        if "incident_read" in tool_names:
            return self._respond_operator(model, body["messages"])

        # 2. 开发 Agent（developer）
        ctx, returns = _extract_round_state(body["messages"])
        workspace_id = (ctx.get("workspace") or {}).get("workspace_id")
        if not workspace_id:
            return super().respond(request)

        # 若已提交候选且 await 完成 -> 返回 candidate_ready
        last_submit = next((c for n, c in reversed(returns) if n == "workspace_submit_candidate"), None)
        last_await = next((c for n, c in reversed(returns) if n == "await_operation"), None)
        if last_submit is not None and last_await is not None and last_await.get("operation_id") == last_submit["operation_id"]:
            return _sse_tool_call(model, self._next_id("cand-ready"), "final_result", {
                "reason": "candidate_ready",
                "summary": f"已完成代码与配置更新（模式：{self.mode}）并提交候选。",
                "next_action": "自动合并验收并推进发布。",
                "candidate_operation_id": last_submit["operation_id"],
            })
        if last_submit is not None:
            return _sse_tool_call(model, self._next_id("await-cand"), "await_operation", {
                "operation_id": last_submit["operation_id"],
            })

        # 如果有刚发出的 patch 尚未 await -> 先 await
        patches = [(i, c) for i, (n, c) in enumerate(returns) if n == "workspace_apply_patch"]
        if patches:
            last_patch_idx, last_patch = patches[-1]
            op_id = last_patch.get("operation_id")
            if op_id and not any(n == "await_operation" and c.get("operation_id") == op_id for n, c in returns):
                return _sse_tool_call(model, self._next_id("await-patch"), "await_operation", {"operation_id": op_id})
            # 获取最新 workspace_status
            statuses_after = [c for i, (n, c) in enumerate(returns) if n == "workspace_status" and i > last_patch_idx]
            if not statuses_after:
                return _sse_tool_call(model, self._next_id("status-post"), "workspace_status", {"workspace_id": workspace_id})
            latest_status = statuses_after[-1]
        else:
            statuses = [c for n, c in returns if n == "workspace_status"]
            if not statuses:
                return _sse_tool_call(model, self._next_id("status-pre"), "workspace_status", {"workspace_id": workspace_id})
            latest_status = statuses[-1]

        b = latest_status["binding"]

        # 决定本模式需要改哪些文件（按顺序执行，全部改完再提交候选）
        if self.mode == "safe_default_param":
            targets = [COMPOSE_PATH, PAGE_PATH]
        elif self.mode == "require_client_cert":
            targets = [COMPOSE_PATH, PAGE_PATH]
        else:
            targets = [PAGE_PATH]

        patched_paths = [c.get("path") for n, c in returns if n == "workspace_apply_patch"]
        # 如果是 repair 模式，记录工作区文件列表和页面原文以核验不包含主线未发布特性
        if self.mode in {"hotfix_v1", "always_fail_rework"} and not self.repair_seen_files:
            files_in_ws = [item.get("path", "") for item in (latest_status.get("files") or ())]
            self.repair_seen_files = files_in_ws

        if len(patches) >= len(targets):
            return _sse_tool_call(model, self._next_id("submit"), "workspace_submit_candidate", {
                "workspace_id": b["workspace_id"],
                "expected_workspace_revision": b["workspace_revision"],
                "expected_write_generation": b["write_generation"],
                "expected_manifest_digest": latest_status["manifest_digest"],
            })

        next_path = targets[len(patches)]
        read_after_idx = patches[-1][0] if patches else -1
        read_entry = next(
            (c for i, (n, c) in enumerate(returns) if i > read_after_idx and n == "workspace_read_file"),
            None,
        )
        if read_entry is None:
            return _sse_tool_call(model, self._next_id("read"), "workspace_read_file", {
                "workspace_id": workspace_id, "path": next_path,
            })

        content = read_entry["content"]
        if next_path == PAGE_PATH and self.mode in {"hotfix_v1", "always_fail_rework"}:
            self.repair_seen_page = content

        if next_path == COMPOSE_PATH:
            doc = yaml.safe_load(content)
            if self.mode == "safe_default_param":
                doc["services"]["site"].setdefault("environment", {})["APP_BANNER"] = "${APP_BANNER:-星空指南默认横幅}"
            elif self.mode == "require_client_cert":
                xc = doc.setdefault("x-cloudhelm", {"contract": COMPOSE_CONTRACT})
                xc.setdefault("secret_refs", {})["client_cert"] = {
                    "kind": "file",
                    "target": "/run/secrets/client.p12",
                    "services": ["site"],
                }
            new_compose = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
            return _sse_tool_call(model, self._next_id("patch-compose"), "workspace_apply_patch", {
                "workspace_id": b["workspace_id"],
                "path": COMPOSE_PATH,
                "expected_workspace_revision": b["workspace_revision"],
                "expected_write_generation": b["write_generation"],
                "expected_manifest_digest": latest_status["manifest_digest"],
                "expected_file_digest": read_entry["digest"],
                "old_text": content,
                "new_text": new_compose,
            })

        # 修改 PAGE_PATH
        h1_line = next(line.strip() for line in content.splitlines() if "<h1>" in line)
        if self.mode == "always_fail_rework":
            # 故意不写入验收要求文本，每次微调计数器以确保候选不同且持续验收失败
            replacement = f"<h1>观星手册-故障未修-{self.seq}</h1>"
        elif self.mode == "hotfix_v1":
            replacement = f"<h1>观星手册</h1><p>{BANNER_CHECK_TEXT}</p><p>{HOTFIX_TEXT}</p>"
        else:
            replacement = f"<h1>观星手册</h1><p>{BANNER_CHECK_TEXT}</p>"
        return _sse_tool_call(model, self._next_id("patch-page"), "workspace_apply_patch", {
            "workspace_id": b["workspace_id"],
            "path": PAGE_PATH,
            "expected_workspace_revision": b["workspace_revision"],
            "expected_write_generation": b["write_generation"],
            "expected_manifest_digest": latest_status["manifest_digest"],
            "expected_file_digest": read_entry["digest"],
            "old_text": h1_line,
            "new_text": replacement,
        })

    def _respond_operator(self, model: str, messages: list[dict]) -> httpx.Response:
        done_tools = []
        by_id: dict[str, str] = {}
        for msg in messages:
            for tc in msg.get("tool_calls") or ():
                by_id[tc["id"]] = tc["function"]["name"]
            if msg.get("role") == "tool":
                done_tools.append(by_id.get(msg.get("tool_call_id", ""), ""))
        if "incident_read" not in done_tools:
            return _sse_tool_call(model, self._next_id("op-read"), "incident_read", {})
        if "incident_version" not in done_tools:
            return _sse_tool_call(model, self._next_id("op-ver"), "incident_version", {})
        if "incident_evidence" not in done_tools:
            return _sse_tool_call(model, self._next_id("op-ev"), "incident_evidence", {"service": "site"})
        return _sse_tool_call(model, self._next_id("op-final"), "final_result", {
            "evidence": "线上探针连续失败，确认需要修复 site 页面处理逻辑。",
            "inferences": "当前上线版本存在页面缺陷，需基于线上实际提交创建修复分支。",
            "unknowns": "无额外未知项。",
            "suggestions": "创建代码修复任务并自动发布回原环境。",
            "requested_action": "request_repair",
        })


class _ValidationChannel:
    """发布验证专用资源通道模拟（文件锁持久化回执，支持跨真实 Worker 重启复用工作盘）。"""

    def __init__(self, registration, receipts_file: Path):
        self.registration = registration
        self._file = receipts_file

    def _mutate(self, fn):
        self._file.parent.mkdir(parents=True, exist_ok=True)
        with self._file.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                raw = fh.read().strip()
                data = json.loads(raw) if raw else {}
                out = fn(data)
                fh.seek(0)
                fh.truncate()
                json.dump(data, fh, ensure_ascii=False)
                fh.flush()
                return out
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _load(self, key: str) -> ExecutorReceipt | None:
        if not self._file.exists():
            return None
        with self._file.open("r", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
            try:
                raw = fh.read().strip()
                data = json.loads(raw) if raw else {}
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        item = data.get(key)
        return ExecutorReceipt.model_validate(item) if item is not None else None

    def accept(self, request, *, backend):
        self.request = request
        rec = ExecutorReceipt(
            protocol_revision=LIFECYCLE_PROTOCOL,
            identity=request.identity,
            request_digest=request.request_digest,
            sequence=1,
            state="accepted",
        )
        self._mutate(lambda d: d.__setitem__(request.identity.reservation_id, rec.model_dump(mode="json")))

    def start(self, key, check):
        check()
        binding = LIMITS_MOD.process_binding(self.request)

        def _upd(d):
            cur = ExecutorReceipt.model_validate(d[key])
            nxt = cur.model_copy(update={"sequence": 2, "state": "running", "process_binding": binding})
            d[key] = nxt.model_dump(mode="json")

        self._mutate(_upd)

    def query(self, key):
        return self._load(key)

    def stop(self, key):
        def _upd(d):
            if key not in d:
                return
            cur = ExecutorReceipt.model_validate(d[key])
            nxt = cur.model_copy(update={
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
            d[key] = nxt.model_dump(mode="json")

        self._mutate(_upd)


def _fake_validation_container_run(resources, storage, group, run_id, build, configuration, progress):
    progress("service_update")
    artifacts = {item.role: item for item in build.content.artifacts}
    started_at = datetime.now(UTC) - timedelta(seconds=35)
    finished_at = datetime.now(UTC) - timedelta(seconds=2)
    services_state = {
        role: ObservedService(
            manifest_digest=art.manifest_digest,
            config_digest=art.config_digest,
            loaded_image_id=art.config_digest,
            docker_identity_kind="oci_config",
            state="running",
        )
        for role, art in artifacts.items()
    }
    return {
        "step_input_digests": {"artifact_prepare": delivery_digest({"val_run": run_id})},
        "archive_digests": {role: art.archive_digest for role, art in artifacts.items()},
        "configuration_digest": delivery_digest(configuration),
        "database_postchecks": (),
        "state": EnvironmentState(
            environment_revision=1,
            config_revision_id=configuration.config_revision_id,
            services=services_state,
        ).model_dump(mode="json"),
        "health_started_at": started_at.isoformat(),
        "health_finished_at": finished_at.isoformat(),
        "health_samples": 3,
    }


def _register_validation_runners(admin):
    with UnitOfWork(admin) as uow:
        return register_host(uow, runner_configuration().registrations[0], preview=True)


def _worker_subprocess_main(config: dict, ready_evt, stop_evt, err_queue) -> None:
    """在独立操作系统子进程中启动真实 DBOS Worker，保证重启时彻底清空进程状态与工作流注册表。"""
    try:
        os.environ["CLOUDHELM_STATE_ROOT"] = config["state_root"]
        os.environ["CLOUDHELM_DELIVERY_SECRET_KEY_FILE"] = config["secret_key_file"]
        settings = DatabaseSettings(role="worker", url=SecretStr(config["worker_db_url"]))
        worker_pools = create_business_pools(settings)
        system = create_engine_from_settings(settings, purpose="dbos")
        client = client_for(system)
        mini_hub = SimpleNamespace(
            worker=worker_pools,
            api=worker_pools,
            client=client,
            directory=Path(config["hub_directory"]),
        )
        process_runner = RunnerRegistration.model_validate(config["process_runner"])
        backing_runner = RunnerRegistration.model_validate(config["backing_runner"])
        receipts_file = Path(config["receipts_file"])
        model = _OfflineAutopilotModel(_ModelStateStore(Path(config["model_state_file"])))

        with ExitStack() as stack:
            stack.callback(worker_pools.dispose)
            stack.callback(system.dispose)
            executor = stack.enter_context(engineering(mini_hub))
            executor.registry.storage.observe = lambda: None
            executor.registry.storage.archive_root = mini_hub.directory / "artifacts"
            executor.registry.storage.archive_root.mkdir(parents=True, exist_ok=True)
            executor.registry.storage.admission = SimpleNamespace(
                directory=mini_hub.directory,
                snapshot=SimpleNamespace(accounted_backing_bytes=backing_runner.maximum.disk_bytes),
            )
            executor.registry.registration = SimpleNamespace(storage=executor.registry.storage)
            executor._development.registered_readers = lambda binding: ()
            executor.build = partial(_fast_build_e2e, executor)
            executor.resources._configuration = lambda: (process_runner, backing_runner)

            tasks_app = TaskApplication(worker_pools.normal, worker_pools.control, client, build_control=executor)
            agents_app = agent_app_mod.AgentRuntimeApplication(
                worker_pools.normal,
                client,
                control_engine=worker_pools.control,
                source_loader=executor.load_source_context,
                code_reader=executor.read_source_code,
                workspace_reader=executor.read_workspace_code,
                workspace_editor=executor.read_workspace_code,
                stage_workspace_content=executor.stage_mutation_content,
                development_application=executor.development,
            )
            turn = partial(agent_app_mod.run_turn, transport=httpx.MockTransport(model.respond))
            stack.enter_context(patch.object(agent_app_mod, "run_turn", turn))
            stack.enter_context(patch("modules.workspaces.candidate_freeze._container_ids", lambda: ()))
            stack.enter_context(patch.object(final_verification, "_instance", _serve_site_e2e))
            stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            stack.enter_context(patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=executor.registry))
            stack.enter_context(patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=executor.registry.registration))
            stack.enter_context(
                patch.object(RESOURCE_CHANNEL_MOD, "ResourceChannel", lambda reg: _ValidationChannel(reg, receipts_file))
            )
            stack.enter_context(patch.object(REMOTE_VAL_MOD, "run", side_effect=_fake_validation_container_run))
            stack.enter_context(patch.multiple(WORKER_RUNTIME_MOD, WORKER_QUEUES=QUEUES, MAINTENANCE_SCHEDULES={}))
            stack.callback(DBOS.destroy, destroy_registry=True, workflow_completion_timeout_sec=5)
            WORKER_RUNTIME_MOD._start_dbos(
                tasks_app,
                system,
                config["installation_id"],
                executor,
                agents_app,
                experimental_parallel_models=False,
            )
            ready_evt.set()
            while not stop_evt.is_set():
                stop_evt.wait(0.1)
    except Exception as exc:
        err_queue.put(f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
        ready_evt.set()


@contextmanager
def _e2e_worker(fixture, hub, model: _ModelStateStore, *, process_runner, backing_runner, receipts_file: Path, secret_key_file: Path):
    """在独立子进程中启动真实 DBOS Worker；退出即真正终止进程，再次进入即真实重启。"""
    ctx = multiprocessing.get_context("spawn")
    ready_evt = ctx.Event()
    stop_evt = ctx.Event()
    err_queue = ctx.Queue()
    cfg = {
        "state_root": os.environ["CLOUDHELM_STATE_ROOT"],
        "secret_key_file": str(secret_key_file),
        "worker_db_url": fixture.settings("worker").url.get_secret_value(),
        "installation_id": fixture.baseline.installation_id,
        "hub_directory": str(hub.directory),
        "model_state_file": str(model.path),
        "receipts_file": str(receipts_file),
        "process_runner": process_runner.model_dump(mode="json"),
        "backing_runner": backing_runner.model_dump(mode="json"),
    }
    proc = ctx.Process(target=_worker_subprocess_main, args=(cfg, ready_evt, stop_evt, err_queue), daemon=True)
    proc.start()
    try:
        if not ready_evt.wait(30.0):
            raise RuntimeError("独立 DBOS Worker 子进程启动超时（>30s）")
        if not err_queue.empty():
            raise RuntimeError(f"独立 DBOS Worker 子进程启动失败：\n{err_queue.get_nowait()}")
        yield proc
    finally:
        stop_evt.set()
        proc.join(timeout=15.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5.0)
        if not err_queue.empty():
            # 启动之后退出前若产生未捕获异常则记录
            pass


def _setup_site_repo(directory: Path, *, name: str) -> Path:
    repo = directory / name
    export_sample(repo, "static-site", "site")
    export_sample(repo, "static-site/delivery")
    desc_path = repo / "cloudhelm.project.json"
    desc = json.loads(desc_path.read_text(encoding="utf-8"))
    desc["acceptance"]["http_checks"][0]["body_contains"] = BANNER_CHECK_TEXT
    desc["preview"] = {"mode": "none"}
    desc_path.write_text(json.dumps(desc, ensure_ascii=False), encoding="utf-8")
    init_git(repo)
    return repo


def _configure_model(hub, project_id: str, config_id: str) -> None:
    code, saved = ModelConfigApplication(hub.api.normal, hub.api.control).upsert_config(
        hub.actor,
        UpsertModelConfigRequest(
            config_id=config_id,
            display_name="AUTO-06 离线确定性模型",
            auth_mode="none",
            api_protocol="openai_chat_completions",
            base_url="https://offline.invalid/v1",
            default_model_name="offline",
            set_as_default=True,
            models=({"model_id": "offline", "pricing": {"basis": "free"}},),
        ),
        project_id=project_id,
        idempotency_key=f"cfg-{project_id}-{config_id}",
    )
    assert code == 201, saved


def _drive_remote_deploy_once(
    remote: RemoteApplication,
    token: str,
    target,
    *,
    timeout: float = 60.0,
    debug=None,
    fail_fast_engine=None,
    project_id: str | None = None,
):
    """轮询模拟 Remote Agent，领取部署操作并完成全部步骤与确认观测上报。"""
    poll_req = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)

    def _poll_ready():
        res = remote.poll(SecretStr(token), poll_req)
        if res.kind == "deployment" and res.deployment is not None:
            return res.deployment
        if fail_fast_engine is not None and project_id is not None:
            with fail_fast_engine.connect() as db:
                proj_wf_ids = set(
                    db.scalars(select(autopilot_jobs.c.workflow_id).where(autopilot_jobs.c.project_id == project_id)).all()
                )
                err_wfs = [
                    dict(r)
                    for r in db.exec_driver_sql(
                        "SELECT workflow_uuid, name, status, queue_name, left(coalesce(error,''), 300) AS err "
                        "FROM dbos.workflow_status WHERE status = 'ERROR' ORDER BY created_at DESC LIMIT 10"
                    ).mappings().all()
                    if r["workflow_uuid"] in proj_wf_ids
                ]
                failed_vals = db.execute(
                    select(
                        release_validations.c.operation_id,
                        release_validations.c.state,
                        release_validations.c.value_json["reason_code"].astext.label("reason_code"),
                    ).where(
                        release_validations.c.project_id == project_id,
                        release_validations.c.state == "failed",
                    )
                ).mappings().all()
                if err_wfs or failed_vals:
                    info = debug() if callable(debug) else ""
                    raise AssertionError(
                        f"后台工作流或发布验证失败：err_wfs={err_wfs}, "
                        f"failed_vals={[dict(r) for r in failed_vals]} | state={info}"
                    )
        return None

    deployment = _wait_for(_poll_ready, timeout=timeout, label="remote_deployment_ready", debug=debug)
    state = p6._complete_deployment(remote, token, target, deployment)
    return deployment, state


def _report_first_monitoring_pass(remote: RemoteApplication, token: str, target, binding_id: str, expected_keys: set[str]):
    poll_req = RemotePoll(executor_instance=target.executor_instance, generation=target.generation)
    bindings = remote.bindings(SecretStr(token), poll_req)
    due = [job for job in bindings.probes if job.probe_key in expected_keys]
    assert {j.probe_key for j in due} == expected_keys, (due, expected_keys)
    now = datetime.now(UTC) + timedelta(seconds=1)
    from packages.contracts.nodes.remote_channel import RemoteProbeReportRequest

    res = remote.report_probes(
        SecretStr(token),
        RemoteProbeReportRequest(
            binding_id=binding_id,
            executor_instance=target.executor_instance,
            generation=target.generation,
            observed_at=now,
            probes=tuple(
                ProbeReport(
                    job=j,
                    observed_at=now,
                    result=ProbeResult(
                        status_code=200 if j.settings.kind == "http" else None,
                        duration_ms=5,
                        passed=True,
                        reason="ok",
                    ),
                )
                for j in due
            ),
        ),
    )
    assert res.accepted == len(due), res


def _project_debug(engine, project_id: str) -> str:
    with engine.connect() as db:
        t_rows = [dict(r) for r in db.execute(select(tasks.c.task_id, tasks.c.state).where(tasks.c.project_id == project_id)).mappings()]
        j_rows = [
            dict(r) for r in db.execute(
                select(autopilot_jobs.c.action, autopilot_jobs.c.state, autopilot_jobs.c.reason_code)
                .where(autopilot_jobs.c.project_id == project_id)
                .order_by(autopilot_jobs.c.created_at.desc())
                .limit(12)
            ).mappings()
        ]
        rv_rows = [
            dict(r) for r in db.execute(
                select(
                    release_validations.c.operation_id,
                    release_validations.c.state,
                    release_validations.c.stage,
                    release_validations.c.value_json["reason_code"].astext.label("reason_code"),
                )
                .where(release_validations.c.project_id == project_id)
                .order_by(release_validations.c.created_at.desc())
                .limit(6)
            ).mappings()
        ]
        r_rows = [dict(r) for r in db.execute(select(releases.c.release_id).where(releases.c.project_id == project_id)).mappings()]
    return json.dumps({"tasks": t_rows, "jobs": j_rows, "validations": rv_rows, "releases": r_rows}, ensure_ascii=False)


def run_group4_auto06_e2e(fixture, hub) -> dict[str, object]:
    admin = create_engine_from_settings(fixture.settings("migrator"), purpose="maintenance")
    process_runner, backing_runner = _register_validation_runners(admin)
    receipts_file = hub.directory / "e2e-validation-receipts.json"
    model = _ModelStateStore(hub.directory / "e2e-model-state.json")
    projects_app = ProjectApplication(hub.api.normal)
    delivery_app = DeliveryApplication(
        hub.api.normal,
        hub.api.control,
        enqueue_deployment=importlib.import_module("modules.workflow.engineering_enqueuers").engineering_enqueuer(
            hub.client, "deployment",
        ),
        autopilot_client=hub.client,
    )
    remote = RemoteApplication(hub.worker.normal, client=hub.client)
    secret_key_file = create_secret_key_file(hub.directory, "auto06-delivery.key")
    worker_ctx = partial(
        _e2e_worker,
        fixture,
        hub,
        model,
        process_runner=process_runner,
        backing_runner=backing_runner,
        receipts_file=receipts_file,
        secret_key_file=secret_key_file,
    )

    try:
        with ExitStack() as outer_stack:
            outer_stack.enter_context(patch.dict(os.environ, {"CLOUDHELM_DELIVERY_SECRET_KEY_FILE": str(secret_key_file)}))
            eng_main = outer_stack.enter_context(engineering(hub))
            eng_main.registry.storage.archive_root = hub.directory / "artifacts"
            eng_main.registry.storage.archive_root.mkdir(parents=True, exist_ok=True)
            eng_main.registry.registration = SimpleNamespace(storage=eng_main.registry.storage)
            outer_stack.enter_context(patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_main.registry))
            outer_stack.enter_context(patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_main.registry.registration))
            outer_stack.enter_context(patch("modules.delivery.deployment_prepare.inspect_delivery", side_effect=fake_inspect_delivery))
            outer_stack.enter_context(patch("modules.delivery.deployment_application.inspect_delivery", side_effect=fake_inspect_delivery))
            app = build_queries_app(hub, delivery_app=delivery_app, sync_epoch="g4-epoch")
            auth = importlib.import_module("services.hub-api.auth")
            app.dependency_overrides[auth.normal_actor] = lambda: hub.actor
            app.dependency_overrides[auth.control_actor] = lambda: hub.actor
            api = TestClient(app, headers={"X-CloudHelm-Api-Schema": API_SCHEMA})
            outer_stack.callback(api.close)

            s1_report: dict[str, object] | None = None
            s2_report: dict[str, object] | None = None
            s3a_report: dict[str, object] | None = None
            s3b_report: dict[str, object] | None = None
            s3c_report: dict[str, object] | None = None
            sub_failures: dict[str, dict[str, object]] = {}

            def _record_failure(name: str, exc: Exception, timeline: list[dict[str, str]]) -> None:
                import traceback as _tb

                frames = [
                    f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                    for f in _tb.extract_tb(exc.__traceback__)[-8:]
                ]
                sub_failures[name] = {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc)[:2000],
                    "frames": frames,
                    "timeline": timeline,
                }

            # ==================================================================
            # 场景 1 & 场景 2：全自动正常上线 + 线上故障自动修复（隔离主线未发布改动）
            # ==================================================================
            s1_timeline: list[dict[str, str]] = []
            s2_timeline: list[dict[str, str]] = []
            try:
                s1_timeline.append({"event": "scenario1_started", "at_utc": utc_now_iso()})
                p1 = "auto06-s1-live"
                create_project(hub, p1, "AUTO-06 场景1全自动正常上线")
                _configure_model(hub, p1, "s1-model")
                repo_s1 = _setup_site_repo(hub.directory, name="repo-s1")

                with engineering(hub) as eng_init:
                    eng_init.registry.registration = SimpleNamespace(storage=eng_init.registry.storage)
                    with (
                        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_init.registry),
                        patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_init.registry.registration),
                    ):
                        imp1 = p6._import_local_git_repo(hub, p1, repo_s1, key="s1-import")
                        repo1_id = imp1.source_record.source.source_id
                        source1_ref = imp1.source_ref

                env_s1, t_s1, tok_s1 = create_target_and_env(hub, delivery_app, remote, p1, "prod")
                with hub.api.control.connect() as db:
                    p1_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == p1)))
                upd_p1 = projects_app.update_automation(
                    hub.actor,
                    p1,
                    UpdateProjectAutomationRequest(
                        expected_project_revision=p1_rev,
                        automation=ProjectAutomationSettings(
                            default_deployment_binding_ids=(env_s1,),
                            default_budget_amount="5",
                            default_budget_currency="USD",
                            max_auto_rework_attempts=2,
                            incident_investigation_budget_amount="1",
                            delivery_policy=DeliveryPolicy(
                                target_branch="main",
                                acceptance="required",
                                release="after_acceptance",
                                auto_deploy=True,
                                default_resources=DEFAULT_QUOTA,
                                monitoring="environment",
                                incident_actions=("investigate", "repair"),
                                auto_close_resolved_incidents=True,
                            ),
                        ),
                    ),
                    idempotency_key="s1-auto-settings",
                )
                assert upd_p1.status_code == 200, upd_p1.body
                grant_s1 = environment_authorization(
                    hub.api.normal,
                    hub.actor,
                    p1,
                    env_s1,
                    SetEnvironmentAuthorization(
                        expected_revision=0,
                        scope=EnvironmentScope(
                            source_id=repo1_id,
                            target_branch="main",
                            actions=("deploy", "restart", "repair"),
                            resources=HOST_CAPACITY,
                            migration="none",
                            expires_at=datetime.now(UTC) + timedelta(hours=2),
                        ),
                    ),
                    "s1-preauth",
                )
                assert grant_s1.revision == 1

                model.mode = "safe_default_param"
                with worker_ctx():
                    s1_created = create_project_task(
                        hub.agents,
                        hub.actor,
                        p1,
                        CreateProjectTask(
                            title="新增星空指南横幅与默认参数",
                            goal="更新页面并新增带安全默认值的普通参数 APP_BANNER",
                            budget={"amount": "2", "currency": "USD"},
                            expected_project_revision=upd_p1.body.project.revision,
                            source_ref=source1_ref,
                            resource_policy="project-development",
                            human_test="disabled",
                            writable_globs=(COMPOSE_PATH, PAGE_PATH),
                        ),
                        "s1-submit-req",
                    )
                    s1_delivery_id = s1_created.delivery_id
                    s1_task_id = s1_created.task.task_id
                    s1_timeline.append({"event": "requirement_submitted", "at_utc": utc_now_iso(), "delivery_id": s1_delivery_id})

                    s1_dep, s1_live_state = _drive_remote_deploy_once(
                        remote, tok_s1, t_s1, timeout=120.0,
                        debug=lambda: _project_debug(hub.api.control, p1),
                        fail_fast_engine=hub.worker.normal,
                        project_id=p1,
                    )
                    s1_timeline.append({
                        "event": "remote_deployment_confirmed",
                        "at_utc": utc_now_iso(),
                        "operation_id": s1_dep.operation_id,
                        "release_id": s1_dep.plan.release_id,
                    })

                    env_s1_view = api.get(f"/api/projects/{p1}/environments/{env_s1}").json()
                    mon_pending = env_s1_view["monitoring_observation"]
                    assert mon_pending is not None and mon_pending["status"] == "pending_first_sample", mon_pending
                    req_probe_keys = set(mon_pending["required_probe_keys"])
                    assert req_probe_keys, mon_pending

                    _report_first_monitoring_pass(remote, tok_s1, t_s1, env_s1, req_probe_keys)
                    s1_timeline.append({"event": "monitoring_first_sample_passed", "at_utc": utc_now_iso()})

                    s1_progress = delivery_progress(hub.api.control, hub.actor, p1, s1_delivery_id)
                    assert s1_progress.task_state == "completed", s1_progress
                    assert s1_progress.release_id == s1_dep.plan.release_id and s1_progress.release_valid is True
                    assert s1_progress.deployments[0].state == "succeeded"
                    assert s1_progress.deployments[0].monitoring_status == "passed"
                    assert s1_progress.final_result is not None and s1_progress.final_result.kind == "monitoring"
                    assert s1_progress.final_result.state == "passed"
                    assert s1_dep.plan.configuration.configuration.parameters.get("APP_BANNER") == "星空指南默认横幅"

                    s1_v1_release_id = s1_progress.release_id
                    with hub.api.control.connect() as db:
                        s1_v1_commit = db.scalar(
                            select(releases.c.value_json["source_commit"].astext)
                            .where(releases.c.release_id == s1_v1_release_id)
                        )
                    s1_report = {
                        "ok": True,
                        "delivery_id": s1_delivery_id,
                        "task_id": s1_task_id,
                        "build_operation_id": s1_progress.build_operation_id,
                        "release_validation_id": s1_progress.release_check.object_id if s1_progress.release_check else None,
                        "release_id": s1_v1_release_id,
                        "source_commit": s1_v1_commit,
                        "plan_id": s1_dep.plan.plan_id,
                        "deployment_operation_id": s1_dep.operation_id,
                        "default_param_applied": s1_dep.plan.configuration.configuration.parameters.get("APP_BANNER"),
                        "monitoring_status": s1_progress.deployments[0].monitoring_status,
                        "timeline": s1_timeline,
                    }

                    # ---- 场景 2：线上故障自动修复（隔离主线未发布改动）+ 触及限额停手告警 ----
                    s2_timeline.append({"event": "scenario2_started", "at_utc": utc_now_iso()})
                    with hub.api.control.connect() as db:
                        src_obj = RegisteredGitSource.model_validate(
                            db.scalar(select(repositories.c.source_json).where(repositories.c.repository_id == repo1_id))
                        )
                    bare_s1 = hub.directory / "git" / managed_repository_slot(src_obj)
                    work_unrel = hub.directory / "work-unreleased-main"
                    subprocess.run(["git", "clone", "--no-hardlinks", str(bare_s1), str(work_unrel)], check=True, capture_output=True)
                    subprocess.run(["git", "checkout", "main"], cwd=work_unrel, check=True, capture_output=True)
                    (work_unrel / "site/src/unreleased_feature.txt").write_text(UNRELEASED_MAIN_MARKER + "\n", encoding="utf-8")
                    idx_file = work_unrel / PAGE_PATH
                    idx_file.write_text(
                        idx_file.read_text(encoding="utf-8") + f"\n<!-- {UNRELEASED_MAIN_MARKER} -->\n",
                        encoding="utf-8",
                    )
                    git(work_unrel, "add", ".")
                    git(work_unrel, "-c", "user.name=Dev", "-c", "user.email=dev@example.invalid", "commit", "-m", "unreleased main feature")
                    git(work_unrel, "push", "origin", "main")
                    # WSL 默认 umask=0002 会让 git push 新建的松散对象/引用带组写位，还原托管裸仓的 022 权限边界。
                    for entry in (bare_s1, *bare_s1.rglob("*")):
                        mode = entry.stat(follow_symlinks=False).st_mode
                        if mode & 0o022:
                            os.chmod(entry, mode & ~0o022)
                    unreleased_main_commit = git(bare_s1, "rev-parse", "refs/heads/main")
                    assert unreleased_main_commit != s1_v1_commit
                    s2_timeline.append({
                        "event": "unreleased_main_commit_pushed",
                        "at_utc": utc_now_iso(),
                        "main_commit": unreleased_main_commit,
                        "live_v1_commit": s1_v1_commit,
                    })

                    ch_s2 = p6._create_webhook_channel(api, p1, env_s1, name="S2 告警渠道", secret=None, signing_mode="none")
                    p6._save_notification_policy(api, p1, env_s1, channel_ids=(ch_s2,), key="s2-npol")
                    pr_s2 = api.post(
                        f"/api/projects/{p1}/environments/{env_s1}/probes",
                        json=ProbeSettings(
                            probe_key="site-ext-http",
                            source="external_http",
                            service="site",
                            port=8080,
                            path="/",
                            external_url="http://127.0.0.1:19301",
                            interval_seconds=15,
                            timeout_seconds=5,
                            failure_threshold=2,
                            recovery_seconds=15,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "s2-probe"},
                    )
                    assert pr_s2.status_code == 201, pr_s2.text

                    model.mode = "hotfix_v1"
                    model.repair_seen_files = []
                    model.repair_seen_page = ""
                    # 基准时刻严格晚于探针策略 created_at 与部署 confirmed_at，且不写入未来观测时间污染真实时钟。
                    p6._sync_obs_at(remote, tok_s1, t_s1, env_s1, s1_live_state, p6._db_now(hub.worker.normal))
                    t_fail0 = p6._db_now(hub.worker.normal) + timedelta(seconds=1)
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(probe_schedules)
                            .where(probe_schedules.c.binding_id == env_s1, probe_schedules.c.probe_key == "site-ext-http")
                            .values(next_scheduled_at=t_fail0)
                        )
                    for offset in (0, 15):
                        p6._run_external_step(hub, env_s1, "site-ext-http", t_fail0 + timedelta(seconds=offset), p6._probe_fail(), client=hub.client)

                    def _find_s2_incident():
                        with hub.api.control.connect() as db:
                            return db.scalar(
                                select(incidents.c.incident_id)
                                .where(incidents.c.project_id == p1, incidents.c.binding_id == env_s1)
                                .order_by(incidents.c.opened_at.desc())
                                .limit(1)
                            )

                    s2_inc_id = _wait_for(_find_s2_incident, timeout=30.0, label="s2_incident_opened")
                    s2_timeline.append({"event": "incident_opened", "at_utc": utc_now_iso(), "incident_id": s2_inc_id})

                    s2_fix_dep, s2_fix_state = _drive_remote_deploy_once(
                        remote, tok_s1, t_s1, timeout=120.0,
                        debug=lambda: _project_debug(hub.api.control, p1),
                        fail_fast_engine=hub.worker.normal,
                        project_id=p1,
                    )
                    s2_timeline.append({
                        "event": "repair_release_deployed",
                        "at_utc": utc_now_iso(),
                        "release_id": s2_fix_dep.plan.release_id,
                        "operation_id": s2_fix_dep.operation_id,
                    })

                    with hub.api.control.connect() as db:
                        rep_row = db.execute(
                            select(incident_repairs).where(incident_repairs.c.incident_id == s2_inc_id)
                        ).mappings().one()
                    repair_task_view = hub.tasks.query(hub.actor, rep_row["task_id"])
                    assert repair_task_view.declaration.source_ref.revision == s1_v1_commit, (
                        f"修复任务起点不是线上 V1 提交：{repair_task_view.declaration.source_ref.revision} != {s1_v1_commit}"
                    )
                    assert "site/src/unreleased_feature.txt" not in model.repair_seen_files, (
                        f"修复工作区错误带入了主线未发布文件：{model.repair_seen_files}"
                    )
                    assert UNRELEASED_MAIN_MARKER not in model.repair_seen_page, "修复工作区页面带入了主线未发布特性"

                    # 将自动启用的机内探针同步调整为 15s 周期与 15s 恢复窗口，使整个恢复与复发推演都落在真实心跳 60s 有效期内（无需伪造未来观测）。
                    probes_resp = api.get(f"/api/projects/{p1}/environments/{env_s1}/probes")
                    assert probes_resp.status_code == 200, probes_resp.text
                    tuned_internal = 0
                    for entry in probes_resp.json().get("entries") or ():
                        pol = entry.get("policy")
                        if not pol or entry.get("source") == "external_http":
                            continue
                        cfg = dict(pol["settings"])
                        cfg["interval_seconds"] = 15
                        cfg["recovery_seconds"] = 15
                        upd_p = api.post(
                            f"/api/projects/{p1}/environments/{env_s1}/probes",
                            json=cfg,
                            headers={"Idempotency-Key": f"s2-tune-{entry['probe_key']}"},
                        )
                        assert upd_p.status_code == 201, upd_p.text
                        tuned_internal += 1
                    assert tuned_internal >= 1, probes_resp.json()

                    obs_s2_live = p6._sync_obs_at(remote, tok_s1, t_s1, env_s1, s2_fix_state, p6._db_now(hub.worker.normal))
                    t_rec0 = max(p6._db_now(hub.worker.normal), t_fail0 + timedelta(seconds=16)) + timedelta(seconds=1)
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(probe_schedules)
                            .where(probe_schedules.c.binding_id == env_s1, probe_schedules.c.enabled.is_(True))
                            .values(next_scheduled_at=t_rec0)
                        )
                    for offset in (0, 15, 30):
                        cur_t = t_rec0 + timedelta(seconds=offset)
                        with UnitOfWork(hub.worker.normal) as uow:
                            int_jobs, _ = next_remote_probes(
                                uow.connection,
                                t_s1.installation_id,
                                cur_t,
                                executor_instance=t_s1.executor_instance,
                                generation=t_s1.generation,
                            )
                            if int_jobs:
                                record_remote_probes(
                                    uow.connection,
                                    env_s1,
                                    obs_s2_live,
                                    tuple(
                                        ProbeReport(
                                            job=j,
                                            observed_at=cur_t,
                                            result=ProbeResult(
                                                status_code=200 if j.settings.kind == "http" else None,
                                                duration_ms=4,
                                                passed=True,
                                                reason="ok",
                                            ),
                                        )
                                        for j in int_jobs
                                    ),
                                    client=hub.client,
                                    now=cur_t,
                                )
                        p6._run_external_step(hub, env_s1, "site-ext-http", cur_t, p6._probe_ok(), client=hub.client)

                    s2_detail = api.get(f"/api/projects/{p1}/incidents/{s2_inc_id}").json()
                    assert s2_detail["incident"]["status"] in {"resolved", "closed"}, s2_detail["incident"]
                    assert s2_detail["remediation"]["status"] == "recovered", s2_detail["remediation"]
                    s2_timeline.append({"event": "incident_recovered", "at_utc": utc_now_iso()})

                    model.mode = "always_fail_rework"
                    t_fail2 = t_rec0 + timedelta(seconds=35)
                    with UnitOfWork(admin) as uow:
                        uow.connection.execute(
                            update(probe_schedules)
                            .where(probe_schedules.c.binding_id == env_s1, probe_schedules.c.probe_key == "site-ext-http")
                            .values(next_scheduled_at=t_fail2)
                        )
                    for offset in (0, 15):
                        p6._run_external_step(hub, env_s1, "site-ext-http", t_fail2 + timedelta(seconds=offset), p6._probe_fail(), client=hub.client)
                    p6._sync_obs_at(remote, tok_s1, t_s1, env_s1, s2_fix_state, p6._db_now(hub.worker.normal))

                    def _find_s2_limit_incident():
                        with hub.api.control.connect() as db:
                            iid = db.scalar(
                                select(incidents.c.incident_id)
                                .where(
                                    incidents.c.project_id == p1,
                                    incidents.c.binding_id == env_s1,
                                    incidents.c.incident_id != s2_inc_id,
                                )
                                .order_by(incidents.c.opened_at.desc())
                                .limit(1)
                            )
                        return iid

                    s2_limit_inc_id = _wait_for(_find_s2_limit_incident, timeout=30.0, label="s2_limit_incident_opened")

                    def _limit_stopped():
                        d = api.get(f"/api/projects/{p1}/incidents/{s2_limit_inc_id}").json()
                        rem = d.get("remediation")
                        if rem and rem.get("status") == "stopped":
                            return d
                        return None

                    s2_limit_detail = _wait_for(
                        _limit_stopped,
                        timeout=120.0,
                        label="remediation_limit_stopped",
                        debug=lambda: _project_debug(hub.api.control, p1),
                    )
                    assert s2_limit_detail["remediation"]["stop_reason"] == "remediation_limit_reached", (
                        s2_limit_detail["remediation"]
                    )
                    assert any(n["change"] == "remediation_stopped" for n in s2_limit_detail["notifications"]), (
                        s2_limit_detail["notifications"]
                    )
                    s2_timeline.append({
                        "event": "remediation_stopped_on_limit",
                        "at_utc": utc_now_iso(),
                        "incident_id": s2_limit_inc_id,
                    })
                    s2_report = {
                        "ok": True,
                        "incident_id": s2_inc_id,
                        "repair_task_id": rep_row["task_id"],
                        "repair_delivery_id": rep_row["delivery_id"],
                        "repair_release_id": s2_fix_dep.plan.release_id,
                        "repair_operation_id": s2_fix_dep.operation_id,
                        "isolated_from_unreleased_main": True,
                        "recovered_status": s2_detail["remediation"]["status"],
                        "limit_incident_id": s2_limit_inc_id,
                        "limit_stop_reason": s2_limit_detail["remediation"]["stop_reason"],
                        "remediation_stopped_alert_sent": True,
                        "timeline": s2_timeline,
                    }
            except Exception as exc:
                if s1_report is None:
                    _record_failure("scenario_1_full_autopilot", exc, s1_timeline)
                else:
                    _record_failure("scenario_2_incident_auto_repair", exc, s2_timeline)

            # ==================================================================
            # 场景 3（缺材料 / 独立审批 / 人工测试暂停 + 期间真实重启 Worker 自动续跑）
            # ==================================================================
            # ---- (3a) 新增无默认值外部客户证书 -> 停在缺配置待办 -> 另发 V2 + 重启 Worker -> 补齐采用配置后部署原 V1 且只执行一次 ----
            s3a_timeline: list[dict[str, str]] = [{"event": "3a_started", "at_utc": utc_now_iso()}]
            try:
                p3a = "auto06-s3a-cert"
                create_project(hub, p3a, "AUTO-06 场景3a缺证书与重启续跑")
                _configure_model(hub, p3a, "s3a-model")
                repo_s3a = _setup_site_repo(hub.directory, name="repo-s3a")
                with engineering(hub) as eng_init:
                    eng_init.registry.registration = SimpleNamespace(storage=eng_init.registry.storage)
                    with (
                        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_init.registry),
                        patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_init.registry.registration),
                    ):
                        imp3a = p6._import_local_git_repo(hub, p3a, repo_s3a, key="s3a-import")
                        repo3a_id = imp3a.source_record.source.source_id
                        ref_3a = imp3a.source_ref

                env_3a, t_3a, tok_3a = create_target_and_env(hub, delivery_app, remote, p3a, "prod-3a")
                with hub.api.control.connect() as db:
                    p3a_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == p3a)))
                upd_p3a = projects_app.update_automation(
                    hub.actor,
                    p3a,
                    UpdateProjectAutomationRequest(
                        expected_project_revision=p3a_rev,
                        automation=ProjectAutomationSettings(
                            default_deployment_binding_ids=(env_3a,),
                            delivery_policy=DeliveryPolicy(
                                target_branch="main",
                                acceptance="required",
                                release="after_acceptance",
                                auto_deploy=True,
                                default_resources=DEFAULT_QUOTA,
                                monitoring="disabled",
                            ),
                        ),
                    ),
                    idempotency_key="s3a-auto",
                )
                environment_authorization(
                    hub.api.normal,
                    hub.actor,
                    p3a,
                    env_3a,
                    SetEnvironmentAuthorization(
                        expected_revision=0,
                        scope=EnvironmentScope(
                            source_id=repo3a_id,
                            target_branch="main",
                            actions=("deploy",),
                            resources=HOST_CAPACITY,
                            migration="none",
                            expires_at=datetime.now(UTC) + timedelta(hours=2),
                        ),
                    ),
                    "s3a-preauth",
                )

                model.mode = "require_client_cert"
                with worker_ctx():
                    c3a = create_project_task(
                        hub.agents,
                        hub.actor,
                        p3a,
                        CreateProjectTask(
                            title="接入客户双向证书",
                            goal="更新页面并新增无默认值外部客户证书槽 client_cert",
                            budget={"amount": "2", "currency": "USD"},
                            expected_project_revision=upd_p3a.body.project.revision,
                            source_ref=ref_3a,
                            resource_policy="project-development",
                            human_test="disabled",
                            writable_globs=(COMPOSE_PATH, PAGE_PATH),
                        ),
                        "s3a-submit",
                    )
                    dlv_3a_id = c3a.delivery_id

                    def _todo_3a_open():
                        with hub.api.control.connect() as db:
                            return db.execute(select(delivery_config_todos).where(
                                delivery_config_todos.c.project_id == p3a,
                                delivery_config_todos.c.delivery_id == dlv_3a_id,
                                delivery_config_todos.c.state == "open",
                            )).mappings().one_or_none()

                    todo_3a = _wait_for(_todo_3a_open, timeout=120.0, label="s3a_config_todo_open", debug=lambda: _project_debug(hub.api.control, p3a))
                    rel_3a_v1_id = todo_3a["release_id"]
                    s3a_timeline.append({"event": "3a_paused_missing_cert", "at_utc": utc_now_iso(), "release_v1": rel_3a_v1_id})

                from tests.integration.queries._group1_qry01 import COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, _make_definition, _seed_release

                rel_3a_v2 = _seed_release(
                    hub, p3a, _make_definition(COMPOSE_SIMPLE, DESCRIPTOR_SIMPLE, tag="s3a-v2"), tag="s3a-v2", repo_id=repo3a_id,
                )
                assert rel_3a_v2.release_id != rel_3a_v1_id
                s3a_timeline.append({"event": "3a_worker_stopped_and_v2_created", "at_utc": utc_now_iso(), "release_v2": rel_3a_v2.release_id})

                cert_resp = api.post(
                    f"/api/projects/{p3a}/environments/{env_3a}/secrets",
                    json={
                        "name": "client_cert",
                        "kind": "file",
                        "content_base64": base64.b64encode(b"AUTO06-S3A-CLIENT-CERT").decode("ascii"),
                        "filename": "client.p12",
                    },
                )
                assert cert_resp.status_code == 201, cert_resp.text
                cfg_resp = api.post(
                    f"/api/projects/{p3a}/environments/{env_3a}/configurations",
                    json=CreateEnvironmentConfigRequest(
                        release_id=rel_3a_v1_id,
                        expected_config_revision=0,
                        configuration=ComposeEnvironmentConfig(
                            config_revision_id="cfg-3a-v1",
                            parameters={},
                            secret_refs={"client_cert": cert_resp.json()["secret_ref"]},
                        ),
                        resources=DEFAULT_QUOTA,
                        delivery_id=dlv_3a_id,
                    ).model_dump(mode="json"),
                    headers={"Idempotency-Key": "s3a-adopt-cfg"},
                )
                assert cfg_resp.status_code == 201, cfg_resp.text
                s3a_timeline.append({"event": "3a_config_adopted_and_resume_enqueued", "at_utc": utc_now_iso()})
                # 模拟存活 Remote Agent 上报最新观测，避免 45s 开发耗时后节点观测过期
                from tests.e2e import universal_compose_release as _compose_rel

                _compose_rel._observe_and_send(remote, tok_3a, t_3a, env_3a, EnvironmentState(environment_revision=0))

                with worker_ctx():
                    # 补齐新外部证书槽后，重启后的 Worker 自动为原 Release V1 生成部署计划；
                    # 因新增外部密钥读取方须经有权用户确认，计划安全停在 approval_pending，绝不越权自动部署也不误选 V2。
                    def _plan_3a_ready():
                        items = delivery_app.list_deployments(hub.actor, p3a).items
                        if items:
                            return items[0]
                        return None

                    plan_3a = _wait_for(
                        _plan_3a_ready,
                        timeout=60.0,
                        label="s3a_resumed_v1_plan",
                        debug=lambda: _project_debug(hub.api.control, p3a),
                    )
                    assert plan_3a.plan.value.release_id == rel_3a_v1_id
                    assert plan_3a.plan.value.release_id != rel_3a_v2.release_id
                    assert plan_3a.status == "approval_pending", plan_3a.status
                    _compose_rel._observe_and_send(remote, tok_3a, t_3a, env_3a, EnvironmentState(environment_revision=0))
                    appr_3a = api.post(
                        f"/api/projects/{p3a}/deployment-plans/{plan_3a.plan.object_id}/approvals",
                        json=ApproveDeploymentPlanRequest(
                            plan_digest=plan_3a.plan.digest,
                            delivery_id=dlv_3a_id,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "s3a-approve-v1-after-cert"},
                    )
                    assert appr_3a.status_code == 200 and appr_3a.json()["outcome"] == "approved", appr_3a.text

                    dep_3a, _ = _drive_remote_deploy_once(
                        remote, tok_3a, t_3a, timeout=60.0,
                        debug=lambda: _project_debug(hub.api.control, p3a),
                        fail_fast_engine=hub.worker.normal,
                        project_id=p3a,
                    )
                    assert dep_3a.plan.release_id == rel_3a_v1_id and dep_3a.plan.release_id != rel_3a_v2.release_id
                    plans_3a = delivery_app.list_deployments(hub.actor, p3a).items
                    assert len(plans_3a) == 1 and plans_3a[0].operation_id == dep_3a.operation_id
                    s3a_timeline.append({
                        "event": "3a_restarted_worker_deployed_original_v1_once",
                        "at_utc": utc_now_iso(),
                        "release_id": dep_3a.plan.release_id,
                        "operation_id": dep_3a.operation_id,
                    })
                    s3a_report = {
                        "ok": True,
                        "delivery_id": dlv_3a_id,
                        "original_release_v1": rel_3a_v1_id,
                        "intervening_release_v2": rel_3a_v2.release_id,
                        "deployed_release_id": dep_3a.plan.release_id,
                        "deployment_operation_id": dep_3a.operation_id,
                        "executed_once": True,
                        "timeline": s3a_timeline,
                    }
            except Exception as exc:
                _record_failure("scenario_3a_cert", exc, s3a_timeline)

            # ---- (3b) 超出预授权需独立人工审批 -> 停在 approval_pending -> 重启 Worker -> 审批后自动执行上线 ----
            s3b_timeline: list[dict[str, str]] = [{"event": "3b_started", "at_utc": utc_now_iso()}]
            try:
                p3b = "auto06-s3b-approval"
                create_project(hub, p3b, "AUTO-06 场景3b独立审批与重启续跑")
                _configure_model(hub, p3b, "s3b-model")
                repo_s3b = _setup_site_repo(hub.directory, name="repo-s3b")
                with engineering(hub) as eng_init:
                    eng_init.registry.registration = SimpleNamespace(storage=eng_init.registry.storage)
                    with (
                        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_init.registry),
                        patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_init.registry.registration),
                    ):
                        imp3b = p6._import_local_git_repo(hub, p3b, repo_s3b, key="s3b-import")
                        ref_3b = imp3b.source_ref

                env_3b, t_3b, tok_3b = create_target_and_env(hub, delivery_app, remote, p3b, "prod-3b")
                with hub.api.control.connect() as db:
                    p3b_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == p3b)))
                upd_p3b = projects_app.update_automation(
                    hub.actor,
                    p3b,
                    UpdateProjectAutomationRequest(
                        expected_project_revision=p3b_rev,
                        automation=ProjectAutomationSettings(
                            default_deployment_binding_ids=(env_3b,),
                            delivery_policy=DeliveryPolicy(
                                target_branch="main",
                                acceptance="required",
                                release="after_acceptance",
                                auto_deploy=True,
                                default_resources=DEFAULT_QUOTA,
                                monitoring="disabled",
                            ),
                        ),
                    ),
                    idempotency_key="s3b-auto",
                )

                model.mode = "safe_default_param"
                with worker_ctx():
                    c3b = create_project_task(
                        hub.agents,
                        hub.actor,
                        p3b,
                        CreateProjectTask(
                            title="需独立人工审批的上线改动",
                            goal="更新站点页面，等待人工审批后上线",
                            budget={"amount": "2", "currency": "USD"},
                            expected_project_revision=upd_p3b.body.project.revision,
                            source_ref=ref_3b,
                            resource_policy="project-development",
                            human_test="disabled",
                            writable_globs=(COMPOSE_PATH, PAGE_PATH),
                        ),
                        "s3b-submit",
                    )
                    dlv_3b_id = c3b.delivery_id

                    def _plan_3b_pending():
                        items = delivery_app.list_deployments(hub.actor, p3b).items
                        if items and items[0].status == "approval_pending":
                            return items[0]
                        with hub.worker.normal.connect() as db:
                            err_wfs = db.exec_driver_sql(
                                "SELECT workflow_uuid, name, left(coalesce(error,''), 240) AS err "
                                "FROM dbos.workflow_status WHERE status = 'ERROR' "
                                "ORDER BY created_at DESC LIMIT 10"
                            ).mappings().all()
                            if err_wfs:
                                proj_wf_ids = set(
                                    db.scalars(
                                        select(autopilot_jobs.c.workflow_id)
                                        .where(autopilot_jobs.c.project_id == p3b)
                                    ).all()
                                )
                                mine = [dict(r) for r in err_wfs if r["workflow_uuid"] in proj_wf_ids]
                                if mine:
                                    raise AssertionError(f"3b 后台工作流失败：{mine} | {_project_debug(hub.api.control, p3b)}")
                        return None

                    pending_3b = _wait_for(_plan_3b_pending, timeout=120.0, label="s3b_approval_pending", debug=lambda: _project_debug(hub.api.control, p3b))
                    assert pending_3b.approval is None
                    assert remote.poll(
                        SecretStr(tok_3b), RemotePoll(executor_instance=t_3b.executor_instance, generation=1)
                    ).status == "idle"
                    s3b_timeline.append({"event": "3b_paused_approval_pending", "at_utc": utc_now_iso(), "plan_id": pending_3b.plan.object_id})

                with worker_ctx():
                    assert remote.poll(
                        SecretStr(tok_3b), RemotePoll(executor_instance=t_3b.executor_instance, generation=1)
                    ).status == "idle"
                    # 模拟存活 Remote Agent 上报最新心跳观测，避免开发耗时超过 60s 观测有效期
                    _compose_rel._observe_and_send(remote, tok_3b, t_3b, env_3b, EnvironmentState(environment_revision=0))
                    appr_3b = api.post(
                        f"/api/projects/{p3b}/deployment-plans/{pending_3b.plan.object_id}/approvals",
                        json=ApproveDeploymentPlanRequest(
                            plan_digest=pending_3b.plan.digest,
                            delivery_id=dlv_3b_id,
                        ).model_dump(mode="json"),
                        headers={"Idempotency-Key": "s3b-manual-approve"},
                    )
                    assert appr_3b.status_code == 200 and appr_3b.json()["outcome"] == "approved", appr_3b.text
                    dep_3b, _ = _drive_remote_deploy_once(remote, tok_3b, t_3b, timeout=60.0)
                    assert dep_3b.plan.plan_id == pending_3b.plan.object_id
                    s3b_timeline.append({
                        "event": "3b_approved_after_restart_and_deployed",
                        "at_utc": utc_now_iso(),
                        "operation_id": dep_3b.operation_id,
                    })
                    s3b_report = {
                        "ok": True,
                        "delivery_id": dlv_3b_id,
                        "plan_id": pending_3b.plan.object_id,
                        "deployment_operation_id": dep_3b.operation_id,
                        "timeline": s3b_timeline,
                    }
            except Exception as exc:
                _record_failure("scenario_3b_approval", exc, s3b_timeline)

            # ---- (3c) 策略开启必需人工测试 -> 合入后停在待人工测试 -> 重启 Worker -> 提交 passed 结论后自动完成并发布 ----
            s3c_timeline: list[dict[str, str]] = [{"event": "3c_started", "at_utc": utc_now_iso()}]
            try:
                p3c = "auto06-s3c-humantest"
                create_project(hub, p3c, "AUTO-06 场景3c人工测试与重启续跑")
                _configure_model(hub, p3c, "s3c-model")
                repo_s3c = _setup_site_repo(hub.directory, name="repo-s3c")
                with engineering(hub) as eng_init:
                    eng_init.registry.registration = SimpleNamespace(storage=eng_init.registry.storage)
                    with (
                        patch.object(ENG_REGISTRY_MOD, "EngineeringRegistry", return_value=eng_init.registry),
                        patch.object(ENG_REGISTRY_MOD, "load_registration", return_value=eng_init.registry.registration),
                    ):
                        imp3c = p6._import_local_git_repo(hub, p3c, repo_s3c, key="s3c-import")
                        ref_3c = imp3c.source_ref

                with hub.api.control.connect() as db:
                    p3c_rev = int(db.scalar(select(projects.c.revision).where(projects.c.project_id == p3c)))
                upd_p3c = projects_app.update_automation(
                    hub.actor,
                    p3c,
                    UpdateProjectAutomationRequest(
                        expected_project_revision=p3c_rev,
                        automation=ProjectAutomationSettings(
                            delivery_policy=DeliveryPolicy(
                                target_branch="main",
                                acceptance="required",
                                release="after_acceptance",
                                auto_deploy=False,
                                monitoring="disabled",
                            ),
                        ),
                    ),
                    idempotency_key="s3c-auto",
                )

                model.mode = "safe_default_param"
                with worker_ctx():
                    c3c = create_project_task(
                        hub.agents,
                        hub.actor,
                        p3c,
                        CreateProjectTask(
                            title="需人工测试确认的发布改动",
                            goal="合入后等待人工测试通过再完成并自动发布",
                            budget={"amount": "2", "currency": "USD"},
                            expected_project_revision=upd_p3c.body.project.revision,
                            source_ref=ref_3c,
                            resource_policy="project-development",
                            human_test="required",
                            writable_globs=(COMPOSE_PATH, PAGE_PATH),
                        ),
                        "s3c-submit",
                    )
                    task_3c_id = c3c.task.task_id
                    dlv_3c_id = c3c.delivery_id

                    def _waiting_human_test():
                        with hub.api.control.connect() as db:
                            jobs = db.execute(select(autopilot_jobs.c.state, autopilot_jobs.c.reason_code).where(
                                autopilot_jobs.c.subject_id == task_3c_id,
                            )).all()
                        return ("waiting_user", "human_test_required") in jobs

                    _wait_for(_waiting_human_test, timeout=120.0, label="s3c_human_test_required", debug=lambda: _project_debug(hub.api.control, p3c))
                    t3c_paused = hub.tasks.query(hub.actor, task_3c_id)
                    assert t3c_paused.state == "active" and t3c_paused.completion_report_id is None
                    s3c_timeline.append({"event": "3c_paused_human_test_required", "at_utc": utc_now_iso(), "task_id": task_3c_id})

                # 重启真实 Worker 后再提交 passed 结论 -> 自动完成任务并推进生成 Release！
                with worker_ctx():
                    t3c_cur = hub.tasks.query(hub.actor, task_3c_id)
                    assert t3c_cur.state == "active" and t3c_cur.completion_report_id is None
                    with hub.api.control.connect() as db:
                        v_report = VerificationReport.model_validate(
                            db.scalars(
                                select(event_log.c.payload)
                                .where(
                                    event_log.c.project_id == p3c,
                                    event_log.c.event_type == "verification.reported",
                                    event_log.c.payload["evidence"]["result"].astext == "passed",
                                )
                                .order_by(event_log.c.created_at.desc())
                                .limit(1)
                            ).one()
                        )
                        profile = describe_preview_profile(db, v_report)
                    ht_app = HumanTestApplication(
                        hub.api.normal, hub.api.control,
                        prepare=None, readiness=None, stop=None, can_renew=None,
                        create_repair=None, preview_blocker=None, client=hub.client,
                    )
                    ht_sess = ht_app.start(
                        hub.actor,
                        task_3c_id,
                        StartHumanTestRequest(
                            **guard(t3c_cur),
                            tester_id=hub.actor.principal.subject_id,
                            candidate_id=v_report.candidate_id,
                            test_config_ref=profile.test_config_ref,
                            dataset_ref=profile.dataset_ref,
                        ),
                        idempotency_key="s3c-ht-start",
                    ).session
                    ht_app.conclude(
                        hub.actor,
                        ht_sess.session_id,
                        HumanTestConclusionRequest(
                            **guard(hub.tasks.query(hub.actor, task_3c_id)),
                            expected_session_revision=ht_sess.revision,
                            conclusion="passed",
                        ),
                        idempotency_key="s3c-ht-pass",
                    )

                    def _s3c_released():
                        prog = delivery_progress(hub.api.control, hub.actor, p3c, dlv_3c_id)
                        if prog.task_state == "completed" and prog.release_id is not None and prog.release_valid:
                            return prog
                        return None

                    prog_3c = _wait_for(_s3c_released, timeout=120.0, label="s3c_completed_and_released", debug=lambda: _project_debug(hub.api.control, p3c))
                    s3c_timeline.append({
                        "event": "3c_passed_after_restart_and_released",
                        "at_utc": utc_now_iso(),
                        "release_id": prog_3c.release_id,
                    })
                    s3c_report = {
                        "ok": True,
                        "delivery_id": dlv_3c_id,
                        "task_id": task_3c_id,
                        "completion_report_id": prog_3c.completion_report_id,
                        "release_id": prog_3c.release_id,
                        "release_valid": prog_3c.release_valid,
                        "timeline": s3c_timeline,
                    }
            except Exception as exc:
                _record_failure("scenario_3c_human_test", exc, s3c_timeline)

            return {
                "group": "group4_auto06_e2e",
                "ok": not sub_failures,
                "scenario_1_full_autopilot": s1_report or sub_failures.get("scenario_1_full_autopilot"),
                "scenario_2_incident_auto_repair": s2_report or sub_failures.get("scenario_2_incident_auto_repair"),
                "scenario_3_pauses_and_worker_restart": {
                    "scenario_3a_cert": s3a_report or sub_failures.get("scenario_3a_cert"),
                    "scenario_3b_approval": s3b_report or sub_failures.get("scenario_3b_approval"),
                    "scenario_3c_human_test": s3c_report or sub_failures.get("scenario_3c_human_test"),
                },
                "failed_subscenarios": sorted(sub_failures.keys()),
            }
    finally:
        admin.dispose()
