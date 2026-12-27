"""维护域钩子注册：为交付域提供维护冲突检查与预授权变更后的维护操作拦截。"""

from __future__ import annotations

from modules.maintenance.conflicts import (
    active_maintenance_operation,
    cancel_pending_maintenance_on_preauth_change_in_uow,
    environment_operation_conflict,
)
from modules.workflow.hooks import register_hook


def register_maintenance_hooks() -> None:
    """注册维护域对外提供的命名钩子。"""
    register_hook("maintenance.active_maintenance_operation", active_maintenance_operation)
    register_hook(
        "maintenance.cancel_pending_maintenance_on_preauth_change_in_uow",
        cancel_pending_maintenance_on_preauth_change_in_uow,
    )
    register_hook("maintenance.environment_operation_conflict", environment_operation_conflict)
