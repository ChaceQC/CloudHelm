"""基于 contextvars 的当前 HTTP 请求命令与影响域追踪容器（仅依赖标准库）。"""

from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
import re
import threading

_SAFE_HEADER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,160}$")


@dataclass(slots=True)
class _TraceBucket:
    command_id: str | None = None
    affected_domains: set[str] = field(default_factory=set)
    affected_binding_ids: set[str] = field(default_factory=set)


class _RequestTraceState:
    """跨 run_in_threadpool 共享的可变追踪状态，并支持按事务提交或回滚隔离。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._committed = _TraceBucket()
        self._frames: dict[int, list[_TraceBucket]] = {}

    def _active_bucket(self) -> _TraceBucket:
        tid = threading.get_ident()
        stack = self._frames.get(tid)
        if stack:
            return stack[-1]
        return self._committed

    def begin_transaction(self) -> int:
        tid = threading.get_ident()
        with self._lock:
            stack = self._frames.setdefault(tid, [])
            stack.append(_TraceBucket())
            return len(stack)

    def commit_transaction(self, expected_depth: int) -> None:
        tid = threading.get_ident()
        with self._lock:
            stack = self._frames.get(tid)
            if not stack or len(stack) < expected_depth:
                return
            frame = stack.pop()
            if not stack:
                self._frames.pop(tid, None)
            target = stack[-1] if stack else self._committed
            if frame.command_id is not None:
                target.command_id = frame.command_id
            target.affected_domains.update(frame.affected_domains)
            target.affected_binding_ids.update(frame.affected_binding_ids)

    def rollback_transaction(self, expected_depth: int) -> None:
        tid = threading.get_ident()
        with self._lock:
            stack = self._frames.get(tid)
            if not stack or len(stack) < expected_depth:
                return
            stack.pop()
            if not stack:
                self._frames.pop(tid, None)

    def record_command_id(self, command_id: str | None) -> None:
        if not isinstance(command_id, str) or not _SAFE_HEADER_TOKEN_RE.fullmatch(command_id):
            return
        with self._lock:
            self._active_bucket().command_id = command_id

    def record_affected(
        self,
        domains: Iterable[str],
        binding_ids: Iterable[str] = (),
    ) -> None:
        clean_domains = [
            item for item in domains
            if isinstance(item, str) and _SAFE_HEADER_TOKEN_RE.fullmatch(item)
        ]
        clean_bindings = [
            item for item in binding_ids
            if isinstance(item, str) and _SAFE_HEADER_TOKEN_RE.fullmatch(item)
        ]
        if not clean_domains and not clean_bindings:
            return
        with self._lock:
            bucket = self._active_bucket()
            bucket.affected_domains.update(clean_domains)
            bucket.affected_binding_ids.update(clean_bindings)

    def snapshot(self) -> RequestTraceSnapshot:
        with self._lock:
            return RequestTraceSnapshot(
                command_id=self._committed.command_id,
                affected_domains=tuple(sorted(self._committed.affected_domains)),
                affected_binding_ids=tuple(sorted(self._committed.affected_binding_ids)),
            )


@dataclass(frozen=True, slots=True)
class RequestTraceSnapshot:
    command_id: str | None = None
    affected_domains: tuple[str, ...] = ()
    affected_binding_ids: tuple[str, ...] = ()


_CURRENT_TRACE: ContextVar[_RequestTraceState | None] = ContextVar("cloudhelm_request_trace", default=None)


def reset_request_trace() -> Token[_RequestTraceState | None]:
    """在 HTTP 请求入口创建全新的可变追踪状态，供主协程与线程池共享。"""
    return _CURRENT_TRACE.set(_RequestTraceState())


def restore_request_trace(token: Token[_RequestTraceState | None]) -> None:
    """在 HTTP 请求结束时还原外层上下文。"""
    _CURRENT_TRACE.reset(token)


def begin_transaction_trace() -> int | None:
    state = _CURRENT_TRACE.get()
    if state is None:
        return None
    return state.begin_transaction()


def commit_transaction_trace(depth: int | None) -> None:
    if depth is None:
        return
    state = _CURRENT_TRACE.get()
    if state is not None:
        state.commit_transaction(depth)


def rollback_transaction_trace(depth: int | None) -> None:
    if depth is None:
        return
    state = _CURRENT_TRACE.get()
    if state is not None:
        state.rollback_transaction(depth)


def record_command_id(command_id: str | None) -> None:
    """记录本次 HTTP 请求持久化或重放命中的命令编号。"""
    state = _CURRENT_TRACE.get()
    if state is not None:
        state.record_command_id(command_id)


def record_affected(
    domains: Iterable[str],
    binding_ids: Iterable[str] = (),
) -> None:
    """记录本次 HTTP 请求触发的受影响同步域与环境绑定 ID。"""
    state = _CURRENT_TRACE.get()
    if state is not None:
        state.record_affected(domains, binding_ids)


def snapshot_request_trace() -> RequestTraceSnapshot:
    """读取当前请求已提交的追踪快照。"""
    state = _CURRENT_TRACE.get()
    if state is None:
        return RequestTraceSnapshot()
    return state.snapshot()
