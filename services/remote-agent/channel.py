"""Outbound authenticated HTTPS, bounded JSON and content-addressed archive transfer."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import json
import math
import os
import random
import stat
import time
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr, ValidationError

from packages.contracts.common.primitives import delivery_digest
from packages.contracts.deployments.cancellation import RemoteStopQuery
from packages.contracts.maintenance.backups import (
    BackupPermit,
    BackupPermitRequest,
    RemoteBackupResult,
    RemoteRestoreResult,
    RestorePermit,
    RestorePermitRequest,
)
from packages.contracts.maintenance.emergency import EmergencyDecision, EmergencyDecisionQuery
from packages.contracts.maintenance.restart import RestartPermit
from packages.contracts.nodes.remote_channel import (
    RemoteBindings,
    RemoteBundleInputs,
    RemoteBundleInputsRequest,
    RemoteEvidenceReportAck,
    RemoteEvidenceReportRequest,
    RemoteObservationRequest,
    RemoteOperationStatus,
    RemoteOperationStatusRequest,
    RemotePermit,
    RemotePoll,
    RemotePollResult,
    RemoteProbeReportAck,
    RemoteProbeReportRequest,
    RemoteTimeSample,
)
from .ledger import RemoteError


_JSON_LIMIT = 524_288
_BUNDLE_JSON_LIMIT = 4 * 1024 * 1024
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
# 读超时或连接中断时服务端可能已处理请求，仅幂等查询与幂等上报允许重试。
_RETRY_AMBIGUOUS_IO_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
_HUB_ERROR_ACTIONS = {
    code: action
    for action, codes in {
        "check_registration": (
            "remote_authentication_failed", "remote_executor_stale", "remote_target_scope_mismatch",
            "delivery_target_unavailable", "delivery_target_invalid", "target_observation_binding_mismatch",
        ),
        "correct_request": ("remote_request_invalid", "remote_message_too_large", "remote_step_unknown"),
        "reconcile_original": (
            "remote_gate_unavailable", "remote_time_sample_missing", "remote_time_mapping_invalid",
            "remote_sample_nonce_rebound", "remote_plan_digest_mismatch", "remote_previous_execution_unresolved",
            "remote_original_execution_needs_reconciliation", "remote_execution_gate_closed",
            "remote_intermediate_state_drift", "remote_grant_limit", "remote_old_start_path_not_closed",
            "remote_environment_execution_conflict", "remote_artifact_not_in_plan", "remote_artifact_node_only",
            "remote_message_identity_conflict", "remote_terminal_fact_conflict", "remote_result_unbound",
            "remote_bindings_scope_exceeded", "remote_bundle_inputs_too_large",
            "remote_registry_access_denied", "remote_database_secret_rotation_failed",
            "remote_database_secret_rotation_requires_plan", "remote_migration_command_failed",
            "emergency_disabled", "emergency_binding_invalid", "emergency_decision_pending",
            "emergency_maintenance_not_found", "emergency_handback_mismatch", "emergency_reconciliation_required",
            "remote_result_binding_invalid", "remote_result_unreconciled_resources",
            "remote_database_evidence_incomplete", "remote_health_window_incomplete", "remote_service_identity_mismatch",
            "remote_closeout_binding_invalid", "remote_closeout_scope_invalid", "remote_closeout_revision_mismatch",
            "remote_closeout_grants_invalid", "remote_closeout_runtime_started", "deployment_operation_conflict",
            "deployment_operation_not_found", "deployment_operation_closed", "deployment_approval_digest_mismatch",
            "deployment_cancel_requested", "remote_stop_binding_invalid", "remote_stop_unconfirmed",
            "deployment_recovery_incompatible", "deployment_recovery_unconfirmed", "deployment_recovery_migration_unconfirmed",
            "deployment_approval_expired", "deployment_approval_credential_not_current", "deployment_policy_changed",
            "deployment_plan_expired", "deployment_plan_expired_or_changed", "deployment_plan_binding_invalid",
            "deployment_secret_reference_unavailable", "deployment_config_file_unavailable",
            "deployment_registry_source_invalid", "deployment_registry_credential_unavailable",
            "deployment_registry_credential_not_found", "deployment_database_restart_required",
            "deployment_target_capacity_exceeded",
            "delivery_secret_key_unconfigured", "delivery_secret_key_invalid", "delivery_secret_decryption_failed",
            "remote_bundle_permit_invalid",
            "deployment_step_unsupported", "deployment_resources_out_of_bounds",
            "remote_target_capacity_unavailable", "environment_execution_pending", "first_installation_not_empty",
            "controlled_verification_required", "verification_not_applicable", "project_integration_required",
            "project_integration_not_accepted",
            "remote_observation_stale", "target_observation_stale", "target_observation_missing", "target_state_unknown",
            "replan_required", "target_executor_reconciliation_pending", "deployment_entry_port_conflict",
            "release_invalid", "release_revoked", "release_validation_revoked", "release_validation_not_succeeded",
            "release_validation_missing", "source_acceptance_revoked", "source_acceptance_not_passed",
            "human_test_revoked", "human_test_not_passed", "release_verification_incomplete",
            "deployment_registry_credential_invalid", "registry_artifact_unverified", "artifact_route_replan_required",
            "resource_pool_not_registered", "resource_environment_or_unknown_occupancy_unverified",
            "remote_target_capacity_scope_exceeded", "remote_secret_file_permissions_invalid",
            "remote_secret_mount_ownership_unverified", "remote_bundle_scope_invalid",
            "database_prepare_failed", "database_credentials_unverified", "database_migration_version_mismatch",
            "maintenance_conflict",
            "backup_not_found", "backup_state_conflict", "backup_digest_mismatch",
            "backup_plan_expired_or_changed", "backup_state_changed", "backup_environment_busy",
            "restore_not_found", "restore_state_conflict",
            "restore_plan_expired_or_changed", "restore_state_changed", "restore_environment_busy",
            "remote_backup_not_found", "remote_restore_not_found",
            "restart_not_found", "restart_environment_busy", "restart_state_changed", "restart_plan_expired_or_changed",
        ),
        "reconnect": ("remote_channel_unavailable", "remote_artifact_store_unavailable"),
        "check_protocol": ("remote_tls_required",),
    }.items()
    for code in codes
}
CHANNEL_ERROR_ACTIONS = {
    **_HUB_ERROR_ACTIONS,
    "remote_connection_unavailable": "reconnect",
    "remote_archive_transfer_unknown": "reconnect",
    "remote_response_invalid": "check_protocol",
    "remote_response_too_large": "check_protocol",
    "remote_archive_bound_exceeded": "check_protocol",
    "remote_archive_incomplete": "check_protocol",
}


class RemoteChannelError(RemoteError):
    """A fixed diagnostic safe to surface at the executor's maintenance entry point."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code
        self.action = CHANNEL_ERROR_ACTIONS[code]


