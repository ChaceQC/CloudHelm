"""访问 GitHub / GitHub Enterprise Actions REST API。触发前由 Hub 保存唯一关联编号并检查授权。"""

import asyncio
from datetime import UTC, datetime, timedelta
import os
import re
import stat
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, SecretStr

from packages.contracts.integration.actions import (
    API_VERSION,
    ActionsResult,
    ActionsRunId,
    ActionsTarget,
    CorrelationId,
    LOOKUP_INTERVAL_SECONDS,
    MAX_LOOKUPS,
    MAX_RUNS,
    REQUEST_TIMEOUT_SECONDS,
    RunConclusion,
    RunStatus,
)

_MAX_BYTES = 2 * 1024 * 1024
_WINDOW_BEFORE = timedelta(seconds=60)
_WINDOW_AFTER = timedelta(minutes=15)


class _Repository(BaseModel):
    full_name: str


class _Run(BaseModel):
    id: ActionsRunId
    repository: _Repository
    head_repository: _Repository
    workflow_id: int
    head_sha: str
    event: str
    display_title: str
    status: RunStatus
    conclusion: RunConclusion | None
    created_at: str | None = None

    def belongs_to(self, target: ActionsTarget) -> bool:
        return (self.repository.full_name.lower() == self.head_repository.full_name.lower()
                == target.repository.lower() and self.workflow_id == target.workflow_id
                and self.head_sha == target.commit)


class _Page(BaseModel):
    total_count: int = Field(ge=0)
    workflow_runs: list[_Run] = Field(max_length=MAX_RUNS)


class _Object(BaseModel):
    type: str
    sha: str


class _Ref(BaseModel):
    ref: str
    object: _Object


class _AnnotatedTag(BaseModel):
    sha: str
    object: _Object


def _token(variable: str) -> SecretStr | None:
    path = os.environ.get(variable)
    if not path or not os.path.isabs(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 4096
                    or info.st_uid != os.geteuid() or info.st_nlink != 1):
                return None
            value = stream.read(4097).strip()
    except OSError:
        return None
    if re.fullmatch(rb"[!-~]{1,4096}", value):
        return SecretStr(value.decode("ascii"))
    return None


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def _within_window(run: _Run, dispatched_at: datetime | None) -> bool:
    if dispatched_at is None or run.created_at is None:
        return True
    created = _parse_utc(run.created_at)
    if created is None:
        return False
    anchor = dispatched_at.astimezone(UTC) if dispatched_at.tzinfo else dispatched_at.replace(tzinfo=UTC)
    return anchor - _WINDOW_BEFORE <= created <= anchor + _WINDOW_AFTER


def _matches_correlation(run: _Run, target: ActionsTarget, correlation_id: str, dispatched_at: datetime | None) -> bool:
    if run.event != "workflow_dispatch" or not run.belongs_to(target):
        return False
    if target.title_prefix:
        return (
            run.display_title == f"{target.title_prefix}{correlation_id}"
            or correlation_id in run.display_title
        )
    return _within_window(run, dispatched_at)


async def _get(client, path, model, *, params=None):
    try:
        async with (
            asyncio.timeout(REQUEST_TIMEOUT_SECONDS),
            client.stream("GET", path, params=params) as response,
        ):
            if response.status_code != 200:
                return None
            body = bytearray()
            async for block in response.aiter_bytes():
                if len(body) + len(block) > _MAX_BYTES:
                    return None
                body.extend(block)
            return model.model_validate_json(body, strict=True)
    except (OSError, httpx.HTTPError, ValueError):
        return None


async def _resolve_dispatch_ref(client, target: ActionsTarget) -> tuple[str | None, ActionsResult | None]:
    if target.ref is None:
        lookup = f"tags/cloudhelm-{target.commit}"
        ref_obj = await _get(client, f"git/ref/{lookup}", _Ref)
        if ref_obj is None:
            return None, ActionsResult(state="rejected", reason="tag_unavailable")
        if ref_obj.ref != f"refs/{lookup}" or ref_obj.object.type != "commit" or ref_obj.object.sha != target.commit:
            return None, ActionsResult(state="rejected", reason="tag_mismatch")
        return ref_obj.ref, None

    raw_ref = target.ref
    if raw_ref.startswith("refs/"):
        full_ref = raw_ref
        lookup = raw_ref.removeprefix("refs/")
    elif raw_ref.startswith(("heads/", "tags/")):
        lookup = raw_ref
        full_ref = "refs/" + raw_ref
    else:
        lookup = "heads/" + raw_ref
        full_ref = "refs/heads/" + raw_ref

    ref_obj = await _get(client, f"git/ref/{quote(lookup, safe='/')}", _Ref)
    if ref_obj is None:
        return None, ActionsResult(state="rejected", reason="ref_unavailable")
    if ref_obj.ref != full_ref:
        return None, ActionsResult(state="rejected", reason="ref_mismatch")
    target_obj = ref_obj.object
    if target_obj.type == "tag":
        annotated = await _get(client, f"git/tags/{target_obj.sha}", _AnnotatedTag)
        if annotated is None:
            return None, ActionsResult(state="rejected", reason="ref_unavailable")
        target_obj = annotated.object
    if target_obj.type != "commit" or target_obj.sha != target.commit:
        return None, ActionsResult(state="rejected", reason="ref_mismatch")
    return ref_obj.ref, None


