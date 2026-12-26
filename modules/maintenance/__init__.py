"""环境日常维护模块：独立重启、在线备份、数据恢复与统一远端分派。"""

from importlib import import_module

from modules.maintenance.conflicts import (
    active_maintenance_operation,
    backup_unconfirmed,
    environment_operation_conflict,
    maintenance_unconfirmed,
    restart_unconfirmed,
    restore_unconfirmed,
)
from modules.maintenance.tables import (
    environment_backups,
    environment_restarts,
    environment_restores,
)

_LAZY_EXPORTS = {
    "poll_maintenance_work": ("modules.maintenance.application", "poll_maintenance_work"),
    "query_maintenance_operation_status": ("modules.maintenance.application", "query_maintenance_operation_status"),
    "approve_backup": ("modules.maintenance.backups", "approve_backup"),
    "approve_restore": ("modules.maintenance.backups", "approve_restore"),
    "backup_view": ("modules.maintenance.backups", "backup_view"),
    "create_backup": ("modules.maintenance.backups", "create_backup"),
    "create_restore": ("modules.maintenance.backups", "create_restore"),
    "delete_backup": ("modules.maintenance.backups", "delete_backup"),
    "list_backups": ("modules.maintenance.backups", "list_backups"),
    "list_restores": ("modules.maintenance.backups", "list_restores"),
    "restore_view": ("modules.maintenance.backups", "restore_view"),
    "issue_backup_permit": ("modules.maintenance.backup_remote", "issue_backup_permit"),
    "issue_restore_permit": ("modules.maintenance.backup_remote", "issue_restore_permit"),
    "poll_backup_or_restore": ("modules.maintenance.backup_remote", "poll_backup_or_restore"),
    "report_backup_result": ("modules.maintenance.backup_remote", "report_backup_result"),
    "report_restore_result": ("modules.maintenance.backup_remote", "report_restore_result"),
    "approve_restart": ("modules.maintenance.restarts", "approve_restart"),
    "create_restart": ("modules.maintenance.restarts", "create_restart"),
    "current_plan": ("modules.maintenance.restarts", "current_plan"),
    "get_restart": ("modules.maintenance.restarts", "get_restart"),
    "list_restarts": ("modules.maintenance.restarts", "list_restarts"),
    "quick_approve_restart": ("modules.maintenance.restarts", "quick_approve_restart"),
    "restart_view": ("modules.maintenance.restarts", "restart_view"),
    "issue_restart": ("modules.maintenance.restart_remote", "issue_restart"),
    "pending_restarts": ("modules.maintenance.restart_remote", "pending_restarts"),
    "report_restart": ("modules.maintenance.restart_remote", "report_restart"),
}


def __getattr__(name: str):
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


__all__ = [
    "active_maintenance_operation",
    "backup_unconfirmed",
    "environment_backups",
    "environment_operation_conflict",
    "environment_restarts",
    "environment_restores",
    "maintenance_unconfirmed",
    "restart_unconfirmed",
    "restore_unconfirmed",
    *_LAZY_EXPORTS,
]