def _require_identity(response):
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise RemoteChannelError("remote_response_invalid")


def _response_data(response, *, limit: int = _JSON_LIMIT):
    _require_identity(response)
    data = bytearray()
    for chunk in response.iter_bytes():
        if len(data) + len(chunk) > limit:
            raise RemoteChannelError("remote_response_too_large")
        data.extend(chunk)
    return data


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _json_object(data):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise RemoteChannelError("remote_response_invalid") from None
    if not isinstance(value, dict):
        raise RemoteChannelError("remote_response_invalid")
    return value


def _reject_response(response):
    if 400 <= response.status_code < 600:
        value = _json_object(_response_data(response))
        code = value.get("code")
        if len(value) == 1 and isinstance(code, str) and code in _HUB_ERROR_ACTIONS:
            raise RemoteChannelError(code)
    raise RemoteChannelError("remote_response_invalid")


class _RetryableResponseError(Exception):
    """内部标记：瞬时网关错误或 remote_channel_unavailable，可按退避策略重试。"""

    def __init__(self, error: RemoteChannelError, response: httpx.Response):
        self.error = error
        self.response = response


def _should_retry_response(
    response: httpx.Response,
    error: RemoteChannelError,
    *,
    retry_on_ambiguous_io: bool = True,
) -> bool:
    allowed = _RETRY_TRANSIENT_STATUSES if retry_on_ambiguous_io else _RETRY_DEFINITE_UNSENT_STATUSES
    if response.status_code not in allowed:
        return False
    return error.code in {"remote_channel_unavailable", "remote_response_invalid"}


