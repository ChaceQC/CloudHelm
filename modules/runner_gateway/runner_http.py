"""Dedicated Hub worker-role facade for development Runners; it never starts a DBOS worker."""

import asyncio
import json
import queue
import threading
from contextlib import asynccontextmanager
from typing import BinaryIO

from fastapi import Depends, FastAPI, Header, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool

from modules.common.errors import TaskBoundaryError
from modules.common.errors import ResourceError
from modules.runner_gateway.runner_auth import RunnerChannelError
from modules.common.errors import IdentityError
from packages.contracts.nodes.runner_channel import (
    EXECUTOR_HEADER,
    GENERATION_HEADER,
    MAX_MESSAGE_BYTES,
    RunnerAcceptanceResult,
    RunnerArtifactRef,
    RunnerArtifactStatus,
    RunnerBinding,
    RunnerBuildAcceptance,
    RunnerBuildInspection,
    RunnerBuildRef,
    RunnerEnrollment,
    RunnerGateResult,
    RunnerInspectionResult,
    RunnerPoll,
    RunnerPollResult,
    RunnerReceiptReport,
    RunnerReceiptResult,
    RunnerReservationRef,
)
from packages.contracts.nodes.runner_checks import NodeCheckPoll, NodeCheckReport
from packages.contracts.releases.artifacts import MAX_ARCHIVE_BYTES

# The only diagnostics that leave the process, each with one fixed status.
STATUS = {
    "runner_authentication_failed": 401, "runner_pool_scope_mismatch": 403, "runner_tls_required": 403,
    "runner_dispatch_not_found": 404, "runner_executor_stale": 409, "runner_gate_closed": 409,
    "runner_dispatch_identity_conflict": 409, "runner_inspection_scope_exceeded": 409,
    "runner_source_unavailable": 409, "runner_artifact_rejected": 409, "runner_message_too_large": 413,
    "runner_request_invalid": 422, "runner_channel_unavailable": 503,
}
_ABORTED = object()


def _rejection(code):
    code = code if code in STATUS else "runner_channel_unavailable"
    return JSONResponse({"code": code}, status_code=STATUS[code])


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate_key")
    return value


def _invalid_number(value):
    raise ValueError("non_finite_number")


def _is_upload(request):
    path = request.url.path
    return request.method == "PUT" and path.startswith("/runner/v1/builds/") and "/artifacts/" in path


def _default_application(engine, *, client=None):
    from modules.execution import engineering_registry
    from modules.runner_gateway import runner_spool
    from modules.runner_gateway.runner_application import RunnerChannelApplication

    registration, spool = engineering_registry.load_registration(), None
    if registration is not None:
        spool = runner_spool.RunnerSpool(engineering_registry.EngineeringRegistry(registration))
    return RunnerChannelApplication(engine, spool=spool, autopilot_client=client)


class _Upload:
    """Carry an async request body to the synchronous store intake without unbounded buffering."""

    def __init__(self):
        self.blocks, self.finished = queue.Queue(maxsize=16), threading.Event()

    def chunks(self):
        while (block := self.blocks.get()) is not None:
            if block is _ABORTED:
                raise ValueError("runner_artifact_rejected")  # An incomplete body is never published.
            yield block

    def _wait(self, block):
        while not self.finished.is_set():
            try:
                self.blocks.put(block, timeout=0.25)
                return True
            except queue.Full:
                continue
        return False

    async def offer(self, block):
        """False once the consumer has ended; the remaining body is then not read."""
        if self.finished.is_set():
            return False
        try:
            self.blocks.put_nowait(block)
            return True
        except queue.Full:
            return await run_in_threadpool(self._wait, block)

    async def receive(self, request):
        size = 0
        try:
            async for block in request.stream():
                size += len(block)
                if size > MAX_ARCHIVE_BYTES or (block and not await self.offer(block)):
                    return await self.offer(_ABORTED)
        except Exception:
            return await self.offer(_ABORTED)  # A lost client leaves only an unpublished staging file.
        return await self.offer(None)


