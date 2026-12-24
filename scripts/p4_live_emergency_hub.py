"""本机应急演练的临时 Hub。沿用 P4 许可演练的构建、验收和入队替身。"""

import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

import uvicorn
from pydantic import SecretStr

from database.connection import create_engine_from_settings
from database.uow import UnitOfWork
from modules.delivery.deployment_application import DeliveryApplication
from modules.delivery.deployment_store import write_object
from modules.delivery.emergency_application import approve_handback
from modules.delivery.emergency_store import query_maintenance
from modules.delivery.release_recipe import compile_release_runtime, delivery_digest
from packages.contracts.p1.project_descriptor import REFERENCE_NOTES_DESCRIPTOR
from scripts.p4_emergency_fixture import _BUILTIN_NOTES_COMPOSE, _release
from modules.delivery.remote_application import RemoteApplication
from modules.delivery.remote_auth import enroll_remote
from modules.delivery.remote_http import create_app
from modules.identity.bootstrap import IdentityMaintenance
from packages.contracts.p1.build_requests import BuildFileInput
from packages.contracts.p1.delivery_requests import (
    ApproveDeploymentPlanRequest, CreateDeploymentPlanRequest, CreateEnvironmentConfigRequest, CreateEnvironmentRequest,
)
from packages.contracts.p1.emergency_management import ApproveEmergencyHandback
from packages.contracts.p1.migration_chain import REFERENCE_CHAIN
from scripts import p4_permits_fixture as inputs
from scripts.p1.database_fixture import database_fixture
from scripts.p4_delivery_images import TITLE_REVISION
from scripts.p4_emergency_fixture import _release
from scripts.p4_emergency_local_check import private
from scripts.stack_runtime_io import wait_http_health

Channel = import_module("services.remote-agent.channel").Channel


def _engines(db, stack):
    engines = {}
    for role, purpose in (("migrator", "maintenance"), ("api", "normal"), ("worker", "control")):
        engines[role] = create_engine_from_settings(db.settings(role), purpose=purpose)
        stack.callback(engines[role].dispose)
    return engines


