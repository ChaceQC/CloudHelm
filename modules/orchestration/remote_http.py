"""Dedicated Hub worker-role facade; it never starts an additional DBOS worker."""

from contextlib import asynccontextmanager
from importlib import import_module
from typing import BinaryIO
import os
import json

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import SecretStr

from modules.common.errors import TaskBoundaryError
from packages.contracts.deployments.cancellation import RemoteStopQuery, RemoteStopReceipt
from packages.contracts.deployments.closeout import RemoteCloseoutReceipt
from packages.contracts.maintenance.backups import (
    BackupPermit,
    BackupPermitRequest,
    RemoteBackupResult,
    RemoteRestoreResult,
    RestorePermit,
    RestorePermitRequest,
)
from packages.contracts.maintenance.emergency import (
    EmergencyDecision,
    EmergencyDecisionQuery,
    EmergencyReceipt,
    EmergencyReport,
)
from packages.contracts.maintenance.restart import RestartPermit, RestartPermitRequest, RestartResult
from packages.contracts.nodes.remote_channel import (
    RemoteBindings,
    RemoteBundleInputs,
    RemoteBundleInputsRequest,
    RemoteEvidenceReportAck,
    RemoteEvidenceReportRequest,
    RemoteHello,
    RemoteObservationRequest,
    RemoteOperationStatus,
    RemoteOperationStatusRequest,
    RemotePermit,
    RemotePermitRequest,
    RemotePoll,
    RemotePollResult,
    RemoteProbeReportAck,
    RemoteProbeReportRequest,
    RemoteStepResult,
    RemoteTimeSample,
)

BUNDLE_RESPONSE_LIMIT = 4 * 1024 * 1024
REQUEST_BODY_LIMIT = 524_288


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate_key")
    return value


def _invalid_number(value):
    raise ValueError("non_finite_number")


