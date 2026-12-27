"""由调用方管理的短事务，供参与同一操作的所有领域服务共用。"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import AbstractContextManager
from types import TracebackType
from typing import Any, Self

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from database.request_trace import (
    begin_transaction_trace,
    commit_transaction_trace,
    rollback_transaction_trace,
)


class DatabaseFailure(RuntimeError):
    """对外暴露的固定数据库错误分类，不透传底层驱动异常。"""


class UnitOfWork:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._context: AbstractContextManager[Connection] | None = None
        self._connection: Connection | None = None
        self._auth_cache: dict[str, Any] = {}
        self._trace_depth: int | None = None

    @property
    def connection(self) -> Connection:
        if self._connection is None:
            raise RuntimeError("unit_of_work_not_active")
        return self._connection

    @property
    def auth_cache(self) -> dict[str, Any]:
        if self._connection is None:
            raise RuntimeError("unit_of_work_not_active")
        return self._auth_cache

    def invalidate_auth_cache(
        self,
        *,
        user_ids: Iterable[str] | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
        delegation_id: str | None = None,
        all_entries: bool = False,
    ) -> None:
        """在事务内按维度或全量清除鉴权缓存，写后调用保证后续校验读取最新状态。"""
        cache = self.auth_cache
        if all_entries:
            cache.clear()
            return
        if user_ids is not None:
            targets = set(user_ids)
            if targets:
                locked_users = cache.get("locked_users")
                if isinstance(locked_users, set):
                    locked_users.difference_update(targets)
                sessions = cache.get("sessions")
                if isinstance(sessions, dict):
                    for key in [k for k in sessions if k[1] in targets]:
                        sessions.pop(key, None)
                bindings = cache.get("role_bindings")
                if isinstance(bindings, dict):
                    for key in [k for k in bindings if k[1] in targets]:
                        bindings.pop(key, None)
                delegations = cache.get("delegations")
                if isinstance(delegations, dict):
                    for key, row in list(delegations.items()):
                        if (
                            row.get("delegator_user_id") in targets
                            or row.get("agent_subject_id") in targets
                        ):
                            delegations.pop(key, None)
        if session_id is not None:
            sessions = cache.get("sessions")
            if isinstance(sessions, dict):
                for key in [k for k in sessions if k[0] == session_id]:
                    sessions.pop(key, None)
        if project_id is not None:
            policies = cache.get("project_policies")
            if isinstance(policies, dict):
                policies.pop(project_id, None)
            projects = cache.get("projects")
            if isinstance(projects, dict):
                projects.pop(project_id, None)
            bindings = cache.get("role_bindings")
            if isinstance(bindings, dict):
                for key in [k for k in bindings if k[0] == project_id]:
                    bindings.pop(key, None)
            delegations = cache.get("delegations")
            if isinstance(delegations, dict):
                for key, row in list(delegations.items()):
                    if row.get("project_id") == project_id:
                        delegations.pop(key, None)
        if delegation_id is not None:
            delegations = cache.get("delegations")
            if isinstance(delegations, dict):
                delegations.pop(delegation_id, None)

    def __enter__(self) -> Self:
        if self._context is not None:
            raise RuntimeError("unit_of_work_already_active")
        context = self._engine.begin()
        try:
            self._connection = context.__enter__()
        except SQLAlchemyError:
            raise DatabaseFailure("database_unavailable") from None
        self._context = context
        self._auth_cache = {}
        self._trace_depth = begin_transaction_trace()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._context is None:
            raise RuntimeError("unit_of_work_not_active")
        trace_depth = self._trace_depth
        committed = False
        try:
            self._context.__exit__(exc_type, exc, traceback)
            committed = exc_type is None
        except SQLAlchemyError:
            code = "database_commit_unconfirmed" if exc is None else "database_rollback_failed"
            raise DatabaseFailure(code) from None
        finally:
            self._trace_depth = None
            if committed:
                commit_transaction_trace(trace_depth)
            else:
                rollback_transaction_trace(trace_depth)
            self._auth_cache.clear()
            self._context = None
            self._connection = None
        if isinstance(exc, SQLAlchemyError):
            raise DatabaseFailure("database_operation_failed") from None


def require_transaction(connection: Connection) -> None:
    if not connection.in_transaction():
        raise RuntimeError("caller_owned_transaction_required")