def create_app(application=None):
    from modules.bootstrap_hooks import register_all_hooks

    register_all_hooks()

    @asynccontextmanager
    async def lifespan(app):
        engine = None
        dbos_engine = None
        client = None
        if app.state.runner is None:
            from dbos import DBOSClient, DBOSPortableJSONSerializer
            from database.connection import create_engine_from_settings
            from database.settings import load_database_settings
            from modules.workflow.version import APPLICATION_NAME, DBOS_SCHEMA

            settings = load_database_settings("worker")
            engine = create_engine_from_settings(settings, purpose="remote")
            dbos_engine = create_engine_from_settings(settings, purpose="dbos_client")
            client = DBOSClient(
                system_database_engine=dbos_engine, dbos_system_schema=DBOS_SCHEMA,
                application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
                use_listen_notify=False, retry_connection_errors=False,
                system_database_polling_concurrency=1, observability_query_timeout_sec=5,
            )
            app.state.runner = _default_application(engine, client=client)
        try:
            yield
        finally:
            try:
                if client is not None:
                    client.destroy()
            finally:
                try:
                    if dbos_engine is not None:
                        dbos_engine.dispose()
                finally:
                    if engine is not None:
                        engine.dispose()

    app = FastAPI(title="CloudHelm development Runner channel", version="0.4.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, debug=False)
    app.state.runner = application

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.url.scheme != "https" and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            return _rejection("runner_tls_required")
        if _is_upload(request):
            return await call_next(request)  # The archive is streamed and bounded by the store intake.
        length = request.headers.get("content-length", "0")
        if not length.isdecimal() or int(length) > MAX_MESSAGE_BYTES:
            return _rejection("runner_message_too_large")
        body = bytearray()
        async for block in request.stream():
            body.extend(block)
            if len(body) > MAX_MESSAGE_BYTES:
                return _rejection("runner_message_too_large")
        request._body = bytes(body)
        if body:
            try:
                json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)
            except (ValueError, UnicodeError):
                return _rejection("runner_request_invalid")
        return await call_next(request)

    @app.exception_handler(ResourceError)
    @app.exception_handler(TaskBoundaryError)
    async def rejected(request, error):
        return _rejection(error.code)

    @app.exception_handler(IdentityError)
    async def not_current(request, error):
        return _rejection("runner_gate_closed")

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return _rejection("runner_request_invalid")

    @app.exception_handler(Exception)
    async def failed(request, error):
        # Stored-row, clock, driver and storage failures are not safe to echo.
        return _rejection("runner_channel_unavailable")

    def token(authorization):
        if authorization is None or not authorization.startswith("Bearer "):
            raise RunnerChannelError("runner_authentication_failed", status_code=401)
        return SecretStr(authorization[7:])

    def stream_binding(executor: str | None = Header(default=None, alias=EXECUTOR_HEADER),
                       generation: str | None = Header(default=None, alias=GENERATION_HEADER)) -> RunnerBinding:
        try:
            if generation is None or not generation.isascii() or not generation.isdecimal() or len(generation) > 16:
                raise ValueError
            return RunnerBinding(executor_instance_id=executor, resource_generation=int(generation))
        except ValueError:
            raise RunnerChannelError("runner_request_invalid", status_code=422) from None

    @app.post("/runner/v1/hello", response_model=RunnerEnrollment)
    def hello(body: RunnerBinding, authorization: str | None = Header(default=None)):
        return app.state.runner.hello(token(authorization), body)

    @app.post("/runner/v1/poll", response_model=RunnerPollResult)
    def poll(body: RunnerPoll, authorization: str | None = Header(default=None)):
        return app.state.runner.poll(token(authorization), body)

    @app.post("/runner/v1/gate", response_model=RunnerGateResult)
    def gate(body: RunnerReservationRef, authorization: str | None = Header(default=None)):
        return app.state.runner.gate(token(authorization), body)

    @app.post("/runner/v1/receipts", response_model=RunnerReceiptResult)
    def receipt(body: RunnerReceiptReport, authorization: str | None = Header(default=None)):
        return app.state.runner.receipt(token(authorization), body)

    @app.post("/runner/v1/checks/poll", response_model=NodeCheckPoll)
    def next_check(body: RunnerBinding, authorization: str | None = Header(default=None)):
        return app.state.runner.next_check(token(authorization), body)

    @app.post("/runner/v1/checks/gate", response_model=RunnerGateResult)
    def check_gate(body: RunnerReservationRef, authorization: str | None = Header(default=None)):
        return app.state.runner.check_gate(token(authorization), body)

    @app.post("/runner/v1/checks/report", response_model=RunnerAcceptanceResult)
    def check_report(body: NodeCheckReport, authorization: str | None = Header(default=None)):
        return app.state.runner.check_report(token(authorization), body)

    @app.post("/runner/v1/builds/gate", response_model=RunnerGateResult)
    def build_gate(body: RunnerBuildRef, authorization: str | None = Header(default=None)):
        return app.state.runner.build_gate(token(authorization), body)

    @app.post("/runner/v1/builds/acceptance", response_model=RunnerAcceptanceResult)
    def acceptance(body: RunnerBuildAcceptance, authorization: str | None = Header(default=None)):
        return app.state.runner.accept(token(authorization), body)

    @app.post("/runner/v1/builds/inspection", response_model=RunnerInspectionResult)
    def inspection(body: RunnerBuildInspection, authorization: str | None = Header(default=None)):
        return app.state.runner.inspect(token(authorization), body)

    @app.post("/runner/v1/builds/artifacts/status", response_model=RunnerArtifactStatus)
    def artifact_status(body: RunnerArtifactRef, authorization: str | None = Header(default=None)):
        return app.state.runner.artifact_status(token(authorization), body)

    def source_stream(operation_id: str = Path(min_length=1, max_length=160),
                      binding: RunnerBinding = Depends(stream_binding),
                      authorization: str | None = Header(default=None)):
        with app.state.runner.open_source(token(authorization), binding, operation_id) as stream:
            yield stream

    @app.get("/runner/v1/builds/{operation_id}/source")
    def source(stream: BinaryIO = Depends(source_stream, scope="request")):
        def chunks():
            while block := stream.read(65536):
                yield block

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    @app.put("/runner/v1/builds/{operation_id}/artifacts/{storage_id}", response_model=RunnerArtifactStatus)
    async def upload(request: Request, operation_id: str = Path(min_length=1, max_length=160),
                     storage_id: str = Path(pattern=r"^oci-[0-9a-f]{64}$"),
                     binding: RunnerBinding = Depends(stream_binding),
                     authorization: str | None = Header(default=None)):
        bearer, intake = token(authorization), _Upload()

        def consume():
            try:
                return app.state.runner.upload_artifact(bearer, binding, operation_id, storage_id, intake.chunks())
            finally:
                intake.finished.set()  # Release a producer blocked on a consumer that ended early.

        task = asyncio.ensure_future(run_in_threadpool(consume))
        await intake.receive(request)
        return await task

    return app