def _should_retry_error(error: httpx.HTTPError, *, retry_on_ambiguous_io: bool) -> bool:
    if isinstance(error, _RETRY_DEFINITE_UNSENT_ERRORS):
        return True
    return retry_on_ambiguous_io and isinstance(error, _RETRY_AMBIGUOUS_IO_ERRORS)


def _raise_for_status(response: httpx.Response, *, retry_on_ambiguous_io: bool = True) -> None:
    try:
        _reject_response(response)
    except RemoteChannelError as error:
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


def read_private(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        value = os.fstat(descriptor)
        if (not stat.S_ISREG(value.st_mode) or value.st_uid != os.getuid()
                or value.st_mode & 0o077 or value.st_size > 16384):
            raise RemoteError("remote_secret_file_permissions_invalid")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read(16385)
    finally:
        os.close(descriptor)


class Channel:
    def __init__(self, url, token_file, *, verify=True):
        parts = urlsplit(url)
        if (parts.username or parts.password or parts.query or parts.fragment or parts.path not in {"", "/"}
                or parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"})
                or verify is False):
            raise RemoteError("remote_authenticated_tls_required")
        self._token = SecretStr(read_private(token_file).decode("ascii").strip())
        self._url, self._verify, self._token_file = url.rstrip("/"), verify, str(token_file)
        self.client = httpx.Client(base_url=self._url, verify=verify, follow_redirects=False,
            trust_env=False, timeout=httpx.Timeout(30, read=60))

    def transfer_configuration(self):
        return {"url": self._url, "token_file": self._token_file,
            "verify": self._verify if isinstance(self._verify, bool) else str(self._verify)}

    def clone(self) -> "Channel":
        """为后台异步探针和采证线程创建独立的通道与 httpx 客户端，避免跨线程竞争。"""
        return Channel(self._url, self._token_file, verify=self._verify)

    def _headers(self):
        return {"Authorization": "Bearer " + self._token.get_secret_value(), "Accept-Encoding": "identity"}

    def post(self, action, body, schema=None, *, expected_receipt=None, response_limit: int = _JSON_LIMIT,
             retry_on_ambiguous_io: bool = False):
        url = "/remote/v1/" + action
        headers = self._headers()
        payload = body.model_dump(mode="json")
        attempts = max(1, _RETRY_MAX_ATTEMPTS)
        data = None
        for attempt in range(1, attempts + 1):
            try:
                with self.client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code != 200:
                        _raise_for_status(response, retry_on_ambiguous_io=retry_on_ambiguous_io)
                    data = _response_data(response, limit=response_limit)
                break
            except _RetryableResponseError as retryable:
                if attempt >= attempts:
                    raise retryable.error from None
                delay = _retry_delay(attempt, retryable.response)
            except httpx.HTTPError as error:
                if not _should_retry_error(error, retry_on_ambiguous_io=retry_on_ambiguous_io) or attempt >= attempts:
                    raise RemoteChannelError("remote_connection_unavailable") from None
                delay = _retry_delay(attempt)
            time.sleep(delay)
        if schema is None:
            if _json_object(data) != expected_receipt:
                raise RemoteChannelError("remote_response_invalid")
            return None
        try:
            return schema.model_validate_json(data)
        except ValidationError:
            raise RemoteChannelError("remote_response_invalid") from None

    def sample(self, hello):
        return self.post("sample", hello, RemoteTimeSample, retry_on_ambiguous_io=True)

    def poll(self, executor, generation):
        result = self.post("poll", RemotePoll(executor_instance=executor, generation=generation),
            RemotePollResult, retry_on_ambiguous_io=True)
        if result.kind == "idle":
            if result.status == "idle" and result.code == "no_pending_plan":
                return result
            raise RemoteChannelError("remote_response_invalid")
        if result.kind == "waiting_authorization":
            if result.status == "waiting_authorization" and _HUB_ERROR_ACTIONS.get(result.code) == "reconcile_original":
                return result
            raise RemoteChannelError("remote_response_invalid")
        if result.kind == "deployment":
            if (
                result.status == "ready"
                and result.deployment is not None
                and result.code in {"original_operation", "reconcile_original", "stop_requested"}
            ):
                return result
            raise RemoteChannelError("remote_response_invalid")
        if result.kind == "restart":
            if result.status == "ready" and result.restart is not None and result.code == "restart_service":
                return result
            raise RemoteChannelError("remote_response_invalid")
        if result.kind == "backup":
            if result.status == "ready" and result.backup is not None and result.code == "backup_environment":
                return result
            raise RemoteChannelError("remote_response_invalid")
        if result.kind == "restore":
            if result.status == "ready" and result.restore is not None and result.code == "restore_environment":
                return result
            raise RemoteChannelError("remote_response_invalid")
        raise RemoteChannelError("remote_response_invalid")

    def bindings(self, executor, generation):
        return self.post("bindings", RemotePoll(executor_instance=executor, generation=generation),
            RemoteBindings, retry_on_ambiguous_io=True)

    def operation_status(
        self,
        operation_id: str,
        request: RemoteOperationStatusRequest,
    ) -> RemoteOperationStatus:
        return self.post(
            f"operations/{operation_id}/status",
            request,
            RemoteOperationStatus,
            retry_on_ambiguous_io=True,
        )

    def permit(self, request):
        # 签发部署许可会预留容量、受单步 64 次上限限制且返回短时效许可，读超时不盲目重放。
        return self.post("permits", request, RemotePermit, retry_on_ambiguous_io=False)

    def bundle_inputs(
        self,
        operation_id,
        permit_id,
        executor_instance,
        generation,
        *,
        services: tuple[str, ...] | None = None,
    ):
        return self.post(
            f"operations/{operation_id}/bundle-inputs",
            RemoteBundleInputsRequest(
                permit_id=permit_id,
                executor_instance=executor_instance,
                generation=generation,
                services=tuple(services) if services is not None else None,
            ),
            RemoteBundleInputs,
            response_limit=_BUNDLE_JSON_LIMIT,
            retry_on_ambiguous_io=True,
        )

    def restart_permit(self, request):
        # 重启许可签发后状态立即从 approved 转为 issued 且无重放返回，读超时禁止重放。
        return self.post("restarts/permits", request, RestartPermit, retry_on_ambiguous_io=False)

    def restart_result(self, result):
        return self.post("restarts/results", result,
            expected_receipt={"digest": delivery_digest(result), "status": result.status},
            retry_on_ambiguous_io=True)

    def backup_permit(self, request: BackupPermitRequest) -> BackupPermit:
        # 备份在线许可签发会推进状态并绑定短时效窗口，读超时禁止盲目重放。
        return self.post("backups/permits", request, BackupPermit, retry_on_ambiguous_io=False)

    def restore_permit(self, request: RestorePermitRequest) -> RestorePermit:
        # 恢复在线许可签发会推进状态并绑定短时效窗口，读超时禁止盲目重放。
        return self.post("restores/permits", request, RestorePermit, retry_on_ambiguous_io=False)

    def report_backup(self, result: RemoteBackupResult):
        return self.post("backups/results", result,
            expected_receipt={"digest": delivery_digest(result), "status": result.status},
            retry_on_ambiguous_io=True)

    def report_restore(self, result: RemoteRestoreResult):
        return self.post("restores/results", result,
            expected_receipt={"digest": delivery_digest(result), "status": result.status},
            retry_on_ambiguous_io=True)

    def report_probes(self, request: RemoteProbeReportRequest) -> RemoteProbeReportAck:
        return self.post("probes/reports", request, RemoteProbeReportAck, retry_on_ambiguous_io=True)

    def report_evidence(self, request: RemoteEvidenceReportRequest) -> RemoteEvidenceReportAck:
        return self.post("evidence", request, RemoteEvidenceReportAck, retry_on_ambiguous_io=True)

    def report(self, result):
        return self.post("results", result,
            expected_receipt={"digest": delivery_digest(result), "status": result.status},
            retry_on_ambiguous_io=True)

    def closeout(self, receipt):
        return self.post("closeouts", receipt,
            expected_receipt={"digest": delivery_digest(receipt), "status": "received"},
            retry_on_ambiguous_io=True)

    def stop_request(self, operation_id, plan_digest):
        query = RemoteStopQuery(operation_id=operation_id, plan_digest=plan_digest)
        result = self.post("stop-requests", query, RemotePollResult, retry_on_ambiguous_io=True)
        if result.kind == "idle" and result.code == "no_pending_plan":
            return None
        if (result.kind != "deployment" or result.status != "ready" or result.code != "stop_requested"
                or result.deployment is None or result.deployment.operation_id != operation_id
                or result.deployment.plan_digest != plan_digest):
            raise RemoteChannelError("remote_response_invalid")
        return result

    def stop(self, receipt):
        return self.post("stops", receipt, expected_receipt={"digest": delivery_digest(receipt), "status": "received"},
            retry_on_ambiguous_io=True)

    def emergency_report(self, report):
        return self.post("emergency/reports", report,
            expected_receipt={"digest": delivery_digest(report), "status": "received"},
            retry_on_ambiguous_io=True)

    def emergency_decision(self, maintenance_id):
        return self.post("emergency/decision", EmergencyDecisionQuery(maintenance_id=maintenance_id),
            EmergencyDecision, retry_on_ambiguous_io=True)

    def emergency_receipt(self, receipt):
        return self.post("emergency/receipts", receipt,
            expected_receipt={"digest": delivery_digest(receipt), "status": "received"},
            retry_on_ambiguous_io=True)

    def observe(self, observation, *, probes=(), evidence=()):
        return self.post(
            "observations",
            RemoteObservationRequest(observation=observation, probes=tuple(probes), evidence=tuple(evidence)),
            expected_receipt={"digest": delivery_digest(observation)},
            retry_on_ambiguous_io=True,
        )

    def download(self, operation, artifact, output, *, resume_offset, work_deadline):
        headers = self._headers()
        if resume_offset:
            headers["Range"] = f"bytes={resume_offset}-"
        attempts = max(1, _RETRY_MAX_ATTEMPTS)
        for attempt in range(1, attempts + 1):
            remaining = work_deadline - time.monotonic()
            if remaining <= 0:
                raise RemoteError("remote_archive_deadline_exceeded")
            count = resume_offset
            try:
                with self.client.stream("GET", f"/remote/v1/artifacts/{operation}/{artifact.storage_id}",
                        headers=headers, timeout=httpx.Timeout(min(30, remaining), read=min(60, remaining))) as response:
                    if resume_offset and response.status_code == 206:
                        _require_identity(response)
                        content_range = response.headers.get("content-range")
                        if content_range != f"bytes {resume_offset}-{artifact.archive_bytes - 1}/{artifact.archive_bytes}":
                            raise RemoteChannelError("remote_response_invalid")
                    elif response.status_code == 200:
                        _require_identity(response)
                        if response.headers.get("content-range") is not None:
                            raise RemoteChannelError("remote_response_invalid")
                        count = 0
                    else:
                        _raise_for_status(response, retry_on_ambiguous_io=True)
                    length = response.headers.get("content-length")
                    if length is not None and length != str(artifact.archive_bytes - count):
                        raise RemoteChannelError("remote_response_invalid")
                    if resume_offset and count == 0:
                        # A server may ignore Range; a 200 always describes the complete body.
                        output.seek(0)
                        output.truncate()
                    for block in response.iter_raw():
                        if time.monotonic() >= work_deadline:
                            raise RemoteError("remote_archive_deadline_exceeded")
                        count += len(block)
                        if count > artifact.archive_bytes:
                            raise RemoteChannelError("remote_archive_bound_exceeded")
                        output.write(block)
                if count != artifact.archive_bytes:
                    raise RemoteChannelError("remote_archive_incomplete")
                return
            except _RetryableResponseError as retryable:
                if attempt >= attempts:
                    raise retryable.error from None
                delay = _retry_delay(attempt, retryable.response)
                if time.monotonic() + delay >= work_deadline:
                    raise RemoteError("remote_archive_deadline_exceeded") from None
                time.sleep(delay)
            except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ProxyError):
                raise RemoteChannelError("remote_archive_transfer_unknown") from None

    def close(self):
        self.client.close()
