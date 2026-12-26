"""Outbound authenticated channel from an independent Runner to the Hub (`runner/v1`)."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import json
import math
import os
import random
import re
import stat
import time
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr, ValidationError

from packages.contracts.nodes.runner_channel import (
    EXECUTOR_HEADER,
    GENERATION_HEADER,
    MAX_MESSAGE_BYTES,
    RunnerAcceptanceResult,
    RunnerArtifactRef,
    RunnerArtifactStatus,
    RunnerBinding,
    RunnerEnrollment,
    RunnerGateResult,
    RunnerInspectionResult,
    RunnerPoll,
    RunnerPollResult,
    RunnerReceiptReport,
    RunnerReceiptResult,
    RunnerReservationRef,
    read_source_frame,
)
from packages.contracts.nodes.runner_checks import NodeCheckJob, NodeCheckPoll, NodeCheckReport

_RETRY_MAX_ATTEMPTS = 3
_RETRY_BASE_DELAY_SECONDS = 0.5
_RETRY_MAX_DELAY_SECONDS = 4.0
_RETRY_AFTER_MAX_SECONDS = 5.0
# 429/503 属于上游未受理或未提交时的瞬时退避；408/502/504 可能发生在服务端处理之后，仅幂等请求重试。
_RETRY_DEFINITE_UNSENT_STATUSES = frozenset({429, 503})
_RETRY_AMBIGUOUS_STATUSES = frozenset({408, 502, 504})
_RETRY_TRANSIENT_STATUSES = _RETRY_DEFINITE_UNSENT_STATUSES | _RETRY_AMBIGUOUS_STATUSES
# 建连前失败可确认请求未到达 Hub，所有接口均可安全重试。
_RETRY_DEFINITE_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)
# 读超时或连接中断时服务端可能已处理请求，仅幂等接口允许重试。
_RETRY_AMBIGUOUS_IO_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)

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


class _RetryableResponseError(Exception):
    """内部标记：HTTP 状态属于瞬时故障且不包含明确业务拒绝码，可按退避策略重试。"""

    def __init__(self, error: RunnerHubError, response: httpx.Response):
        self.error = error
        self.response = response


def _should_retry_response(
    response: httpx.Response,
    error: RunnerHubError,
    *,
    retry_on_ambiguous_io: bool = True,
) -> bool:
    allowed = _RETRY_TRANSIENT_STATUSES if retry_on_ambiguous_io else _RETRY_DEFINITE_UNSENT_STATUSES
    if response.status_code not in allowed:
        return False
    return error.code in {"runner_channel_unavailable", "runner_response_invalid"}


def _should_retry_error(error: httpx.HTTPError, *, retry_on_ambiguous_io: bool) -> bool:
    if isinstance(error, _RETRY_DEFINITE_UNSENT_ERRORS):
        return True
    return retry_on_ambiguous_io and isinstance(error, _RETRY_AMBIGUOUS_IO_ERRORS)


def _raise_for_status(response: httpx.Response, *, retry_on_ambiguous_io: bool = True) -> None:
    try:
        _reject(response)
    except RunnerHubError as error:
        if _should_retry_response(response, error, retry_on_ambiguous_io=retry_on_ambiguous_io):
            raise _RetryableResponseError(error, response) from None
        raise


def _parse_retry_after(response: httpx.Response | None) -> float | None:
    if response is None:
        return None
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    value = raw.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            target = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if target is None:
            return None
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        seconds = (target - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(0.0, min(seconds, _RETRY_AFTER_MAX_SECONDS))


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:
    retry_after = _parse_retry_after(response)
    if retry_after is not None:
        return retry_after
    base = min(_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)), _RETRY_MAX_DELAY_SECONDS)
    jitter = random.uniform(0.0, min(0.25, base * 0.25))
    return min(base + jitter, _RETRY_MAX_DELAY_SECONDS)


def _run_with_retry(request_once, *, max_attempts: int | None = None, retry_on_ambiguous_io: bool = False):
    """对瞬时网络异常和网关瞬态错误做有限次指数退避重试，耗尽后按原异常契约抛出。"""
    attempts = max(1, _RETRY_MAX_ATTEMPTS if max_attempts is None else max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            return request_once()
        except _RetryableResponseError as retryable:
            if attempt >= attempts:
                raise retryable.error from None
            delay = _retry_delay(attempt, retryable.response)
        except httpx.HTTPError as error:
            if not _should_retry_error(error, retry_on_ambiguous_io=retry_on_ambiguous_io) or attempt >= attempts:
                raise RunnerHubError("runner_connection_unavailable") from None
            delay = _retry_delay(attempt)
        time.sleep(delay)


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

    def _exchange(self, method, path, schema, *, binding=None, timeout=None, headers=None,
                  content_factory=None, max_attempts=None, retry_on_ambiguous_io: bool = False, **content):
        options = {} if timeout is None else {"timeout": timeout}
        request_headers = self._headers(binding) | (headers or {})
        url = "/runner/v1/" + path

        def attempt():
            request_content = dict(content)
            if content_factory is not None:
                request_content["content"] = content_factory()
            with self.client.stream(method, url, headers=request_headers,
                                    **request_content, **options) as response:
                if response.status_code != 200:
                    _raise_for_status(response, retry_on_ambiguous_io=retry_on_ambiguous_io)
                return _response_data(response)

        data = _run_with_retry(attempt, max_attempts=max_attempts, retry_on_ambiguous_io=retry_on_ambiguous_io)
        try:
            return schema.model_validate_json(data)
        except ValidationError:
            raise RunnerHubError("runner_response_invalid") from None

    def _post(self, path, body, schema, *, retry_on_ambiguous_io: bool = False, **options):
        return self._exchange("POST", path, schema, json=body.model_dump(mode="json"),
                              retry_on_ambiguous_io=retry_on_ambiguous_io, **options)

    def hello(self, binding: RunnerBinding) -> RunnerEnrollment:
        return self._post("hello", binding, RunnerEnrollment, retry_on_ambiguous_io=True)

    def poll(self, binding, known_operation_ids) -> RunnerPollResult:
        return self._post("poll", RunnerPoll(binding=binding, known_operation_ids=tuple(known_operation_ids)),
                          RunnerPollResult, retry_on_ambiguous_io=True)

    def gate(self, binding, reservation_id) -> None:
        """Raises unless the Hub currently allows this reservation to start."""
        self._post("gate", RunnerReservationRef(binding=binding, reservation_id=reservation_id),
                   RunnerGateResult, timeout=httpx.Timeout(20), retry_on_ambiguous_io=True)

    def receipt(self, binding, receipt):
        # Hub 按 receipt.sequence 与原文去重，同条回执重放返回当前分配结果。
        return self._post("receipts", RunnerReceiptReport(binding=binding, receipt=receipt),
                          RunnerReceiptResult, retry_on_ambiguous_io=True).allocation

    def next_check(self, binding: RunnerBinding) -> NodeCheckJob | None:
        return self._post("checks/poll", binding, NodeCheckPoll, retry_on_ambiguous_io=True).job

    def check_gate(self, binding, reservation_id) -> None:
        self._post("checks/gate", RunnerReservationRef(binding=binding, reservation_id=reservation_id),
                   RunnerGateResult, timeout=httpx.Timeout(20), retry_on_ambiguous_io=True)

    def check_report(self, report: NodeCheckReport) -> None:
        # Hub 按 (reservation_id, step_key) 与完整内容去重。
        self._post("checks/report", report, RunnerAcceptanceResult, retry_on_ambiguous_io=True)

    def build_gate(self, reference) -> None:
        self._post("builds/gate", reference, RunnerGateResult, timeout=httpx.Timeout(20), retry_on_ambiguous_io=True)

    def acceptance(self, acceptance) -> None:
        # Hub 按 operation_id 与原文核对，相同受理记录重放直接返回 recorded。
        self._post("builds/acceptance", acceptance, RunnerAcceptanceResult, retry_on_ambiguous_io=True)

    def inspection(self, inspection) -> str:
        # Hub 在检查次数上限与状态前先比对最新一条巡检记录，完全相同则不重复写入。
        return self._post("builds/inspection", inspection, RunnerInspectionResult, retry_on_ambiguous_io=True).status

    def artifact_status(self, binding, operation_id, storage_id) -> bool:
        reference = RunnerArtifactRef(binding=binding, operation_id=operation_id, storage_id=storage_id)
        status = self._post("builds/artifacts/status", reference, RunnerArtifactStatus, retry_on_ambiguous_io=True)
        if status.storage_id != storage_id:
            raise RunnerHubError("runner_response_invalid")
        return status.present

    def source(self, binding, operation_id, manifest_digest) -> dict[str, bytes]:
        """Fixed candidate bytes, accepted only when they match the manifest named by the BuildRun."""
        url = "/runner/v1/builds/" + quote(operation_id, safe="") + "/source"
        request_headers = self._headers(binding)

        def attempt():
            with self.client.stream("GET", url, headers=request_headers) as response:
                if response.status_code != 200:
                    _raise_for_status(response, retry_on_ambiguous_io=True)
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

        return _run_with_retry(attempt, retry_on_ambiguous_io=True)

    def upload_artifact(self, binding, operation_id, storage_id, stream) -> None:
        """Send one retained archive with its exact length; the Hub rehashes it before answering `present`."""
        # 只有可重置位置的文件流才允许重试；不可 seek 的流只发送一次，避免耗尽后重传空数据。
        can_retry = callable(getattr(stream, "seekable", None)) and stream.seekable()

        def make_content():
            if can_retry:
                stream.seek(0)

            def blocks():
                while block := stream.read(65536):
                    yield block

            return blocks()

        path = "builds/" + quote(operation_id, safe="") + "/artifacts/" + quote(storage_id, safe="")
        length = {"Content-Length": str(os.fstat(stream.fileno()).st_size)}
        # Hub 制品库按 SHA-256 storage_id 内容寻址发布，相同字节重传幂等。
        status = self._exchange("PUT", path, RunnerArtifactStatus, binding=binding, headers=length,
                                content_factory=make_content, max_attempts=_RETRY_MAX_ATTEMPTS if can_retry else 1,
                                retry_on_ambiguous_io=can_retry, timeout=httpx.Timeout(30, read=900))
        if status.storage_id != storage_id or not status.present:
            raise RunnerHubError("runner_response_invalid")

    def close(self):
        self.client.close()
