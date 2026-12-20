"""Outbound authenticated channel from an independent Runner to the Hub (`runner/v1`)."""

import json
import os
import re
import stat
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr, ValidationError

from packages.contracts.p1.runner_channel import (
    EXECUTOR_HEADER, GENERATION_HEADER, MAX_MESSAGE_BYTES, RunnerAcceptanceResult, RunnerArtifactRef,
    RunnerArtifactStatus, RunnerBinding, RunnerEnrollment, RunnerGateResult, RunnerInspectionResult, RunnerPoll,
    RunnerPollResult, RunnerReceiptReport, RunnerReceiptResult, RunnerReservationRef, read_source_frame,
)
from packages.contracts.p1.runner_checks import NodeCheckJob, NodeCheckPoll, NodeCheckReport

_HUB_ERROR_ACTIONS = {
    code: action
    for action, codes in {
        "check_registration": ("runner_authentication_failed", "runner_pool_scope_mismatch", "runner_executor_stale"),
        "correct_request": ("runner_request_invalid", "runner_message_too_large"),
        "reconcile_original": (
            "runner_gate_closed", "runner_dispatch_identity_conflict", "runner_dispatch_not_found",
            "runner_inspection_scope_exceeded", "runner_source_unavailable", "runner_artifact_rejected",
        ),
        "reconnect": ("runner_channel_unavailable",),
        "check_protocol": ("runner_tls_required",),
    }.items()
    for code in codes
}
CHANNEL_ERROR_ACTIONS = {
    **_HUB_ERROR_ACTIONS,
    "runner_enrollment_mismatch": "check_registration",
    "runner_connection_unavailable": "reconnect",
    "runner_response_invalid": "check_protocol",
}


