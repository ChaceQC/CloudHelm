"""Hub 受控 Uvicorn 监听器的物理连接生命周期与关闭回执观测（覆盖 HTTP/1.1 与 WebSocket）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from functools import partial
import inspect
import socket
import struct
import time

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol
try:
    from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol as _BaseWSProtocol
except ImportError:
    from uvicorn.protocols.websockets.websockets_impl import WebSocketProtocol as _BaseWSProtocol

from modules.workspaces.preview_timing import PreviewClock


EXTENSION = "cloudhelm.preview.transport"


def clock_mark(clock: PreviewClock):
    ns = clock.sample()
    if ns is not None:
        return {"epoch": clock.epoch, "boottime_ns": ns}
    return None


def observed_at(clock: PreviewClock | None = None):
    # 仅记录本监听器局部时序戳，不对外宣称独立时钟漂移率证明。
    ns = (time.clock_gettime_ns(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME")
          else time.monotonic_ns())
    stamp = {"boottime": ns / 1_000_000_000, "boottime_ns": ns, "utc": datetime.now(timezone.utc).isoformat()}
    if clock is not None:
        stamp["clock"] = clock_mark(clock)
    return stamp


def _reset_tcp_socket(raw_socket) -> None:
    if raw_socket is None:
        return
    if getattr(raw_socket, "family", None) in {socket.AF_INET, socket.AF_INET6}:
        try:
            raw_socket.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        except OSError:
            pass


class PreviewTransport:
    def __init__(self, owner: PreviewTransportOwner, transport, loop):
        self.owner = owner
        self.transport = transport
        self.opened = observed_at()
        self.external_tls = transport.get_extra_info("ssl_object") is not None
        self.clock = None
        self.abort_requested = None
        self.connection_lost = None
        self.closed = loop.create_future()

    def abort(self):
        if not self.closed.done():
            if self.abort_requested is None:
                self.abort_requested = observed_at()
            # close() 在写缓冲区背压暂停时可能无限等待；通过 SO_LINGER(1,0) + abort 立刻发 RST 强制断开。
            _reset_tcp_socket(self.transport.get_extra_info("socket"))
            self.transport.abort()

    def lost(self):
        if not self.closed.done():
            self.connection_lost = observed_at(self.clock)
            self.closed.set_result(None)
        if self.owner is not None and hasattr(self.owner, "detach"):
            self.owner.detach(self.transport)

    async def wait_closed(self):
        await asyncio.shield(self.closed)

    def receipt(self):
        return {
            "opened": self.opened,
            "abort_requested": self.abort_requested,
            "connection_lost": self.connection_lost,
            "external_tls": self.external_tls,
        }


class PreviewConnection:
    def __init__(self, task, downstream: PreviewTransport, clock: PreviewClock):
        self.task, self.downstream = task, downstream
        self.downstream.clock = clock
        self.stream = self.socket = None
        self._upstream_close = None
        self._aborted = False
        self.connected = self.descriptor_closed = None
        self.finishing = False

    async def trace(self, name, info):
        if name in {"connection.connect_tcp.complete", "connection.start_tls.complete"}:
            self.stream = info["return_value"]
            if self.socket is None:
                self.socket = self.stream.get_extra_info("socket")
                self.connected = observed_at()

    def attach_upstream_socket(self, sock, close_callback=None):
        """挂载 WebSocket 客户端等非 httpx 上游连接的底层 TCP socket 与关闭回调。"""
        if sock is not None and self.socket is None:
            self.socket = sock
            self.connected = observed_at()
        if close_callback is not None:
            self._upstream_close = close_callback

    def abort(self):
        self._aborted = True
        self.downstream.abort()
        if self.socket is not None:
            _reset_tcp_socket(self.socket)
        if not self.finishing and self.task is not asyncio.current_task():
            self.task.cancel()

    async def close_upstream(self):
        if self._upstream_close is not None:
            close_cb = self._upstream_close
            self._upstream_close = None
            try:
                result = close_cb()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                pass
        if self.stream is not None:
            stream = self.stream
            self.stream = None
            try:
                await stream.aclose()
            except Exception:
                pass
        if self.socket is not None:
            deadline = asyncio.get_running_loop().time() + 1.5
            while self.socket.fileno() != -1:
                if self._aborted and asyncio.get_running_loop().time() >= deadline:
                    try:
                        _reset_tcp_socket(self.socket)
                        self.socket.close()
                    except OSError:
                        pass
                    break
                await asyncio.sleep(0.01)
            if self.socket.fileno() == -1:
                self.descriptor_closed = observed_at(self.downstream.clock)

    async def wait_closed(self):
        await self.close_upstream()
        await self.downstream.wait_closed()

    def receipt(self):
        upstream = None if self.socket is None else {
            "connected": self.connected,
            "descriptor_closed": self.descriptor_closed,
        }
        return {"downstream": self.downstream.receipt(), "upstream": upstream}


class PreviewTransportOwner:
    def __init__(self):
        self.started = None
        self.external_tls = False
        self._transports: dict[object, PreviewTransport] = {}

    def attach(self, transport, loop) -> PreviewTransport:
        existing = self._transports.get(transport)
        if existing is not None and not existing.closed.done():
            return existing
        wrapped = PreviewTransport(self, transport, loop)
        self._transports[transport] = wrapped
        return wrapped

    def detach(self, transport) -> None:
        self._transports.pop(transport, None)

    def receipt(self):
        return {"protocol": "uvicorn_h11", "started": self.started, "external_tls": self.external_tls}


class PreviewH11Protocol(H11Protocol):
    def __init__(self, *args, owner: PreviewTransportOwner, **kwargs):
        super().__init__(*args, **kwargs)
        self.preview_owner = owner
        self.preview_transport = None
        app = self.app

        async def controlled(scope, receive, send):
            scope.setdefault("extensions", {})[EXTENSION] = self.preview_transport
            await app(scope, receive, send)

        self.app = controlled

    def connection_made(self, transport):
        super().connection_made(transport)
        self.preview_transport = self.preview_owner.attach(transport, self.loop)

    def connection_lost(self, exc):
        super().connection_lost(exc)
        if self.preview_transport is not None:
            self.preview_transport.lost()


class PreviewWSProtocol(_BaseWSProtocol):
    """包装 Uvicorn WebSocket 协议，在 HTTP/1.1 升级后复用同一个 PreviewTransport。"""

    def __init__(self, *args, owner: PreviewTransportOwner, **kwargs):
        super().__init__(*args, **kwargs)
        self.preview_owner = owner
        self.preview_transport = None
        app = self.app

        async def controlled(scope, receive, send):
            scope.setdefault("extensions", {})[EXTENSION] = self.preview_transport
            await app(scope, receive, send)

        self.app = controlled

    def connection_made(self, transport):
        super().connection_made(transport)
        self.preview_transport = self.preview_owner.attach(transport, self.loop)

    def connection_lost(self, exc):
        super().connection_lost(exc)
        if self.preview_transport is not None:
            self.preview_transport.lost()


class PreviewServer(uvicorn.Server):
    """为普通 Hub 监听与预览入口统一装配 HTTP/1.1 和 WebSocket 物理连接观测。"""

    def __init__(self, config):
        self.preview_owner = PreviewTransportOwner()
        config.app.state.preview_transport_owner = self.preview_owner
        config.http = partial(PreviewH11Protocol, owner=self.preview_owner)
        config.ws = partial(PreviewWSProtocol, owner=self.preview_owner)
        super().__init__(config)

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.preview_owner.external_tls = self.config.is_ssl
            self.preview_owner.started = observed_at()