class DrillHub:
    desktop = False

    def __init__(self, target, pool, store, channel_port):
        self.target, self.pool = target, pool
        self.store, self.channel_port = store, channel_port
        self.queued = []

    def connect(self, root, stack, engines, actor, token, *, clock=None):
        self.actor, self.worker = actor, engines["worker"]
        self.migrator = engines["migrator"]
        self.delivery = DeliveryApplication(engines["api"], engines["api"],
            enqueue_deployment=lambda uow, **args: self.queued.append(args["operation_id"]))
        path = private(root / "remote-token", token.get_secret_value().encode("ascii"))
        self.channel = stack.enter_context(closing(Channel(f"http://127.0.0.1:{self.channel_port}", path)))
        self.listen(new_identity=True, clock=clock)
        stack.callback(self.disconnect)

    @contextmanager
    def reconnect(self, root, db, clock):
        """原通道已停止、还原库已获准启动后，沿用原目标机和部署资料。"""
        with ExitStack() as stack:
            engines = _engines(db, stack)
            actor = inputs.new_session(IdentityMaintenance(engines["migrator"]), root / "restored-session")
            token = SecretStr("chra1_" + token_urlsafe(32))
            with UnitOfWork(engines["migrator"]) as uow:
                enroll_remote(uow, credential_id="p4-restored-" + uuid4().hex, project_id=inputs.PROJECT,
                    target_id=self.target.target_id, installation_id=self.target.installation_id,
                    token=token, expires_at=datetime.now(UTC) + timedelta(hours=1))
            self.connect(root, stack, engines, actor, token, clock=clock)
            yield self

    def listen(self, *, new_identity=False, clock=None):
        if new_identity:
            app = create_app(RemoteApplication(self.worker, clock=clock, artifact_store=self.store, emergency_drill=True))
            self.config = uvicorn.Config(app, host="127.0.0.1", port=self.channel_port, access_log=False, log_level="critical")
        self.server = uvicorn.Server(self.config)
        self.running = self.pool.submit(self.server.run)
        while not self.server.started:
            if self.running.done():
                self.running.result()
                raise RuntimeError("本机演练通道启动失败")
            time.sleep(0.02)

    def disconnect(self):
        if self.running is None:
            return
        self.server.should_exit = True
        self.running.result()
        self.running = None

    def command(self, request, target=None):
        response = self.delivery.command(self.actor, inputs.PROJECT, request, idempotency_key=uuid4().hex, target_id=target)
        assert response.status_code in (200, 201), response.body.code
        return response.body

    def prepare(self, versions):
        binding_id = self.command(CreateEnvironmentRequest(environment_id="notes", target_id=self.target.target_id,
            installation_id=self.target.installation_id)).object_id
        self.binding = self.delivery.query(self.actor, inputs.PROJECT, "environment", binding_id).value

        # 沿用演练用的构建记录，替换为本次的归档、运行配置和迁移链。
        def release(context, request):
            artifacts = installations[request.build_operation_id]
            manifest = _release(request.build_operation_id, inputs.CONFIG)
            definition = manifest.definition
            if artifacts != versions[0]:
                extra = BuildFileInput(path=TITLE_REVISION.path, digest=TITLE_REVISION.digest)
                definition = definition.model_copy(update={
                    "migration_chain": (*REFERENCE_CHAIN, TITLE_REVISION), "migrations": (*definition.migrations, extra)})
            manifest = manifest.model_copy(update={"build_operation_id": request.build_operation_id,
                "variant_digest": request.variant_digest, "verification_refs": request.verification_refs,
                "project_id": inputs.PROJECT,
                "artifacts": artifacts,
                "runtime": compile_release_runtime(_BUILTIN_NOTES_COMPOSE, artifacts, delivery=REFERENCE_NOTES_DESCRIPTOR.delivery),
                "definition": definition,
                "build_input_digest": delivery_digest(definition), "verification_configuration": inputs.CONFIG})
            return write_object(context, "release", manifest.release_id, manifest)

        installations = {f"drill-build-{index}": artifacts for index, artifacts in enumerate(versions)}
        with patch.object(inputs, "fixture_release", release), inputs.release_inputs():
            self.releases = [self.command(inputs.RELEASE.model_copy(update={"build_operation_id": operation,
                "variant_digest": delivery_digest([item.archive_digest for item in artifacts])})).object_id
                for operation, artifacts in installations.items()]
        self.command(CreateEnvironmentConfigRequest(release_id=self.releases[0], expected_config_revision=0,
            configuration=inputs.CONFIG, resources=self.target.capacity), self.binding.binding_id)

    def plan(self, agent, version):
        assert agent.run_once() == "no_pending_plan"
        state = agent.backend.observe_binding(self.binding)
        return self.command(CreateDeploymentPlanRequest(release_id=self.releases[version],
            config_revision_id=inputs.CONFIG.config_revision_id, expected_environment_revision=state.environment_revision,
            expected_state_digest=delivery_digest(state), start_before=datetime.now(UTC) + timedelta(hours=1)),
            self.binding.binding_id)

    def deploy(self, agent, version):
        plan = self.plan(agent, version)
        approval = self.command(ApproveDeploymentPlanRequest(plan_digest=plan.digest,
            expires_at=datetime.now(UTC) + timedelta(minutes=30)), plan.object_id)
        outcome = agent.run_once()
        assert outcome == "succeeded", (outcome, [(row["step_id"], row["status"], row.get("reason_code"))
            for row in agent.ledger.results(approval.operation_id)])
        current = agent.backend.current
        assert current.operation_id == self.queued[-1] == approval.operation_id
        assert self.delivery.deployment(self.actor, inputs.PROJECT, plan.object_id).status == "succeeded"
        return current

    def maintenance(self, maintenance_id):
        return query_maintenance(self.delivery.engine, self.actor, inputs.PROJECT, maintenance_id)

    def environment_revision(self):
        return self.delivery.query(self.actor, inputs.PROJECT, "environment", self.binding.binding_id).environment_revision

    def approve(self, record):
        if self.desktop and record.recheck_id:
            print("等待桌面重新审批", inputs.PROJECT, "维护编号", record.maintenance_id,
                "核对编号", record.recheck_id, flush=True)
            deadline = time.monotonic() + 720
            while time.monotonic() < deadline:
                current = self.maintenance(record.maintenance_id)
                assert current.recheck_id == record.recheck_id
                if current.status == "awaiting_local":
                    print("Hub 已收到桌面审批", current.decision.hub_confirmation_ref.object_id, flush=True)
                    return current.decision
                time.sleep(2)
            raise TimeoutError("等待桌面重新审批超时")
        body = ApproveEmergencyHandback(recovery_result_digest=record.recovery_result_digest,
            resource_scope=record.report.gate.resource_scope, recheck_id=record.recheck_id)
        return approve_handback(self.delivery.engine, self.actor, inputs.PROJECT, record.maintenance_id, body,
            idempotency_key=uuid4().hex)


@contextmanager
def desktop_api(root, db, maintenance):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLOUDHELM_")}
    env.update(db.environment_for("api"), CLOUDHELM_STATE_ROOT=str(root))
    command = [sys.executable, "-X", "utf8", "-B", "-m", "services.hub-api", "--dev-loopback-port", str(port)]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            if not wait_http_health(url + "/health/live", timeout=60):
                raise RuntimeError("桌面演练的 Hub API 启动失败")
            session = root / "owner.token"
            inputs.new_session(maintenance, session)
            print("桌面 Hub", url, "会话文件", session, flush=True)
            yield
        finally:
            process.terminate()
            process.wait(timeout=20)


@contextmanager
def hub(root, store, versions, *, db_port=55531, channel_port=55532, desktop=False):
    with database_fixture(port=db_port) as db, ExitStack() as stack:
        print("临时 Hub", db.project_name)
        engines = _engines(db, stack)
        target = inputs.TARGET.model_copy(update={"installation_id": "p4-drill-" + uuid4().hex})
        maintenance = IdentityMaintenance(engines["migrator"])
        with patch.object(inputs, "TARGET", target):
            actor, token = inputs.enroll(maintenance, db.runtime_dir)

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        instance = DrillHub(target, pool, store, channel_port)
        instance.connect(root, stack, engines, actor, token)
        instance.prepare(versions)
        if desktop:
            stack.enter_context(desktop_api(root, db, maintenance))
            instance.desktop = True
        with inputs.release_inputs():
            yield instance
