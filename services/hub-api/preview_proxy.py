"""受控预览反向代理：无锁只读认证缓存、主动撤销强断、HTTP/SSE/WebSocket 转发与多入口路由。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import os
from urllib.parse import parse_qsl, quote, urlsplit

import httpx
from pydantic import SecretStr
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from modules.identity.errors import IdentityError
from modules.workspaces.operations import WorkspaceError
from modules.sandboxes.preview_timing import PreviewClock
from packages.contracts.sandboxes.preview_policy import CONNECTION_CLEANUP_MS, CONTROL_MAX_GAP_MS
from .preview_headers import (
    cookie_and_headers, normalize_http_scheme, origin, platform_headers, request_allowed,
    response_headers, set_cookie_header, values,
)
from .preview_page import api_debug_page
from .preview_transport import EXTENSION, PreviewConnection, PreviewTransport, clock_mark, observed_at


_DEFAULT_BODY_LIMIT = 32 * 1024 * 1024
_REDEEM_LIMIT = 4096
_STREAM_CHUNK_TIMEOUT = 60.0
_AUTH_CACHE_MAX_ITEMS = 4096
_FINISH = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
    '<title>CloudHelm · 预览</title></head><body><a href="/">进入应用预览</a>'
    '<p>如需人工测试，请在打开应用后返回任务页，刷新访问状态并确认开始。</p></body></html>'
).encode("utf-8")


class _Rejected(Exception):
    def __init__(self, status: int = 403):
        self.status = status


class _ClientDisconnected(Exception):
    pass


def _default_max_body_bytes() -> int:
    raw = os.environ.get("CLOUDHELM_PREVIEW_MAX_BODY_BYTES")
    if raw and raw.isdigit() and int(raw) > 0:
        return int(raw)
    return _DEFAULT_BODY_LIMIT


async def _call(method, *args, timeout: float = 2.0):
    return await asyncio.wait_for(asyncio.to_thread(method, *args), timeout=timeout)


async def _answer(scope, send, status: int, body: bytes = b"", headers=()):
    if scope["type"] == "websocket":
        code = 1008 if status in {400, 401, 403, 404} else 1011
        await send({"type": "websocket.close", "code": code})
        return
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            *platform_headers(finish=status == 200),
            (b"content-type", b"text/html; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            *headers,
        ],
    })
    await send({"type": "http.response.body", "body": body, "more_body": False})


def _validate_content_length(scope, limit: int) -> int | None:
    lengths = values(scope, b"content-length")
    if len(lengths) > 1 or any(not value.isdigit() or len(value) > 12 for value in lengths):
        raise _Rejected(400)
    if lengths:
        declared = int(lengths[0])
        if declared > limit:
            raise _Rejected(413)
        return declared
    return None


async def _read_bounded_body(scope, receive, limit: int) -> bytes:
    _validate_content_length(scope, limit)
    if values(scope, b"content-encoding") not in ([], [b"identity"]):
        raise _Rejected(415)
    deadline = asyncio.get_running_loop().time() + 10
    body = bytearray()
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise _Rejected(408)
        try:
            message = await asyncio.wait_for(receive(), timeout=remaining)
        except TimeoutError:
            raise _Rejected(408) from None
        if message["type"] != "http.request":
            raise _Rejected(400)
        body.extend(message.get("body", b""))
        if len(body) > limit:
            raise _Rejected(413)
        if not message.get("more_body", False):
            return bytes(body)


def _is_preview_host_candidate(descriptor, target: str) -> bool:
    if descriptor is None:
        return True
    matcher = getattr(descriptor, "matches_preview_origin", None)
    if callable(matcher):
        return bool(matcher(target))
    if target == getattr(descriptor, "management_origin", None):
        return False
    hostname = urlsplit(target).hostname or ""
    domain = getattr(descriptor, "preview_domain", "")
    return bool(domain) and hostname.endswith("." + domain)


def _allowed_host_values(target: str) -> set[bytes]:
    parsed = urlsplit(target)
    allowed = {parsed.netloc.encode("ascii")}
    if parsed.port is None and parsed.hostname:
        default_port = 443 if parsed.scheme == "https" else 80
        allowed.add(f"{parsed.hostname}:{default_port}".encode("ascii"))
    return allowed


def _select_upstream(environment, entry):
    for item in environment.upstreams:
        if item.service == entry.service and item.port == entry.port:
            return item
    for item in environment.upstreams:
        if item.service == entry.service:
            return item
    return None


def _auth_deadline(authenticated) -> datetime | None:
    candidates = []
    auth_exp = getattr(authenticated.authorization, "expires_at", None)
    env_exp = getattr(authenticated.environment, "expires_at", None)
    if isinstance(auth_exp, datetime):
        candidates.append(auth_exp)
    if isinstance(env_exp, datetime):
        candidates.append(env_exp)
    return min(candidates) if candidates else None


class PreviewProxy:
    """预览流量中间件：预览域名请求不会落入管理后台路由。"""

    def __init__(
        self,
        app,
        clock: PreviewClock | None = None,
        *,
        max_body_bytes: int | None = None,
        auth_cache_ttl: float = 2.0,
    ):
        self.app = app
        self.clock = clock if clock is not None else PreviewClock()
        self.max_body_bytes = max_body_bytes if max_body_bytes is not None else _default_max_body_bytes()
        max_ttl = max(0.1, (CONTROL_MAX_GAP_MS - 100) / 1000.0)
        self._auth_cache_ttl = max(0.0, min(float(auth_cache_ttl), max_ttl))
        self.start_lock = asyncio.Lock()
        self.access = None
        self.identity = None
        self.sealed = {}
        self.connections = {}
        self.transports = {}
        self.idle_transports: dict[str, set[PreviewTransport]] = {}
        self.closing_transports: dict[str, set[PreviewTransport]] = {}
        self.transport_owner = None
        self.closing = {}
        self.receipts = {}
        self.reported = set()
        self.monitor = None
        self.reporter = None
        self.control_at = None
        self.control_failure = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._upstream_client: httpx.AsyncClient | None = None
        self._auth_cache: dict[tuple[str, str], tuple[float, object]] = {}
        self._auth_keys_by_auth_id: dict[str, set[tuple[str, str]]] = {}
        self._auth_keys_by_env_id: dict[str, set[tuple[str, str]]] = {}
        self._auth_env: dict[str, str] = {}

    def _get_upstream_client(self) -> httpx.AsyncClient:
        # 预览上游全部是隔离网络内的明文 HTTP 容器；禁用默认系统 CA 扫描和上游连接池复用，
        # 避免每次请求阻塞事件循环 ~140ms，同时确保每条请求的上游 socket 随本请求独立关闭。
        if self._upstream_client is None or self._upstream_client.is_closed:
            self._upstream_client = httpx.AsyncClient(
                verify=False,
                timeout=httpx.Timeout(connect=5, read=None, write=30, pool=5),
                trust_env=False,
                follow_redirects=False,
                limits=httpx.Limits(max_keepalive_connections=0, max_connections=256),
            )
        return self._upstream_client

    def _upper_ms(self, start, end):
        if (start is None or end is None or start["epoch"] != end["epoch"]
                or end["epoch"] != self.clock.epoch):
            return None
        return self.clock.upper_ms(start["boottime_ns"], end["boottime_ns"])

    def _control_remaining_ms(self, now=None):
        """计算控制面新鲜度剩余时间；超限或时钟不可信时立刻触发熔断。"""
        if self.control_at is None or self.control_failure is not None:
            return None
        now = clock_mark(self.clock) if now is None else now
        age = self._upper_ms(self.control_at, now)
        if age is None or age >= CONTROL_MAX_GAP_MS:
            self._fail_control("clock_untrusted" if age is None else "control_gap", now)
            return None
        return CONTROL_MAX_GAP_MS - age

    def _clear_auth_cache(self) -> None:
        self._auth_cache.clear()
        self._auth_keys_by_auth_id.clear()
        self._auth_keys_by_env_id.clear()

    def _evict_cache_key(self, key: tuple[str, str]) -> str | None:
        entry = self._auth_cache.pop(key, None)
        env_id = key[0]
        env_keys = self._auth_keys_by_env_id.get(env_id)
        if env_keys is not None:
            env_keys.discard(key)
            if not env_keys:
                self._auth_keys_by_env_id.pop(env_id, None)
        if entry is None:
            return None
        auth_id = entry[1].authorization.binding.authorization_id
        auth_keys = self._auth_keys_by_auth_id.get(auth_id)
        if auth_keys is not None:
            auth_keys.discard(key)
            if not auth_keys:
                self._auth_keys_by_auth_id.pop(auth_id, None)
        return auth_id

    def _evict_authorization_cache(self, authorization_id: str) -> None:
        keys = tuple(self._auth_keys_by_auth_id.get(authorization_id, ()))
        for key in keys:
            self._evict_cache_key(key)

    def _evict_environment_cache(self, environment_id: str) -> set[str]:
        affected: set[str] = set()
        keys = tuple(self._auth_keys_by_env_id.get(environment_id, ()))
        for key in keys:
            auth_id = self._evict_cache_key(key)
            if auth_id is not None:
                affected.add(auth_id)
        return affected

    def _cache_put(self, key: tuple[str, str], authenticated) -> None:
        if self._auth_cache_ttl <= 0:
            return
        now_mono = asyncio.get_running_loop().time()
        ttl = self._auth_cache_ttl
        deadline = _auth_deadline(authenticated)
        if deadline is not None:
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                return
            ttl = min(ttl, remaining)
        if len(self._auth_cache) >= _AUTH_CACHE_MAX_ITEMS:
            expired = [k for k, (exp, _) in self._auth_cache.items() if exp <= now_mono]
            for k in expired:
                self._evict_cache_key(k)
            if len(self._auth_cache) >= _AUTH_CACHE_MAX_ITEMS:
                oldest = next(iter(self._auth_cache))
                self._evict_cache_key(oldest)
        auth_id = authenticated.authorization.binding.authorization_id
        env_id = key[0]
        self._auth_cache[key] = (now_mono + ttl, authenticated)
        self._auth_keys_by_auth_id.setdefault(auth_id, set()).add(key)
        self._auth_keys_by_env_id.setdefault(env_id, set()).add(key)
        self._auth_env[auth_id] = env_id

    def _cache_get(self, key: tuple[str, str], environment):
        entry = self._auth_cache.get(key)
        if entry is None:
            return None
        expires_mono, authenticated = entry
        now_mono = asyncio.get_running_loop().time()
        auth_id = authenticated.authorization.binding.authorization_id
        if now_mono >= expires_mono or auth_id in self.sealed:
            self._evict_cache_key(key)
            return None
        if getattr(authenticated.environment, "revision", None) != getattr(environment, "revision", None):
            self._evict_cache_key(key)
            return None
        deadline = _auth_deadline(authenticated)
        if deadline is not None and datetime.now(timezone.utc) >= deadline:
            self._evict_cache_key(key)
            return None
        return authenticated

    def _trigger_revocation_report(self) -> None:
        if self.access is None or self.identity is None:
            return
        if self.reporter is not None and not self.reporter.done():
            return

        async def _sync_and_report():
            try:
                pending = await _call(self.access.pending_revocations, self.identity, timeout=1.5)
            except Exception:
                return
            if pending:
                await self._report_pending(self.access, pending)

        try:
            self.reporter = asyncio.create_task(_sync_and_report())
        except RuntimeError:
            pass

    def _apply_invalidate_authorization(self, authorization_id: str) -> None:
        self._evict_authorization_cache(authorization_id)
        self._seal(authorization_id, ("authorization_closed", clock_mark(self.clock)))
        self._trigger_revocation_report()

    def _apply_invalidate_environment(self, environment_id: str) -> None:
        affected = self._evict_environment_cache(environment_id)
        for auth_id, env_id in list(self._auth_env.items()):
            if env_id == environment_id:
                affected.add(auth_id)
        observed = clock_mark(self.clock)
        for auth_id in affected:
            self._seal(auth_id, ("environment_closed", observed))
        self._trigger_revocation_report()

    def invalidate_authorization(self, authorization_id: str) -> None:
        """进程内主动撤销入口：立刻驱逐认证缓存并强制断开关联 HTTP/SSE/WebSocket 连接。"""
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._apply_invalidate_authorization(authorization_id)
            else:
                loop.call_soon_threadsafe(self._apply_invalidate_authorization, authorization_id)
        else:
            self._apply_invalidate_authorization(authorization_id)

    def invalidate_environment(self, environment_id: str) -> None:
        """进程内环境失效入口：立刻驱逐该环境全部认证缓存并强断所有关联连接。"""
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._apply_invalidate_environment(environment_id)
            else:
                loop.call_soon_threadsafe(self._apply_invalidate_environment, environment_id)
        else:
            self._apply_invalidate_environment(environment_id)

    async def _start(self, access):
        self._loop = asyncio.get_running_loop()
        async with self.start_lock:
            if self.access is access:
                return
            if access.proxy_identity is None or self.connections:
                raise _Rejected(503)
            pending = await _call(access.pending_revocations, access.proxy_identity)
            self.access, self.identity = access, access.proxy_identity
            self.sealed, self.closing, self.receipts, self.reported = {}, {}, {}, set()
            self._clear_auth_cache()
            self._auth_env.clear()
            self.control_at = self.control_failure = None
            self._apply_control(pending)
            self.monitor = asyncio.create_task(self._monitor(access))
            if pending:
                self.reporter = asyncio.create_task(self._report_pending(access, pending))

    def _apply_control(self, pending):
        # 必须完整应用本轮快照后才刷新控制面新鲜时间戳。
        observed = clock_mark(self.clock)
        self._control_remaining_ms(observed)
        for record in pending:
            auth_id = record.binding.authorization_id
            self._evict_authorization_cache(auth_id)
            self._seal(auth_id, ("authorization_closed", observed))
        now = clock_mark(self.clock)
        if self.control_at is not None and self.control_failure is None and not self._control_remaining_ms(now):
            now = clock_mark(self.clock)
        if now is None:
            self._fail_control("clock_untrusted", None)
        else:
            self.control_at, self.control_failure = now, None

    def _fail_control(self, reason, first_failure):
        self._clear_auth_cache()
        if self.control_failure is not None:
            return
        self.control_failure = (reason, first_failure)
        affected = set(self.connections) | set(self.idle_transports)
        if affected:
            denied = observed_at(self.clock)
            for authorization_id in list(affected):
                self._seal(authorization_id, self.control_failure, denied)

    def _track_transport(self, authorization_id: str, downstream: PreviewTransport) -> None:
        if downstream.closed.done():
            return
        bucket = self.idle_transports.setdefault(authorization_id, set())
        if downstream in bucket:
            return
        bucket.add(downstream)

        def _on_closed(_future, auth_id=authorization_id, transport=downstream):
            active = self.idle_transports.get(auth_id)
            if active is not None:
                active.discard(transport)
                if not active:
                    self.idle_transports.pop(auth_id, None)
            closing = self.closing_transports.get(auth_id)
            if closing is not None:
                closing.discard(transport)
                if not closing:
                    self.closing_transports.pop(auth_id, None)
            self._maybe_finish_close(auth_id)

        downstream.closed.add_done_callback(_on_closed)

    def _maybe_finish_close(self, authorization_id: str) -> None:
        if (authorization_id in self.sealed and authorization_id in self.closing
                and not self.connections.get(authorization_id)
                and not self.closing_transports.get(authorization_id)):
            self._finish_close(authorization_id)

    def _seal(self, authorization_id: str, failure, denied=None):
        # 封锁与连接强断在事件循环内同步完成，无 await 间隙。
        if authorization_id in self.sealed:
            return
        self._evict_authorization_cache(authorization_id)
        reason, first_failure = failure
        denied = denied if denied is not None else observed_at(self.clock)
        self.sealed[authorization_id] = denied
        connections = tuple(self.transports[task] for task in self.connections.get(authorization_id, ()))
        in_flight_transports = {conn.downstream for conn in connections}
        extra_idle = tuple(
            transport for transport in self.idle_transports.get(authorization_id, ())
            if not transport.closed.done() and transport not in in_flight_transports
        )
        if extra_idle:
            self.closing_transports[authorization_id] = set(extra_idle)
        self.closing[authorization_id] = (connections, extra_idle, {
            "trigger": reason,
            "last_verified": self.control_at,
            "first_failure": first_failure,
            "control_age_at_denial_upper_ms": self._upper_ms(self.control_at, denied["clock"]),
        })
        for connection in connections:
            connection.abort()
        for transport in extra_idle:
            transport.abort()
        self._maybe_finish_close(authorization_id)

    def _finish_close(self, authorization_id: str):
        connections, extra_transports, timing = self.closing.pop(authorization_id)
        self.closing_transports.pop(authorization_id, None)
        denied = self.sealed[authorization_id]
        receipts = [connection.receipt() for connection in connections]
        receipts.extend({"downstream": transport.receipt(), "upstream": None} for transport in extra_transports)
        stamps = [denied]
        for connection in receipts:
            if connection["downstream"]["connection_lost"] is not None:
                stamps.append(connection["downstream"]["connection_lost"])
            if connection["upstream"] is not None and connection["upstream"]["descriptor_closed"] is not None:
                stamps.append(connection["upstream"]["descriptor_closed"])
        closed = max(stamps, key=lambda stamp: stamp["boottime_ns"])
        denial_age = timing["control_age_at_denial_upper_ms"]
        control_age = self._upper_ms(timing["last_verified"], closed["clock"])
        failure_age = self._upper_ms(timing["first_failure"], closed["clock"])
        self.receipts[authorization_id] = {
            "denied": denied,
            "closed": closed,
            "connections": receipts,
            "client_connections": 0,
            "upstream_connections": 0,
            "proxy_timing": {
                **timing,
                "control_age_at_closure_upper_ms": control_age,
                "failure_age_at_closure_upper_ms": failure_age,
                "denial_within_gap": None if denial_age is None else denial_age <= CONTROL_MAX_GAP_MS,
                "closure_within_cleanup": None if failure_age is None else failure_age <= CONNECTION_CLEANUP_MS,
                "closure_within_hard_cap": None if control_age is None else control_age <= CONTROL_MAX_GAP_MS + CONNECTION_CLEANUP_MS,
            },
        }
        self._auth_env.pop(authorization_id, None)

    async def _report_closed(self, access, record):
        authorization_id = record.binding.authorization_id
        receipt = self.receipts.get(authorization_id)
        owner = self.transport_owner
        if (receipt is None or authorization_id in self.reported or owner is None or owner.started is None
                or self.identity not in record.revocation.required_proxies):
            return
        full_receipt = {"transport_owner": owner.receipt(), **receipt}
        fact = (
            datetime.fromisoformat(full_receipt["denied"]["utc"]),
            datetime.fromisoformat(full_receipt["closed"]["utc"]),
        )
        try:
            await _call(access.record_local_proxy_closure, authorization_id, self.identity, *fact, 0, 0)
            await _call(access.record_proxy_transport_closure, authorization_id, self.identity, full_receipt)
            self.reported.add(authorization_id)
        except Exception:
            # 未成功上报的关闭回执在控制面继续保持待确认（revoking）。
            pass

    async def _report_pending(self, access, pending):
        for record in pending:
            await self._report_closed(access, record)

    async def _monitor(self, access):
        while True:
            await asyncio.sleep(1)
            remaining_ms = self._control_remaining_ms()
            timeout = 1.5 if remaining_ms is None else min(1.5, remaining_ms / 1000)
            try:
                pending = await _call(access.pending_revocations, self.identity, timeout=timeout)
            except Exception:
                self._fail_control("control_unavailable", clock_mark(self.clock))
                continue
            self._apply_control(pending)
            if pending and (self.reporter is None or self.reporter.done()):
                self.reporter = asyncio.create_task(self._report_pending(access, pending))

    async def _shutdown(self):
        self._fail_control("shutdown", clock_mark(self.clock))
        if self.monitor is not None:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
            self.monitor = None
        if self.reporter is not None:
            self.reporter.cancel()
            await asyncio.gather(self.reporter, return_exceptions=True)
            self.reporter = None
        tasks = {task for group in self.connections.values() for task in group}
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=2)
            except TimeoutError:
                pass
        if self._upstream_client is not None and not self._upstream_client.is_closed:
            await self._upstream_client.aclose()
            self._upstream_client = None

    async def _authenticate(self, access, token: str, environment):
        if not self._control_remaining_ms():
            raise _Rejected()
        key = (environment.environment_id, hashlib.sha256(token.encode("ascii")).hexdigest())
        cached = self._cache_get(key, environment)
        if cached is not None:
            if self.identity not in environment.required_proxies:
                raise _Rejected()
            return cached
        cookie = SecretStr(token)
        auth_fn = getattr(access, "authenticate_readonly", None) or access.authenticate
        try:
            authenticated = await _call(auth_fn, cookie, environment.environment_id)
        except (WorkspaceError, IdentityError):
            raise _Rejected() from None
        except Exception:
            self._fail_control("control_unavailable", clock_mark(self.clock))
            raise _Rejected(503) from None
        if (authenticated.environment != environment
                or self.identity not in environment.required_proxies):
            raise _Rejected()
        authorization_id = authenticated.authorization.binding.authorization_id
        if not self._control_remaining_ms() or authorization_id in self.sealed:
            raise _Rejected()
        self._cache_put(key, authenticated)
        return authenticated

    def _register_connection(self, scope, authorization_id: str, environment_id: str):
        downstream = scope.get("extensions", {}).get(EXTENSION)
        if (not isinstance(downstream, PreviewTransport) or downstream.owner is not self.transport_owner
                or self.transport_owner is None or self.transport_owner.started is None):
            raise _Rejected(503)
        task = asyncio.current_task()
        if not self._control_remaining_ms() or authorization_id in self.sealed:
            raise _Rejected()
        connection = PreviewConnection(task, downstream, self.clock)
        self.connections.setdefault(authorization_id, set()).add(task)
        self.transports[task] = connection
        self._track_transport(authorization_id, downstream)
        self._auth_env[authorization_id] = environment_id
        return task, downstream, connection

    def _unregister_connection(self, task, authorization_id: str) -> None:
        self.transports.pop(task, None)
        group = self.connections.get(authorization_id)
        if group is not None:
            group.discard(task)
            if not group:
                del self.connections[authorization_id]
                self._maybe_finish_close(authorization_id)

    async def _redeem(self, scope, receive, send, access, environment, target: str):
        if (scope["method"] != "POST" or scope.get("raw_path", b"") != b"/__cloudhelm/redeem"
                or scope.get("query_string", b"")
                or values(scope, b"origin") != [environment.management_origin.encode("ascii")]):
            raise _Rejected()
        content_type = values(scope, b"content-type")
        if len(content_type) != 1:
            raise _Rejected(415)
        pieces = [part.strip().lower() for part in content_type[0].split(b";")]
        if pieces[0] != b"application/x-www-form-urlencoded" or any(
            item not in {b"charset=utf-8", b'charset="utf-8"'} for item in pieces[1:]
        ):
            raise _Rejected(415)
        try:
            form = parse_qsl((await _read_bounded_body(scope, receive, _REDEEM_LIMIT)).decode("utf-8"),
                             strict_parsing=True, max_num_fields=1, encoding="utf-8", errors="strict")
        except (ValueError, UnicodeError):
            raise _Rejected(400) from None
        if len(form) != 1 or form[0][0] != "ticket" or not form[0][1]:
            raise _Rejected(400)
        if not self._control_remaining_ms():
            raise _Rejected()
        try:
            result = await _call(access.redeem, environment.management_origin, target, SecretStr(form[0][1]))
        except (WorkspaceError, IdentityError):
            raise _Rejected() from None
        except Exception:
            self._fail_control("control_unavailable", clock_mark(self.clock))
            raise _Rejected(503) from None
        if not self._control_remaining_ms() or result.authorization.binding.authorization_id in self.sealed:
            raise _Rejected()
        cookie = result.cookie.get_secret_value().encode("ascii")
        if not cookie or any(
            char not in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
            for char in cookie
        ):
            raise _Rejected(503)
        target_scheme = urlsplit(target).scheme
        await _answer(scope, send, 200, _FINISH, [set_cookie_header(cookie, target_scheme)])

    async def _probe_api_health(self, upstream, health_path: str, connection: PreviewConnection):
        url = httpx.URL(
            scheme=upstream.scheme, host=upstream.host, port=upstream.port,
            raw_path=health_path.encode("ascii"),
        )
        timeout = httpx.Timeout(connect=3, read=3, write=3, pool=3)
        try:
            client = self._get_upstream_client()
            async with client.stream("GET", url, timeout=timeout, extensions={"trace": connection.trace}) as response:
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
                return response.status_code, content_type
        except httpx.HTTPError:
            return None, ""

    async def _guard_http_connection(self, receive, body_done: asyncio.Event, deadline: datetime | None, task):
        """轻量内存监护：监听客户端断开和授权到期，绝不轮询查库。"""
        async def wait_disconnect():
            await body_done.wait()
            while (await receive())["type"] != "http.disconnect":
                pass

        async def wait_expiry():
            if deadline is None:
                await asyncio.Future()
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining > 0:
                await asyncio.sleep(remaining)

        disconnect_task = asyncio.create_task(wait_disconnect())
        expiry_task = asyncio.create_task(wait_expiry())
        try:
            done, pending = await asyncio.wait(
                {disconnect_task, expiry_task}, return_when=asyncio.FIRST_COMPLETED,
            )
            for item in pending:
                item.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if done:
                task.cancel()
        finally:
            for item in (disconnect_task, expiry_task):
                if not item.done():
                    item.cancel()
            await asyncio.gather(disconnect_task, expiry_task, return_exceptions=True)

    async def _forward(self, scope, receive, send, access, environment, entry, target: str):
        if not request_allowed(scope, target):
            raise _Rejected()
        target_scheme = urlsplit(target).scheme
        try:
            token, headers = cookie_and_headers(scope, scheme=target_scheme, target_origin=target)
        except ValueError:
            raise _Rejected() from None
        declared_length = _validate_content_length(scope, self.max_body_bytes)
        authenticated = await self._authenticate(access, token, environment)
        authorization_id = authenticated.authorization.binding.authorization_id
        deadline = _auth_deadline(authenticated)
        task, downstream, connection = self._register_connection(scope, authorization_id, environment.environment_id)
        guard_task = None
        started, complete = False, False

        def ensure_open():
            if not self._control_remaining_ms() or authorization_id in self.sealed:
                raise _Rejected()
            if deadline is not None and datetime.now(timezone.utc) >= deadline:
                raise _Rejected()

        async def tracked_send(message):
            nonlocal started, complete
            ensure_open()
            await send(message)
            if message["type"] == "http.response.start":
                started = True
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                complete = True

        try:
            upstream = _select_upstream(environment, entry)
            if upstream is None:
                raise _Rejected(503)
            raw_path = scope.get("raw_path") or quote(scope["path"], safe="/").encode("ascii")
            if not raw_path.startswith(b"/") or b"?" in raw_path or b"#" in raw_path:
                raise _Rejected(400)
            query = scope.get("query_string", b"")

            body_done = asyncio.Event()
            guard_task = asyncio.create_task(self._guard_http_connection(receive, body_done, deadline, task))

            if (entry.mode == "api_http" and raw_path == b"/" and entry.docs_path != "/"
                    and not query and scope["method"] in {"GET", "HEAD"}):
                body_done.set()
                if entry.docs_path is not None:
                    location = entry.docs_path.encode("ascii")
                    redirect_headers = [*platform_headers(), (b"location", location), (b"content-length", b"0")]
                    await tracked_send({"type": "http.response.start", "status": 302, "headers": redirect_headers})
                    await tracked_send({"type": "http.response.body", "body": b"", "more_body": False})
                    return
                probe_status, probe_type = await self._probe_api_health(upstream, entry.health_path, connection)
                page_bytes = api_debug_page(environment, target, probe_status, probe_type, entry=entry)
                page_headers = [
                    *platform_headers(finish=True),
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"content-length", str(len(page_bytes)).encode("ascii")),
                ]
                await tracked_send({"type": "http.response.start", "status": 200, "headers": page_headers})
                await tracked_send({
                    "type": "http.response.body",
                    "body": b"" if scope["method"] == "HEAD" else page_bytes,
                    "more_body": False,
                })
                return

            has_transfer_encoding = bool(values(scope, b"transfer-encoding"))
            expect_body = (
                has_transfer_encoding
                or (declared_length is not None and declared_length > 0)
                or (declared_length is None and scope["method"] not in {"GET", "HEAD", "OPTIONS"})
            )

            async def stream_request_body():
                total = 0
                try:
                    while True:
                        ensure_open()
                        try:
                            message = await asyncio.wait_for(receive(), timeout=_STREAM_CHUNK_TIMEOUT)
                        except TimeoutError:
                            raise _Rejected(408) from None
                        msg_type = message["type"]
                        if msg_type == "http.disconnect":
                            raise _ClientDisconnected()
                        if msg_type != "http.request":
                            raise _Rejected(400)
                        chunk = message.get("body", b"")
                        if chunk:
                            total += len(chunk)
                            if total > self.max_body_bytes:
                                raise _Rejected(413)
                            yield chunk
                        if not message.get("more_body", False):
                            return
                finally:
                    body_done.set()

            content = stream_request_body() if expect_body else None
            if expect_body and declared_length is not None and not has_transfer_encoding:
                headers = [*headers, (b"content-length", str(declared_length).encode("ascii"))]
            if not expect_body:
                # 消费首个无体请求帧以启用后续 http.disconnect 监听。
                try:
                    first = await asyncio.wait_for(receive(), timeout=2.0)
                    if first["type"] == "http.disconnect":
                        raise _ClientDisconnected()
                except TimeoutError:
                    pass
                body_done.set()

            url = httpx.URL(
                scheme=upstream.scheme, host=upstream.host, port=upstream.port,
                raw_path=raw_path + (b"?" + query if query else b""),
            )
            client = self._get_upstream_client()
            async with client.stream(
                scope["method"], url, headers=headers, content=content,
                extensions={"trace": connection.trace},
            ) as response:
                safe_headers = response_headers(response.headers.raw, target)
                await tracked_send({
                    "type": "http.response.start",
                    "status": response.status_code,
                    "headers": safe_headers,
                })
                async for chunk in response.aiter_raw():
                    await tracked_send({"type": "http.response.body", "body": chunk, "more_body": True})
            await tracked_send({"type": "http.response.body", "body": b"", "more_body": False})
        except (asyncio.CancelledError, _ClientDisconnected, OSError):
            downstream.abort()
        except _Rejected as error:
            if not started and authorization_id not in self.sealed:
                await _answer(scope, send, error.status, headers=[(b"connection", b"close")])
        except Exception:
            if not started and authorization_id not in self.sealed:
                await _answer(scope, send, 502, headers=[(b"connection", b"close")])
        finally:
            connection.finishing = True
            if guard_task is not None:
                guard_task.cancel()
                await asyncio.gather(guard_task, return_exceptions=True)
            if complete and not connection._aborted and authorization_id not in self.sealed:
                await connection.close_upstream()
            else:
                if started and not complete:
                    downstream.abort()
                await connection.wait_closed()
            self._unregister_connection(task, authorization_id)

    async def _forward_websocket(self, scope, receive, send, access, environment, entry, target: str):
        if not request_allowed(scope, target):
            raise _Rejected()
        target_scheme = urlsplit(target).scheme
        try:
            token, headers = cookie_and_headers(
                scope, scheme=target_scheme, target_origin=target, websocket=True,
            )
        except ValueError:
            raise _Rejected() from None
        authenticated = await self._authenticate(access, token, environment)
        authorization_id = authenticated.authorization.binding.authorization_id
        deadline = _auth_deadline(authenticated)
        task, downstream, connection = self._register_connection(scope, authorization_id, environment.environment_id)
        accepted = False
        closed_cleanly = False

        def ensure_open():
            if not self._control_remaining_ms() or authorization_id in self.sealed:
                raise _Rejected()
            if deadline is not None and datetime.now(timezone.utc) >= deadline:
                raise _Rejected()

        try:
            upstream = _select_upstream(environment, entry)
            if upstream is None:
                raise _Rejected(503)
            raw_path = scope.get("raw_path") or quote(scope["path"], safe="/").encode("ascii")
            if not raw_path.startswith(b"/") or b"?" in raw_path or b"#" in raw_path:
                raise _Rejected(400)
            query = scope.get("query_string", b"")
            ws_path = raw_path.decode("ascii") + ("?" + query.decode("ascii") if query else "")
            ws_uri = f"ws://{upstream.host}:{upstream.port}{ws_path}"

            connect_event = await receive()
            if connect_event["type"] != "websocket.connect":
                raise _Rejected(400)
            ensure_open()

            origin_values = values(scope, b"origin")
            ws_origin = origin_values[0].decode("latin-1") if len(origin_values) == 1 else None
            subprotocols = list(scope.get("subprotocols") or ()) or None
            additional_headers = [(name.decode("latin-1"), value.decode("latin-1")) for name, value in headers]

            ws_upstream = await ws_connect(
                ws_uri,
                origin=ws_origin,
                subprotocols=subprotocols,
                additional_headers=additional_headers,
                proxy=None,
                open_timeout=5,
                ping_interval=None,
                ping_timeout=None,
                close_timeout=2,
                max_size=min(self.max_body_bytes, 32 * 1024 * 1024),
            )
            upstream_transport = getattr(ws_upstream, "transport", None)
            upstream_sock = upstream_transport.get_extra_info("socket") if upstream_transport is not None else None

            async def close_upstream():
                if authorization_id in self.sealed or self.control_failure is not None:
                    if upstream_transport is not None:
                        upstream_transport.abort()
                    return
                try:
                    await asyncio.wait_for(ws_upstream.close(), timeout=1.5)
                except Exception:
                    if upstream_transport is not None:
                        upstream_transport.abort()

            connection.attach_upstream_socket(upstream_sock, close_upstream)
            ensure_open()

            accept_msg = {"type": "websocket.accept"}
            if ws_upstream.subprotocol:
                accept_msg["subprotocol"] = ws_upstream.subprotocol
            await send(accept_msg)
            accepted = True

            close_code = 1000

            async def client_to_upstream():
                nonlocal close_code
                while True:
                    msg = await receive()
                    msg_type = msg["type"]
                    if msg_type == "websocket.disconnect":
                        close_code = msg.get("code", 1000)
                        return
                    if msg_type == "websocket.receive":
                        ensure_open()
                        if msg.get("text") is not None:
                            await ws_upstream.send(msg["text"])
                        elif msg.get("bytes") is not None:
                            await ws_upstream.send(msg["bytes"])

            async def upstream_to_client():
                nonlocal close_code
                try:
                    while True:
                        data = await ws_upstream.recv()
                        ensure_open()
                        if isinstance(data, str):
                            await send({"type": "websocket.send", "text": data})
                        else:
                            await send({"type": "websocket.send", "bytes": bytes(data)})
                except ConnectionClosed as closed:
                    if closed.rcvd is not None and 1000 <= closed.rcvd.code <= 4999:
                        close_code = closed.rcvd.code

            async def wait_expiry():
                if deadline is None:
                    await asyncio.Future()
                remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                raise _Rejected()

            c2u = asyncio.create_task(client_to_upstream())
            u2c = asyncio.create_task(upstream_to_client())
            exp = asyncio.create_task(wait_expiry())
            try:
                done, pending = await asyncio.wait({c2u, u2c, exp}, return_when=asyncio.FIRST_COMPLETED)
                for item in pending:
                    item.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for item in done:
                    exc = item.exception()
                    if exc is not None:
                        raise exc
            finally:
                for item in (c2u, u2c, exp):
                    if not item.done():
                        item.cancel()
                await asyncio.gather(c2u, u2c, exp, return_exceptions=True)

            if authorization_id not in self.sealed and self.control_failure is None:
                try:
                    await send({"type": "websocket.close", "code": close_code})
                    closed_cleanly = True
                except Exception:
                    pass
        except (asyncio.CancelledError, OSError):
            downstream.abort()
        except _Rejected as error:
            if not accepted and authorization_id not in self.sealed:
                await _answer(scope, send, error.status)
            else:
                downstream.abort()
        except Exception:
            if not accepted and authorization_id not in self.sealed:
                await _answer(scope, send, 502)
            else:
                downstream.abort()
        finally:
            connection.finishing = True
            if accepted and not closed_cleanly:
                downstream.abort()
            await connection.wait_closed()
            self._unregister_connection(task, authorization_id)

    async def __call__(self, scope, receive, send):
        self._loop = asyncio.get_running_loop()
        if self.transport_owner is None and "app" in scope:
            self.transport_owner = getattr(scope["app"].state, "preview_transport_owner", None)
        if scope["type"] == "lifespan":
            async def lifespan_receive():
                message = await receive()
                if message["type"] == "lifespan.shutdown":
                    await self._shutdown()
                return message

            async def lifespan_send(message):
                if message["type"] == "lifespan.startup.complete":
                    runtime = getattr(scope["app"].state, "runtime", None)
                    access = getattr(runtime, "previews", None)
                    if access is not None and access.proxy_identity is not None:
                        try:
                            await self._start(access)
                        except Exception:
                            pass
                await send(message)

            await self.app(scope, lifespan_receive, lifespan_send)
            return
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        try:
            target = origin(scope)
            environment = None
            access = None
            if target is not None:
                runtime = getattr(scope["app"].state, "runtime", None)
                descriptor = runtime.preview_environments.installation if runtime is not None else None
                if _is_preview_host_candidate(descriptor, target):
                    access = getattr(runtime, "previews", None)
                    if access is None:
                        raise _Rejected(503)
                    try:
                        environment = await _call(access.environment_for_origin, target)
                    except WorkspaceError as error:
                        if error.code != "preview_environment_not_found" or error.status_code != 404:
                            raise
        except _Rejected as error:
            await _answer(scope, send, error.status)
            return
        except (ValueError, UnicodeError):
            await _answer(scope, send, 400)
            return
        except Exception:
            self._fail_control("control_unavailable", clock_mark(self.clock))
            await _answer(scope, send, 503)
            return
        if environment is None:
            await self.app(scope, receive, send)
            return
        try:
            await self._start(access)
            parsed_target = urlsplit(target)
            entry = environment.entry_for_origin(target)
            if (entry is None
                    or normalize_http_scheme(scope.get("scheme")) != parsed_target.scheme
                    or not self._control_remaining_ms()
                    or values(scope, b"host")[0].lower() not in _allowed_host_values(target)
                    or self.identity not in environment.required_proxies):
                raise _Rejected()
            path = scope.get("path", "")
            if scope["type"] == "websocket":
                if path.startswith("/__cloudhelm"):
                    raise _Rejected(404)
                await self._forward_websocket(scope, receive, send, access, environment, entry, target)
            elif path.startswith("/__cloudhelm"):
                if path != "/__cloudhelm/redeem":
                    raise _Rejected(404)
                await self._redeem(scope, receive, send, access, environment, target)
            else:
                await self._forward(scope, receive, send, access, environment, entry, target)
        except OSError:
            return
        except _Rejected as error:
            await _answer(scope, send, error.status)
        except (ValueError, UnicodeError):
            await _answer(scope, send, 400)
        except Exception:
            self._fail_control("control_unavailable", clock_mark(self.clock))
            await _answer(scope, send, 503)
