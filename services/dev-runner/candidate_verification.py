"""为正式验收启动隔离实例，仅向本机提供检查入口。"""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic

from packages.contracts.p1.migration_chain import NOTES_TITLE_HEAD, REFERENCE_HEAD

from .artifact_environment_docker import docker, engine, metadata
from .candidate_preview import CandidatePreview
from .resource_development import ENVELOPE
from .toolchain import ProbeFailure


class _LocalHTTP(ThreadingHTTPServer):
    def handle_error(self, *_):
        # 独立检查脚本会记录请求失败，禁止把响应内容写入日志。
        pass


class _Forward(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *_):
        pass

    def forward(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= 65536 or not self.path.startswith("/"):
            self.send_error(400)
            return
        target = self.server.api if self.server.api and self.path == "/status" else self.server.frontend
        headers = {key: self.headers[key] for key in ("Accept", "Content-Type") if key in self.headers}
        with closing(HTTPConnection(target["ipv4"], target["port"], timeout=self.timeout)) as upstream:
            upstream.request(self.command, self.path, self.rfile.read(size) if size else None, headers)
            response = upstream.getresponse()
            body = response.read(8 * 1024 * 1024 + 1)
            self.send_response(response.status)
            if value := response.getheader("Content-Type"):
                self.send_header("Content-Type", value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_GET = do_POST = do_PATCH = do_DELETE = forward


class CandidateVerification(CandidatePreview):
    """复用已核对的 OCI 加载和停止记录，正式验收单独预留资源。"""

    profile = "notes-fixed-candidate-verification-r1"
    operation_prefix = "candidate-verification-"
    envelope = ENVELOPE

    @property
    def include_sample(self):
        # 只有便签基础检查依赖预置样本。
        return self.build.record.fixed_inputs.definition.acceptance_assets_ref.object_id == "reference-acceptance-r1"

    def check_migration(self, stage, sql, seed, orm, upgrade, *, deadline):
        """主库从空库升级。第二个库使用同一份镜像，先在 0002 写样本并检查就绪响应。"""
        runtime = self.runtime
        output = []

        def recorded(result, expected=None):
            output.append(str(result.returncode).encode() + b"\n" + result.stdout)
            return result.returncode == 0 and (expected is None or expected in result.stdout.splitlines())

        def backend(*command, script=None, expected=None):
            self._gate()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ProbeFailure("reference_execution_timeout")
            # 只在候选容器内切换库名，临时连接信息不经过命令参数或输出。
            result = docker("exec", "-i", runtime.containers["backend"], "sh", "-ec",
                'export DATABASE_URL="${DATABASE_URL%/*}/reference_existing"; exec "$@"', "verify", *command,
                input_bytes=script, timeout=min(30, remaining), required=False)
            return recorded(result, expected)

        def database(sample):
            self._gate()
            prefix = "\\connect reference_existing\n" if sample == "existing" else ""
            statement = prefix + f"\\set round {stage}\n\\set sample {sample}\n" + sql.decode("utf-8")
            marker = f"P09.C round={stage} sample={sample} version_ok=t indexes_ok=t notes_ok=t"
            return recorded(runtime._sql(statement, required=False), marker.encode())

        empty = database("empty")
        model = backend("python", "-B", "-", stage, script=orm, expected=b"orm_ok")
        if runtime.migration_revision != NOTES_TITLE_HEAD:
            return (empty, False, model), b"\n".join(output)
        self._gate()
        runtime._sql("CREATE DATABASE reference_existing OWNER reference_app;")
        existing = backend("alembic", "upgrade", REFERENCE_HEAD)
        if existing:
            self._gate()
            existing = recorded(runtime._sql("\\connect reference_existing\n" + seed.decode("utf-8"), required=False))
        existing = (existing
            and backend("python", "-B", "-", "before", script=upgrade, expected=b"old_database_503")
            and backend("alembic", "upgrade", runtime.migration_revision)
            and database("existing")
            and backend("python", "-B", "-", "after", script=upgrade, expected=b"restart_ok"))
        return (empty, existing, model), b"\n".join(output)

    @contextmanager
    def serve(self):
        if self.directory.exists():
            raise ProbeFailure("verification_round_reconciliation_required")
        try:
            self.ready = self.prepare()
            if self.ready["host_ports_published"]:
                raise ProbeFailure("verification_container_port_published")
            with _LocalHTTP(("127.0.0.1", 0), _Forward) as server:
                targets = self.ready["targets"]
                server.frontend = targets[self.runtime.entry]
                server.api = targets.get(self.runtime.api)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    yield f"http://127.0.0.1:{server.server_port}"
                finally:
                    server.shutdown()
                    thread.join()
        finally:
            if self.directory.exists():
                try:
                    self.stop()
                except (OSError, ValueError, ProbeFailure):
                    raise ProbeFailure("verification_cleanup_unconfirmed") from None

    def _process(self, role):
        identity = self.ready["containers"][role]["container_id"]
        state = metadata(identity, self.operation_id)["State"]
        return {"container_id": identity, "running": state["Running"], "pid": state["Pid"],
                "started_at": state["StartedAt"], "finished_at": state["FinishedAt"]}

    def prepare_phase(self, phase):
        self._gate()
        expected = "node-pair" if self.runtime.api else "site" if self.runtime.services else None
        if (expected and phase != expected) or (not expected and phase in {"site", "node-pair"}):
            raise ProbeFailure("verification_phase_invalid")
        if phase in ("baseline", "seed", "site", "node-pair"):
            ready = self.observe()
            if ready["state"] != "ready" or ready["network_id"] != self.ready["network_id"]:
                raise ProbeFailure("verification_healthy_instance_unconfirmed")
            return {"network_id": ready["network_id"], "containers": ready["containers"]}
        if phase == "verify-persisted":
            before, database = self._process("backend"), self._process("postgres")
            engine("POST", f"/containers/{before['container_id']}/restart?t=10", expected=(204,))
            ready = self.runtime.wait_ready(self._gate)
            after = self._process("backend")
            if (not before["running"] or not after["running"] or before["pid"] == after["pid"]
                    or before["started_at"] == after["started_at"] or database != self._process("postgres")
                    or ready["network_id"] != self.ready["network_id"]):
                raise ProbeFailure("verification_backend_restart_unconfirmed")
            return {"backend_before": before, "backend_after": after, "postgres_unchanged": database}
        if phase != "not-ready":
            raise ProbeFailure("verification_phase_invalid")
        before = self._process("postgres")
        engine("POST", f"/containers/{before['container_id']}/stop?t=10", expected=(204,))
        after, backend = self._process("postgres"), self._process("backend")
        if not before["running"] or after["running"] or after["pid"] != 0 or not backend["running"]:
            raise ProbeFailure("verification_postgres_stop_unconfirmed")
        return {"postgres_before": before, "postgres_after": after, "backend_running": backend}
