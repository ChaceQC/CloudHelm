"""通用验收阶段收集器：执行命令验收与 HTTP 接口验收并汇总检查结果。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import re
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import rfc8785

from modules.agent_runtime.source_context import safe_context_text
from packages.contracts.integration.verification import VerificationCheckResult
from packages.contracts.projects.descriptor import ProjectCommandSpec, ProjectHttpCheck

if TYPE_CHECKING:
    from modules.integration.verification import VerificationSpec

_MAX_LOG_TAIL = 4096
_MAX_SUMMARY = 1024
_MAX_HTTP_BODY_BYTES = 2 * 1024 * 1024
_DEFAULT_HTTP_TIMEOUT = 15.0
_BRACKET_INDEX_RE = re.compile(r"\[([0-9]+)\]")


@dataclass(frozen=True, slots=True)
class CollectedPhase:
    phase: str
    spec: VerificationSpec
    passed_check_ids: tuple[str, ...]
    failed_check_ids: tuple[str, ...]
    checks: tuple[VerificationCheckResult, ...]
    integrity_errors: tuple[str, ...]
    exit_code: int | None
    output_digest: str
    observed_at: datetime
    failure_detail: str | None = None
    stdout_tail: str | None = None
    stderr_tail: str | None = None

    @property
    def assets(self) -> VerificationSpec:
        return self.spec


def _sanitize_tail(raw: bytes | str | None, *, limit: int = _MAX_LOG_TAIL) -> str | None:
    if raw is None:
        return None
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    cleaned = safe_context_text(text).replace("\x00", "")
    if not cleaned.strip():
        return None
    if len(cleaned) <= limit:
        return cleaned
    marker = "[...截断]\n"
    keep = max(1, limit - len(marker))
    return marker + cleaned[-keep:]


def _sanitize_summary(text: str, *, limit: int = _MAX_SUMMARY) -> str:
    cleaned = safe_context_text(text).replace("\x00", "").strip()
    if not cleaned:
        return "验收检查已完成。"
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _combine_tails(items: list[tuple[str, str | None]], *, limit: int = _MAX_LOG_TAIL) -> str | None:
    parts = [f"[{check_id}]\n{content}" for check_id, content in items if content]
    if not parts:
        return None
    joined = "\n\n".join(parts)
    if len(joined) <= limit:
        return joined
    marker = "[...截断]\n"
    keep = max(1, limit - len(marker))
    return marker + joined[-keep:]


def _checks_digest(checks: tuple[VerificationCheckResult, ...]) -> str:
    payload = [item.model_dump(mode="json") for item in checks]
    return "sha256:" + hashlib.sha256(rfc8785.dumps(payload)).hexdigest()


def _extract_json_path(data: Any, raw_path: str) -> tuple[bool, Any]:
    """按点分隔路径和数组下标（如 items.0.id 或 $.items[0].id）取值。"""
    normalized = raw_path.strip()
    if normalized.startswith("$."):
        normalized = normalized[2:]
    elif normalized.startswith("$"):
        normalized = normalized[1:]
    normalized = _BRACKET_INDEX_RE.sub(r".\1", normalized).strip(".")
    if not normalized:
        return True, data
    current = data
    for segment in normalized.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return False, None
            current = current[segment]
        elif isinstance(current, list):
            if not segment.isdigit():
                return False, None
            index = int(segment)
            if index < 0 or index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


def _json_value_equals(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    return actual == expected


def _runtime_targets(instance) -> dict[str, dict[str, Any]]:
    ready = getattr(instance, "ready", None)
    if isinstance(ready, dict) and isinstance(ready.get("targets"), dict):
        return ready["targets"]
    return {}


def _resolve_http_target(
    check: ProjectHttpCheck, targets: dict[str, dict[str, Any]], base_url: str | None,
) -> tuple[str, str, int, str] | None:
    if check.service is not None:
        target = targets.get(check.service)
        if not target or not target.get("ipv4") or not target.get("port"):
            return None
        return "http", str(target["ipv4"]), int(target["port"]), check.path

    if check.url is not None:
        parsed = urlsplit(check.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        default_port = 443 if parsed.scheme == "https" else 80
        port = parsed.port or default_port
        # 若 URL 主机名就是候选栈内的服务名，映射到该容器内网 IP。
        if host in targets and targets[host].get("ipv4"):
            mapped = targets[host]
            host = str(mapped["ipv4"])
            if parsed.port is None and mapped.get("port"):
                port = int(mapped["port"])
        base_path = parsed.path.rstrip("/")
        req_path = f"{base_path}{check.path}" if base_path else check.path
        if parsed.query:
            req_path = f"{req_path}?{parsed.query}"
        return parsed.scheme, host, port, req_path

    if targets:
        first = next(iter(targets.values()))
        if first.get("ipv4") and first.get("port"):
            return "http", str(first["ipv4"]), int(first["port"]), check.path

    if base_url:
        parsed = urlsplit(base_url)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            default_port = 443 if parsed.scheme == "https" else 80
            return parsed.scheme, parsed.hostname, parsed.port or default_port, check.path
    return None


def _run_command_check(
    spec: ProjectCommandSpec, instance, remaining_seconds: float,
) -> VerificationCheckResult:
    if instance is None:
        return VerificationCheckResult(
            check_id=spec.id, kind="command", status="error",
            summary=_sanitize_summary(f"命令 {spec.id} 缺少候选运行实例，无法执行。"),
        )
    effective_timeout = max(1, int(min(spec.timeout_seconds, remaining_seconds)))
    started = monotonic()
    try:
        if spec.service is not None:
            outcome = instance.exec_in_service(
                spec.service, spec.command, spec.working_dir, effective_timeout,
            )
        else:
            outcome = instance.run_ephemeral_command(
                spec.command, spec.working_dir, effective_timeout,
            )
    except Exception as error:
        duration_ms = max(0, int((monotonic() - started) * 1000))
        code = getattr(error, "code", None) or type(error).__name__
        return VerificationCheckResult(
            check_id=spec.id, kind="command", status="error", duration_ms=duration_ms,
            summary=_sanitize_summary(f"命令 {spec.id} 执行异常（{code}）。"),
            stderr_tail=_sanitize_tail(str(error)),
        )

    duration_ms = int(outcome.get("duration_ms", max(0, int((monotonic() - started) * 1000))))
    stdout_tail = _sanitize_tail(outcome.get("stdout"))
    stderr_tail = _sanitize_tail(outcome.get("stderr"))
    if outcome.get("timed_out"):
        return VerificationCheckResult(
            check_id=spec.id, kind="command", status="error",
            exit_code=None, duration_ms=duration_ms,
            summary=_sanitize_summary(f"命令 {spec.id} 执行超时（上限 {effective_timeout} 秒）。"),
            stdout_tail=stdout_tail, stderr_tail=stderr_tail,
        )
    exit_code = outcome.get("returncode")
    if exit_code == 0:
        return VerificationCheckResult(
            check_id=spec.id, kind="command", status="passed",
            exit_code=0, duration_ms=duration_ms,
            summary=_sanitize_summary(f"命令 {spec.id} 执行通过（耗时 {duration_ms} ms）。"),
            stdout_tail=stdout_tail, stderr_tail=stderr_tail,
        )
    detail = f"命令 {spec.id} 执行失败，退出码 {exit_code}（耗时 {duration_ms} ms）。"
    if outcome.get("error"):
        detail = f"{detail} {outcome['error']}"
    return VerificationCheckResult(
        check_id=spec.id, kind="command", status="failed",
        exit_code=exit_code, duration_ms=duration_ms,
        summary=_sanitize_summary(detail),
        stdout_tail=stdout_tail, stderr_tail=stderr_tail,
    )


def _run_http_check(
    check: ProjectHttpCheck, targets: dict[str, dict[str, Any]],
    base_url: str | None, remaining_seconds: float,
) -> VerificationCheckResult:
    resolved = _resolve_http_target(check, targets, base_url)
    if resolved is None:
        target_label = f"服务 {check.service}" if check.service else (check.url or "默认入口")
        return VerificationCheckResult(
            check_id=check.id, kind="http", status="error",
            summary=_sanitize_summary(f"HTTP 检查 {check.id} 无法解析目标地址（{target_label}）。"),
        )
    scheme, host, port, req_path = resolved
    timeout = max(1.0, min(_DEFAULT_HTTP_TIMEOUT, remaining_seconds))
    started = monotonic()
    connection = (
        HTTPSConnection(host, port, timeout=timeout)
        if scheme == "https"
        else HTTPConnection(host, port, timeout=timeout)
    )
    try:
        connection.request(check.method, req_path, headers=dict(check.headers))
        response = connection.getresponse()
        status_code = response.status
        raw_body = response.read(_MAX_HTTP_BODY_BYTES + 1)
    except (HTTPException, OSError, TimeoutError) as error:
        duration_ms = max(0, int((monotonic() - started) * 1000))
        return VerificationCheckResult(
            check_id=check.id, kind="http", status="error", duration_ms=duration_ms,
            summary=_sanitize_summary(f"HTTP 检查 {check.id} 请求失败：{type(error).__name__}。"),
            stderr_tail=_sanitize_tail(f"{check.method} {scheme}://{host}:{port}{req_path}: {error}"),
        )
    finally:
        connection.close()

    duration_ms = max(0, int((monotonic() - started) * 1000))
    truncated_body = len(raw_body) > _MAX_HTTP_BODY_BYTES
    body_bytes = raw_body[:_MAX_HTTP_BODY_BYTES]
    body_text = body_bytes.decode("utf-8", errors="replace")
    stdout_tail = _sanitize_tail(body_text)
    failures: list[str] = []

    if status_code not in check.expected_statuses:
        expected_text = "/".join(str(code) for code in check.expected_statuses)
        failures.append(f"状态码 {status_code} 不在预期范围 [{expected_text}]")
    if check.body_contains is not None and check.body_contains not in body_text:
        failures.append(f"响应体缺少预期内容 {check.body_contains!r}")
    if check.json_path is not None:
        if truncated_body:
            failures.append("响应体超过 2 MiB 上限，无法解析 JSON")
        else:
            try:
                parsed_json = json.loads(body_text)
            except ValueError:
                failures.append("响应体不是合法 JSON")
            else:
                found, value = _extract_json_path(parsed_json, check.json_path)
                if not found:
                    failures.append(f"JSON 路径 {check.json_path} 不存在")
                elif check.json_equals is not None and not _json_value_equals(value, check.json_equals):
                    failures.append(
                        f"JSON 路径 {check.json_path} 实际值为 {value!r}，预期为 {check.json_equals!r}"
                    )

    if failures:
        reason = "；".join(failures)
        return VerificationCheckResult(
            check_id=check.id, kind="http", status="failed",
            http_status=status_code, duration_ms=duration_ms,
            summary=_sanitize_summary(f"HTTP 检查 {check.id} 未通过：{reason}。"),
            stdout_tail=stdout_tail, stderr_tail=_sanitize_tail(reason),
        )
    return VerificationCheckResult(
        check_id=check.id, kind="http", status="passed",
        http_status=status_code, duration_ms=duration_ms,
        summary=_sanitize_summary(
            f"HTTP 检查 {check.id} 通过（{check.method} {req_path} -> {status_code}，耗时 {duration_ms} ms）。"
        ),
        stdout_tail=stdout_tail,
    )


def _finalize_phase(
    phase: str, spec: VerificationSpec, checks: list[VerificationCheckResult], errors: list[str],
) -> CollectedPhase:
    check_tuple = tuple(checks)
    passed = tuple(item.check_id for item in check_tuple if item.status == "passed")
    failed = tuple(item.check_id for item in check_tuple if item.status in {"failed", "error"})
    first_failure = next((item for item in check_tuple if item.status in {"failed", "error"}), None)
    failure_detail = (
        _sanitize_summary(f"{first_failure.check_id}: {first_failure.summary}")
        if first_failure is not None else None
    )
    stdout_tail = _combine_tails([(item.check_id, item.stdout_tail) for item in check_tuple])
    stderr_tail = _combine_tails([(item.check_id, item.stderr_tail) for item in check_tuple])
    if errors and not failed:
        exit_code: int | None = None
    elif failed:
        first_nonzero = next((item.exit_code for item in check_tuple if item.exit_code not in (0, None)), None)
        exit_code = first_nonzero if first_nonzero is not None else 1
    else:
        exit_code = 0
    return CollectedPhase(
        phase=phase,
        spec=spec,
        passed_check_ids=passed,
        failed_check_ids=failed,
        checks=check_tuple,
        integrity_errors=tuple(dict.fromkeys(errors)),
        exit_code=exit_code,
        output_digest=_checks_digest(check_tuple),
        observed_at=datetime.now(UTC),
        failure_detail=failure_detail,
        stdout_tail=stdout_tail,
        stderr_tail=stderr_tail,
    )


def collect_candidate_phase(
    spec: VerificationSpec, *, phase: str, base_url: str | None = None,
    timeout_seconds: float = 300, instance=None,
) -> CollectedPhase:
    """按通用验收规格执行单个阶段（commands 或 http_checks）并返回结构化结果。"""
    if phase not in spec.phases:
        raise ValueError("verification_phase_invalid")
    deadline = monotonic() + max(1.0, float(timeout_seconds))
    checks: list[VerificationCheckResult] = []
    errors: list[str] = []

    if phase == "commands":
        for cmd in spec.acceptance.commands:
            remaining = deadline - monotonic()
            if remaining <= 0:
                errors.append("verification_execution_timeout")
                checks.append(VerificationCheckResult(
                    check_id=cmd.id, kind="command", status="error",
                    summary=_sanitize_summary(f"阶段总耗时已达上限，命令 {cmd.id} 未能启动。"),
                ))
                continue
            checks.append(_run_command_check(cmd, instance, remaining))
        return _finalize_phase(phase, spec, checks, errors)

    if phase == "http_checks":
        targets = _runtime_targets(instance)
        for chk in spec.acceptance.http_checks:
            remaining = deadline - monotonic()
            if remaining <= 0:
                errors.append("verification_execution_timeout")
                checks.append(VerificationCheckResult(
                    check_id=chk.id, kind="http", status="error",
                    summary=_sanitize_summary(f"阶段总耗时已达上限，HTTP 检查 {chk.id} 未能执行。"),
                ))
                continue
            checks.append(_run_http_check(chk, targets, base_url, remaining))
        return _finalize_phase(phase, spec, checks, errors)

    raise ValueError("verification_phase_invalid")