async def _read(client, target, run_id, correlation_id=None, dispatched_at=None):
    state = "manual_review" if correlation_id else "unverified"
    run = await _get(client, f"actions/runs/{run_id}", _Run)
    if run is None:
        return ActionsResult(state=state, reason="run_unavailable")
    if run.id != run_id or not run.belongs_to(target):
        return ActionsResult(state=state, reason="run_mismatch")
    if correlation_id and not _matches_correlation(run, target, correlation_id, dispatched_at):
        return ActionsResult(state=state, reason="run_mismatch")
    return ActionsResult(state="matched", reason="matched", run_id=run.id,
                         status=run.status, conclusion=run.conclusion)


async def _lookup(client, target, correlation_id, dispatched_at=None):
    params = dict(head_sha=target.commit, event="workflow_dispatch", per_page=MAX_RUNS)
    for attempt in range(MAX_LOOKUPS):
        if attempt:
            await asyncio.sleep(LOOKUP_INTERVAL_SECONDS)
        page = await _get(client, f"actions/workflows/{target.workflow_id}/runs", _Page, params=params)
        if page is None:
            return ActionsResult(state="manual_review", reason="lookup_failed")
        if page.total_count != len(page.workflow_runs):
            return ActionsResult(state="manual_review", reason="lookup_limit")
        runs = [
            run for run in page.workflow_runs
            if _matches_correlation(run, target, correlation_id, dispatched_at)
        ]
        if len(runs) > 1:
            return ActionsResult(state="manual_review", reason="multiple_runs")
        if runs:
            run = runs[0]
            if run.event != "workflow_dispatch" or not run.belongs_to(target):
                return ActionsResult(state="manual_review", reason="run_mismatch")
            return await _read(client, target, run.id, correlation_id, dispatched_at)
    return ActionsResult(state="manual_review", reason="missing_run")


async def _dispatch(client, target, correlation_id, dispatched_at=None):
    writer = _token("CLOUDHELM_ACTIONS_DISPATCH_TOKEN_FILE")
    if writer is None:
        return ActionsResult(state="rejected", reason="dispatch_credential")
    resolved_ref, error = await _resolve_dispatch_ref(client, target)
    if error is not None or resolved_ref is None:
        return error

    inputs = dict(target.inputs)
    if target.correlation_input:
        inputs[target.correlation_input] = correlation_id
    payload = {"ref": resolved_ref, "inputs": inputs} if inputs else {"ref": resolved_ref}
    anchor = dispatched_at or datetime.now(UTC)
    try:
        async with (
            asyncio.timeout(REQUEST_TIMEOUT_SECONDS),
            client.stream("POST", f"actions/workflows/{target.workflow_id}/dispatches", json=payload,
                          headers={"Authorization": f"Bearer {writer.get_secret_value()}"}) as response,
        ):
            if response.status_code in (400, 401, 403, 404, 422):
                return ActionsResult(state="rejected", reason="dispatch_refused")
    except (OSError, httpx.HTTPError):
        # 请求可能已送达；响应丢失与收到 204 一样，都只按原关联编号查证。
        pass
    return await _lookup(client, target, correlation_id, anchor)


async def _execute(target, action, transport, *args):
    reader = _token("CLOUDHELM_ACTIONS_READ_TOKEN_FILE")
    if reader is None:
        state = {_read: "unverified", _dispatch: "rejected", _lookup: "manual_review"}[action]
        return ActionsResult(state=state, reason="read_credential")
    headers = {
        "Authorization": f"Bearer {reader.get_secret_value()}",
        "X-GitHub-Api-Version": API_VERSION,
        "Accept": "application/vnd.github+json",
        "Accept-Encoding": "identity",
    }
    async with httpx.AsyncClient(
        base_url=f"{target.api_base_url}/repos/{target.repository}/", headers=headers,
        trust_env=False, follow_redirects=False, timeout=None, transport=transport,
    ) as client:
        return await action(client, target, *args)


def read_run(
    target: ActionsTarget,
    run_id: ActionsRunId,
    *,
    correlation_id: CorrelationId | None = None,
    dispatched_at: datetime | None = None,
    transport=None,
) -> ActionsResult:
    return asyncio.run(_execute(target, _read, transport, run_id, correlation_id, dispatched_at))


def dispatch(
    target: ActionsTarget,
    correlation_id: CorrelationId,
    *,
    dispatched_at: datetime | None = None,
    transport=None,
) -> ActionsResult:
    """仅供首次发起；Hub 必须先登记操作，恢复和重复请求都走 lookup_dispatch。"""
    return asyncio.run(_execute(target, _dispatch, transport, correlation_id, dispatched_at))


def lookup_dispatch(
    target: ActionsTarget,
    correlation_id: CorrelationId,
    *,
    dispatched_at: datetime | None = None,
    transport=None,
) -> ActionsResult:
    return asyncio.run(_execute(target, _lookup, transport, correlation_id, dispatched_at))
