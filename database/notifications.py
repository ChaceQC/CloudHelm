"""跨进程共享的 PostgreSQL LISTEN/NOTIFY 通知中心与事务内推送辅助函数。"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterable
from types import TracebackType
from typing import Self

import psycopg
from sqlalchemy import func, select
from sqlalchemy.engine import Connection, make_url

from database.uow import require_transaction

AGENT_STREAM_CHANNEL = "cloudhelm_agent_stream"
AGENT_INPUTS_CHANNEL = "cloudhelm_agent_inputs"
SYNC_EVENTS_CHANNEL = "cloudhelm_sync_events"

_LISTEN_CHANNELS = (AGENT_STREAM_CHANNEL, AGENT_INPUTS_CHANNEL, SYNC_EVENTS_CHANNEL)
_NOTIFY_TIMEOUT_SECONDS = 1.0
_PING_INTERVAL_SECONDS = 30.0
_RECONNECT_BACKOFFS = (0.5, 1.0, 2.0, 5.0)


def notify_in_uow(connection: Connection, channel: str, payload: str) -> None:
    """在当前数据库事务内发送 pg_notify，随事务提交投递、回滚自动丢弃。"""
    require_transaction(connection)
    connection.execute(select(func.pg_notify(channel, payload)))


def _to_psycopg_dsn(database_url: str) -> str:
    raw = database_url.get_secret_value() if hasattr(database_url, "get_secret_value") else database_url
    try:
        url = make_url(raw)
    except Exception:
        raise ValueError("notification_database_url_invalid") from None
    if url.drivername == "postgresql+psycopg":
        url = url.set(drivername="postgresql")
    elif url.drivername != "postgresql":
        raise ValueError("notification_database_url_invalid")
    return url.render_as_string(hide_password=False)


class NotificationSubscription:
    """绑定单个协程事件循环的通知订阅对象，用版本序号避免读库与等待之间漏通知。"""

    def __init__(
        self,
        hub: PostgresNotificationHub,
        channel: str,
        keys: Iterable[str],
        *,
        loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        self._hub = hub
        self._channel = channel
        self._keys: set[str] = set(keys)
        self._lock = threading.Lock()
        self._version = 0
        self._closed = False
        self._loop = loop
        self._event: asyncio.Event | None = asyncio.Event() if loop is not None else None

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def add_keys(self, keys: Iterable[str]) -> None:
        """为当前订阅追加监听键，避免退订重订产生漏通知窗口。"""
        self._hub._add_subscription_keys(self, keys)

    def _notify(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._version += 1
            loop = self._loop
            event = self._event
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _ensure_event(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Event]:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is None or self._event is None:
                self._loop = loop
                self._event = asyncio.Event()
            return self._loop, self._event

    async def wait_since(self, seen_version: int, timeout: float) -> bool:
        """等待版本序号超过 seen_version，超时返回 False，收到通知返回 True。"""
        if timeout <= 0:
            return self.version != seen_version
        loop, event = self._ensure_event()
        deadline = loop.time() + timeout
        while True:
            event.clear()
            with self._lock:
                if self._version != seen_version:
                    return True
                if self._closed:
                    return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return self.version != seen_version
            try:
                await asyncio.wait_for(event.wait(), timeout=remaining)
            except TimeoutError:
                return self.version != seen_version

    async def wait(self, timeout: float) -> bool:
        """从当前版本开始等待下一次通知到达。"""
        return await self.wait_since(self.version, timeout)

    def close(self) -> None:
        """注销订阅并唤醒可能仍在等待的协程，重复调用安全。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            loop = self._loop
            event = self._event
        self._hub._remove_subscription(self)
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class PostgresNotificationHub:
    """进程内单连接 LISTEN 监听中心，将数据库通知分发给所有在线协程订阅者。"""

    def __init__(
        self,
        database_url: str,
        *,
        auto_start: bool = True,
        application_name: str = "cloudhelm_api_notify",
    ) -> None:
        self._dsn = _to_psycopg_dsn(database_url)
        self._application_name = application_name
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._channel_subs: dict[str, set[NotificationSubscription]] = {}
        self._key_subs: dict[tuple[str, str], set[NotificationSubscription]] = {}
        self._thread: threading.Thread | None = None
        if auto_start:
            self.start()

    def __repr__(self) -> str:
        return "<PostgresNotificationHub>"

    def start(self) -> None:
        """启动后台守护监听线程；已启动时直接返回。"""
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._thread is not None and self._thread.is_alive():
                return
            thread = threading.Thread(
                target=self._run_loop,
                name="cloudhelm-pg-notify",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def subscribe(self, channel: str, keys: Iterable[str]) -> NotificationSubscription:
        """登记对指定频道与键集合的订阅，返回支持上下文管理的订阅对象。"""
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        key_set = {key for key in keys if isinstance(key, str) and key}
        sub = NotificationSubscription(self, channel, key_set, loop=loop)
        with self._lock:
            if self._stop_event.is_set():
                sub._closed = True
                return sub
            self._channel_subs.setdefault(channel, set()).add(sub)
            for key in key_set:
                self._key_subs.setdefault((channel, key), set()).add(sub)
        return sub

    def _add_subscription_keys(self, sub: NotificationSubscription, keys: Iterable[str]) -> None:
        additions = {key for key in keys if isinstance(key, str) and key}
        if not additions:
            return
        with self._lock:
            if sub._closed or self._stop_event.is_set():
                return
            new_keys = additions - sub._keys
            if not new_keys:
                return
            sub._keys.update(new_keys)
            for key in new_keys:
                self._key_subs.setdefault((sub._channel, key), set()).add(sub)

    def _remove_subscription(self, sub: NotificationSubscription) -> None:
        with self._lock:
            channel_set = self._channel_subs.get(sub._channel)
            if channel_set is not None:
                channel_set.discard(sub)
                if not channel_set:
                    self._channel_subs.pop(sub._channel, None)
            for key in sub._keys:
                bucket = self._key_subs.get((sub._channel, key))
                if bucket is not None:
                    bucket.discard(sub)
                    if not bucket:
                        self._key_subs.pop((sub._channel, key), None)

    def _dispatch(self, channel: str, payload: str) -> None:
        with self._lock:
            if payload in {"*", "auth:*"}:
                targets = list(self._channel_subs.get(channel, ()))
            else:
                matched: set[NotificationSubscription] = set()
                matched.update(self._key_subs.get((channel, payload), ()))
                matched.update(self._key_subs.get((channel, "*"), ()))
                if payload.startswith("auth:"):
                    matched.update(self._key_subs.get((channel, "auth:*"), ()))
                targets = list(matched)
        for sub in targets:
            sub._notify()

    def _notify_all_subscribers(self) -> None:
        with self._lock:
            targets = [sub for subs in self._channel_subs.values() for sub in subs]
        for sub in targets:
            sub._notify()

    def _listen_once(self) -> None:
        with psycopg.connect(
            self._dsn,
            autocommit=True,
            application_name=self._application_name,
            connect_timeout=5,
        ) as conn:
            for channel in _LISTEN_CHANNELS:
                conn.execute(f"LISTEN {channel}")
            # 首次连上或断线重连后统一唤醒在线订阅者，补查断开期间可能错过的新增事件。
            self._notify_all_subscribers()
            last_activity = time.monotonic()
            while not self._stop_event.is_set():
                received = False
                for notify in conn.notifies(timeout=_NOTIFY_TIMEOUT_SECONDS):
                    if self._stop_event.is_set():
                        break
                    received = True
                    self._dispatch(notify.channel, notify.payload)
                now = time.monotonic()
                if received:
                    last_activity = now
                elif not self._stop_event.is_set() and (now - last_activity) >= _PING_INTERVAL_SECONDS:
                    conn.execute("SELECT 1")
                    last_activity = now

    def _run_loop(self) -> None:
        attempt = 0
        while not self._stop_event.is_set():
            try:
                self._listen_once()
                attempt = 0
            except Exception:
                if self._stop_event.is_set():
                    return
                delay = _RECONNECT_BACKOFFS[min(attempt, len(_RECONNECT_BACKOFFS) - 1)]
                attempt += 1
                self._stop_event.wait(delay)

    def close(self) -> None:
        """停止后台监听线程并释放数据库连接与全部订阅。"""
        self._stop_event.set()
        with self._lock:
            subs = [sub for subs in self._channel_subs.values() for sub in subs]
            self._channel_subs.clear()
            self._key_subs.clear()
            thread = self._thread
        for sub in subs:
            sub.close()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
