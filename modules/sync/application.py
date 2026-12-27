"""项目同步事件单飞搬运与只读轮询入口。"""

from __future__ import annotations

from dataclasses import dataclass, field
import threading

from database.uow import UnitOfWork
from modules.identity.actors import AuthoritativeResource
from modules.identity.authorization import authorize_current
from modules.sync.dispatch import (
    dispatch_project_outbox,
    has_pending_outbox,
    public_stream_id,
    read_batch,
    stream_head,
)
from modules.common.errors import SyncBoundaryError
from packages.contracts.queries.sync import SyncBatch


@dataclass
class _DrainFlight:
    done: threading.Event = field(default_factory=threading.Event)
    dispatched: int = 0
    error: BaseException | None = None


class _ProjectOutboxDrainer:
    """进程级按项目合并去重的单飞搬运协调器，避免多窗口并发争抢 sync_streams 行锁。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[tuple[int, str], _DrainFlight] = {}

    def drain(self, engine, project_id: str, *, batch_size: int = 64) -> int:
        key = (id(engine), project_id)
        with self._lock:
            existing = self._inflight.get(key)
            if existing is None:
                flight = _DrainFlight()
                self._inflight[key] = flight
                leader = True
            else:
                flight = existing
                leader = False

        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.dispatched

        try:
            flight.dispatched = dispatch_project_outbox(engine, project_id, batch_size=batch_size)
            return flight.dispatched
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                if self._inflight.get(key) is flight:
                    self._inflight.pop(key, None)
            flight.done.set()


_PROCESS_DRAINER = _ProjectOutboxDrainer()


class SyncApplication:
    def __init__(self, engine, epoch, *, drainer: _ProjectOutboxDrainer | None = None):
        self.engine = engine
        self.epoch = epoch
        self._drainer = drainer if drainer is not None else _PROCESS_DRAINER

    def drain_project(self, project_id: str, *, batch_size: int = 64) -> int:
        """以进程内单飞方式搬运该项目的待分发 outbox 事件。"""
        return self._drainer.drain(self.engine, project_id, batch_size=batch_size)

    def _read_poll_once(
        self,
        actor,
        project_id: str,
        stream_id: str,
        after: int,
        permission_revision: int,
    ) -> tuple[SyncBatch, bool]:
        with UnitOfWork(self.engine) as uow:
            decision = authorize_current(
                uow, actor, AuthoritativeResource(project_id, "project", project_id), "resource.read",
            )
            if decision.envelope.permission_revision != permission_revision:
                raise SyncBoundaryError("authorization_changed", status_code=409)
            head = stream_head(uow.connection, project_id, lock=False)
            if (
                stream_id != public_stream_id(head, self.epoch)
                or not head["retained_from"] <= after <= head["last_cursor"]
            ):
                raise SyncBoundaryError("snapshot_required", status_code=409)
            # 先检查未分发发件箱再读批次，避免并发搬运刚提交时读批次与判空之间出现漏读窗口。
            pending = has_pending_outbox(uow.connection, project_id)
            batch = read_batch(uow.connection, project_id, head, self.epoch, after)
            return batch, (False if batch.events else pending)

    def poll(self, actor, project_id, stream_id, after, permission_revision) -> SyncBatch:
        """在纯只读事务中拉取同步事件；若存在未搬运 outbox，则退出只读事务后单飞搬运一次再重读。"""
        batch, pending = self._read_poll_once(actor, project_id, stream_id, after, permission_revision)
        if batch.events or not pending:
            return batch
        self.drain_project(project_id)
        batch, _ = self._read_poll_once(actor, project_id, stream_id, after, permission_revision)
        return batch