class RunnerHubError(OSError):
    """A fixed diagnostic that is safe to print at the Runner's maintenance output."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code
        self.action = CHANNEL_ERROR_ACTIONS[code]


def read_token(path) -> SecretStr:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        state = os.fstat(descriptor)
        if (not stat.S_ISREG(state.st_mode) or state.st_uid != os.getuid()
                or state.st_mode & 0o077 or state.st_size > 256):
            raise ValueError("runner_token_file_not_private")
        value = os.read(descriptor, 257).decode("ascii", errors="replace").strip()
    finally:
        os.close(descriptor)
    if not re.fullmatch(r"chru1_[A-Za-z0-9_-]{43}", value):
        raise ValueError("runner_token_file_invalid")
    return SecretStr(value)


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _response_data(response):
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise RunnerHubError("runner_response_invalid")
    data = bytearray()
    for chunk in response.iter_bytes():
        if len(data) + len(chunk) > MAX_MESSAGE_BYTES:
            raise RunnerHubError("runner_response_invalid")
        data.extend(chunk)
    return bytes(data)


def _reject(response):
    """Only a known code from the authenticated channel is surfaced; other bodies are not echoed."""
    if 400 <= response.status_code < 600:
        try:
            value = json.loads(_response_data(response).decode("utf-8"), object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            value = None
        if isinstance(value, dict) and len(value) == 1 and value.get("code") in _HUB_ERROR_ACTIONS:
            raise RunnerHubError(value["code"])
    raise RunnerHubError("runner_response_invalid")


class HubChannel:
    def __init__(self, url, token_file, *, verify=True):
        parts = urlsplit(url)
        if (parts.username or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}
                or parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"})
                or verify is False):
            raise ValueError("runner_authenticated_tls_required")
        self._token = read_token(token_file)
        self.client = httpx.Client(base_url=url.rstrip("/"), verify=verify, follow_redirects=False,
            trust_env=False, timeout=httpx.Timeout(30, read=60))

    def _headers(self, binding=None):
        headers = {"Authorization": "Bearer " + self._token.get_secret_value(), "Accept-Encoding": "identity"}
        if binding is not None:
            headers |= {EXECUTOR_HEADER: binding.executor_instance_id,
                        GENERATION_HEADER: str(binding.resource_generation)}
        return headers

    def _exchange(self, method, path, schema, *, binding=None, timeout=None, headers=None, **content):
        options = {} if timeout is None else {"timeout": timeout}
        try:
            with self.client.stream(method, "/runner/v1/" + path, headers=self._headers(binding) | (headers or {}),
                                    **content, **options) as response:
                if response.status_code != 200:
                    _reject(response)
                data = _response_data(response)
        except httpx.HTTPError:
            raise RunnerHubError("runner_connection_unavailable") from None
        try:
            return schema.model_validate_json(data)
        except ValidationError:
            raise RunnerHubError("runner_response_invalid") from None

    def _post(self, path, body, schema, **options):
        return self._exchange("POST", path, schema, json=body.model_dump(mode="json"), **options)

    def hello(self, binding: RunnerBinding) -> RunnerEnrollment:
        return self._post("hello", binding, RunnerEnrollment)

    def poll(self, binding, known_operation_ids) -> RunnerPollResult:
        return self._post("poll", RunnerPoll(binding=binding, known_operation_ids=tuple(known_operation_ids)),
                          RunnerPollResult)

    def gate(self, binding, reservation_id) -> None:
        """Raises unless the Hub currently allows this reservation to start."""
        self._post("gate", RunnerReservationRef(binding=binding, reservation_id=reservation_id),
                   RunnerGateResult, timeout=httpx.Timeout(20))

    def receipt(self, binding, receipt):
        return self._post("receipts", RunnerReceiptReport(binding=binding, receipt=receipt),
                          RunnerReceiptResult).allocation

    def next_check(self, binding: RunnerBinding) -> NodeCheckJob | None:
        return self._post("checks/poll", binding, NodeCheckPoll).job

    def check_gate(self, binding, reservation_id) -> None:
        self._post("checks/gate", RunnerReservationRef(binding=binding, reservation_id=reservation_id),
                   RunnerGateResult, timeout=httpx.Timeout(20))

    def check_report(self, report: NodeCheckReport) -> None:
        self._post("checks/report", report, RunnerAcceptanceResult)

    def build_gate(self, reference) -> None:
        self._post("builds/gate", reference, RunnerGateResult, timeout=httpx.Timeout(20))

    def acceptance(self, acceptance) -> None:
        self._post("builds/acceptance", acceptance, RunnerAcceptanceResult)

    def inspection(self, inspection) -> str:
        return self._post("builds/inspection", inspection, RunnerInspectionResult).status

    def artifact_status(self, binding, operation_id, storage_id) -> bool:
        reference = RunnerArtifactRef(binding=binding, operation_id=operation_id, storage_id=storage_id)
        status = self._post("builds/artifacts/status", reference, RunnerArtifactStatus)
        if status.storage_id != storage_id:
            raise RunnerHubError("runner_response_invalid")
        return status.present

    def source(self, binding, operation_id, manifest_digest) -> dict[str, bytes]:
        """Fixed candidate bytes, accepted only when they match the manifest named by the BuildRun."""
        try:
            with self.client.stream("GET", "/runner/v1/builds/" + quote(operation_id, safe="") + "/source",
                                    headers=self._headers(binding)) as response:
                if response.status_code != 200:
                    _reject(response)
                if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                    raise RunnerHubError("runner_response_invalid")
                blocks, pending = response.iter_bytes(65536), bytearray()

                def read(count):
                    while len(pending) < count:
                        block = next(blocks, None)
                        if block is None:
                            break
                        pending.extend(block)
                    data = bytes(pending[:count])
                    del pending[:count]
                    return data

                return read_source_frame(read, manifest_digest)
        except httpx.HTTPError:
            raise RunnerHubError("runner_connection_unavailable") from None

    def upload_artifact(self, binding, operation_id, storage_id, stream) -> None:
        """Send one retained archive with its exact length; the Hub rehashes it before answering `present`."""
        def blocks():
            while block := stream.read(65536):
                yield block

        path = "builds/" + quote(operation_id, safe="") + "/artifacts/" + quote(storage_id, safe="")
        length = {"Content-Length": str(os.fstat(stream.fileno()).st_size)}
        status = self._exchange("PUT", path, RunnerArtifactStatus, binding=binding, headers=length,
                                content=blocks(), timeout=httpx.Timeout(30, read=900))
        if status.storage_id != storage_id or not status.present:
            raise RunnerHubError("runner_response_invalid")

    def close(self):
        self.client.close()
