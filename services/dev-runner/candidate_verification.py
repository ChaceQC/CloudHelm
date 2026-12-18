"""为正式 HTTP 验收启动临时便签实例，仅向本机提供检查入口。"""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from .artifact_environment_docker import engine, metadata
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
        target = self.server.frontend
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
        # 搜索检查从空库生成并清理自己的便签。预览和原有非搜索任务仍保留示例。
        acceptance = self.build.record.fixed_inputs.definition.acceptance_assets_ref
        return not acceptance.object_id.startswith("p3-search-")

    @contextmanager
    def serve(self):
        if self.directory.exists():
            raise ProbeFailure("verification_round_reconciliation_required")
        try:
            self.ready = self.prepare()
            if self.ready["host_ports_published"]:
                raise ProbeFailure("verification_container_port_published")
            with _LocalHTTP(("127.0.0.1", 0), _Forward) as server:
                server.frontend = self.ready["targets"]["frontend"]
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
        if phase in ("baseline", "seed"):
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