def create_app(application=None):
    from modules.bootstrap_hooks import register_all_hooks

    register_all_hooks()

    @asynccontextmanager
    async def lifespan(app):
        engine = None
        dbos_engine = None
        client = None
        if app.state.remote is None:
            from dbos import DBOSClient, DBOSPortableJSONSerializer
            from database.connection import create_engine_from_settings
            from database.settings import load_database_settings
            from modules.orchestration.remote_application import RemoteApplication
            from modules.artifacts.content_store import ArtifactStore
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
            artifact_root = os.environ.get("CLOUDHELM_REMOTE_ARTIFACT_ROOT")
            store = ArtifactStore(artifact_root) if artifact_root else None
            app.state.remote = RemoteApplication(engine, artifact_store=store, client=client)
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

    app = FastAPI(title="CloudHelm Remote Agent channel", version="0.16.0", lifespan=lifespan,
        docs_url=None, redoc_url=None, debug=False)
    app.state.remote = application

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.url.scheme != "https" and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            return JSONResponse({"code": "remote_tls_required"}, status_code=403)
        length = request.headers.get("content-length", "0")
        if not length.isdecimal() or int(length) > REQUEST_BODY_LIMIT:
            return JSONResponse({"code": "remote_message_too_large"}, status_code=413)
        body = bytearray()
        async for block in request.stream():
            body.extend(block)
            if len(body) > REQUEST_BODY_LIMIT:
                return JSONResponse({"code": "remote_message_too_large"}, status_code=413)
        request._body = bytes(body)
        if body:
            try:
                json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)
            except (ValueError, UnicodeError):
                return JSONResponse({"code": "remote_request_invalid"}, status_code=422)
        return await call_next(request)

    @app.exception_handler(TaskBoundaryError)
    async def rejected(request, error):
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    @app.exception_handler(ValueError)
    async def unavailable(request, error):
        # Validation/clock/provider errors are not safe to echo.
        return JSONResponse({"code": "remote_gate_unavailable"}, status_code=409)

    @app.exception_handler(Exception)
    async def failed(request, error):
        return JSONResponse({"code": "remote_channel_unavailable"}, status_code=503)

    @app.exception_handler(import_module("fastapi.exceptions").RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({"code": "remote_request_invalid"}, status_code=422)

    def token(authorization):
        if authorization is None or not authorization.startswith("Bearer "):
            raise TaskBoundaryError("remote_authentication_failed", status_code=401)
        return SecretStr(authorization[7:])

    @app.post("/remote/v1/sample", response_model=RemoteTimeSample)
    def sample(body: RemoteHello, authorization: str | None = Header(default=None)):
        return app.state.remote.sample(token(authorization), body)

    @app.post("/remote/v1/poll", response_model=RemotePollResult)
    def poll(body: RemotePoll, authorization: str | None = Header(default=None)):
        return app.state.remote.poll(token(authorization), body)

    @app.post("/remote/v1/bindings", response_model=RemoteBindings)
    def bindings(body: RemotePoll, authorization: str | None = Header(default=None)):
        return app.state.remote.bindings(token(authorization), body)

    @app.post("/remote/v1/observations")
    def observe(body: RemoteObservationRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.observe(token(authorization), body)

    @app.post("/remote/v1/probes/reports", response_model=RemoteProbeReportAck)
    def probe_reports(body: RemoteProbeReportRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.report_probes(token(authorization), body)

    @app.post("/remote/v1/evidence", response_model=RemoteEvidenceReportAck)
    def evidence_report(body: RemoteEvidenceReportRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.report_evidence(token(authorization), body)

    @app.post("/remote/v1/permits", response_model=RemotePermit)
    def permit(body: RemotePermitRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.permit(token(authorization), body)

    @app.post("/remote/v1/operations/{operation_id}/status", response_model=RemoteOperationStatus)
    def operation_status(
        operation_id: str,
        body: RemoteOperationStatusRequest,
        authorization: str | None = Header(default=None),
    ):
        return app.state.remote.operation_status(token(authorization), operation_id, body)

    @app.post("/remote/v1/operations/{operation_id}/bundle-inputs", response_model=RemoteBundleInputs)
    def bundle_inputs(operation_id: str, body: RemoteBundleInputsRequest, authorization: str | None = Header(default=None)):
        bundle = app.state.remote.bundle_inputs(token(authorization), operation_id, body)
        encoded = bundle.model_dump_json().encode("utf-8")
        if len(encoded) > BUNDLE_RESPONSE_LIMIT:
            return JSONResponse({"code": "remote_response_too_large"}, status_code=413)
        return Response(content=encoded, media_type="application/json")

    @app.post("/remote/v1/results")
    def result(body: RemoteStepResult, authorization: str | None = Header(default=None)):
        return app.state.remote.report(token(authorization), body)

    @app.post("/remote/v1/restarts/permits", response_model=RestartPermit)
    def restart_permit(body: RestartPermitRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.restart_permit(token(authorization), body)

    @app.post("/remote/v1/restarts/results", response_model=dict[str, str])
    def restart_result(body: RestartResult, authorization: str | None = Header(default=None)):
        return app.state.remote.restart_result(token(authorization), body)

    @app.post("/remote/v1/backups/permits", response_model=BackupPermit)
    def backup_permit(body: BackupPermitRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.backup_permit(token(authorization), body)

    @app.post("/remote/v1/backups/results", response_model=dict[str, str])
    def backup_result(body: RemoteBackupResult, authorization: str | None = Header(default=None)):
        return app.state.remote.backup_result(token(authorization), body)

    @app.post("/remote/v1/restores/permits", response_model=RestorePermit)
    def restore_permit(body: RestorePermitRequest, authorization: str | None = Header(default=None)):
        return app.state.remote.restore_permit(token(authorization), body)

    @app.post("/remote/v1/restores/results", response_model=dict[str, str])
    def restore_result(body: RemoteRestoreResult, authorization: str | None = Header(default=None)):
        return app.state.remote.restore_result(token(authorization), body)

    @app.post("/remote/v1/stop-requests", response_model=RemotePollResult)
    def stop_request(body: RemoteStopQuery, authorization: str | None = Header(default=None)):
        return app.state.remote.stop_request(token(authorization), body)

    @app.post("/remote/v1/stops", response_model=dict[str, str])
    def stop(body: RemoteStopReceipt, authorization: str | None = Header(default=None)):
        return app.state.remote.stop(token(authorization), body)

    @app.post("/remote/v1/closeouts", response_model=dict[str, str])
    def closeout(body: RemoteCloseoutReceipt, authorization: str | None = Header(default=None)):
        return app.state.remote.closeout(token(authorization), body)

    @app.post("/remote/v1/emergency/reports", response_model=dict[str, str])
    def emergency_report(body: EmergencyReport, authorization: str | None = Header(default=None)):
        return app.state.remote.emergency_report(token(authorization), body)

    @app.post("/remote/v1/emergency/decision", response_model=EmergencyDecision)
    def emergency_decision(body: EmergencyDecisionQuery, authorization: str | None = Header(default=None)):
        return app.state.remote.emergency_decision(token(authorization), body.maintenance_id)

    @app.post("/remote/v1/emergency/receipts", response_model=dict[str, str])
    def emergency_receipt(body: EmergencyReceipt, authorization: str | None = Header(default=None)):
        return app.state.remote.emergency_receipt(token(authorization), body)

    def artifact_stream(operation: str, storage_id: str, authorization: str | None = Header(default=None)):
        with app.state.remote.open_artifact(token(authorization), operation, storage_id) as stream:
            yield stream

    @app.get("/remote/v1/artifacts/{operation}/{storage_id}")
    def artifact(
        stream: BinaryIO = Depends(artifact_stream, scope="request"),
        range_header: str | None = Header(default=None, alias="Range"),
    ):
        total_size = os.fstat(stream.fileno()).st_size
        start = 0
        end = total_size - 1
        status_code = 200
        headers = {"Accept-Ranges": "bytes"}

        if range_header is not None:
            raw = range_header.strip()
            if not raw.startswith("bytes=") or "," in raw:
                return JSONResponse({"code": "remote_request_invalid"}, status_code=416,
                                    headers={"Content-Range": f"bytes */{total_size}"})
            spec = raw[6:].strip()
            if "-" not in spec:
                return JSONResponse({"code": "remote_request_invalid"}, status_code=416,
                                    headers={"Content-Range": f"bytes */{total_size}"})
            start_s, end_s = spec.split("-", 1)
            if not start_s.isdigit() or (end_s and not end_s.isdigit()):
                return JSONResponse({"code": "remote_request_invalid"}, status_code=416,
                                    headers={"Content-Range": f"bytes */{total_size}"})
            start = int(start_s)
            end = min(int(end_s), total_size - 1) if end_s else total_size - 1
            if total_size == 0 or start < 0 or start >= total_size or end < start:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{total_size}"})
            stream.seek(start)
            status_code = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"

        remaining_total = max(0, end - start + 1) if total_size > 0 else 0
        headers["Content-Length"] = str(remaining_total)

        def chunks():
            left = remaining_total
            while left > 0:
                block = stream.read(min(65536, left))
                if not block:
                    break
                left -= len(block)
                yield block

        return StreamingResponse(chunks(), status_code=status_code, media_type="application/octet-stream", headers=headers)

    return app
