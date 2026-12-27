"""提交后环境与宿主机等待者唤醒请求数据结构及钩子转发入口。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from modules.workflow.hooks import call_hook

WakeTriggerKind = Literal[
    "observation",
    "host_capacity_released",
    "config_updated",
    "emergency_handed_back",
    "restore_finished",
    "executor_reconciled",
    "deployment_cancelled",
    "deployment_stopped",
    "backup_finished",
    "restart_finished",
]

VALID_WAKE_TRIGGER_KINDS = frozenset({
    "observation",
    "host_capacity_released",
    "config_updated",
    "emergency_handed_back",
    "restore_finished",
    "executor_reconciled",
    "deployment_cancelled",
    "deployment_stopped",
    "backup_finished",
    "restart_finished",
})


@dataclass(frozen=True, slots=True)
class EnvironmentWakeRequest:
    project_id: str
    binding_id: str
    trigger_kind: WakeTriggerKind
    trigger_id: str
    wake_deliveries: bool = True
    wake_incidents: bool = True


@dataclass(frozen=True, slots=True)
class HostCapacityWakeRequest:
    host_id: str
    trigger_id: str


WakeRequest = EnvironmentWakeRequest | HostCapacityWakeRequest


def wake_environment_waiters(
    engine,
    project_id: str,
    binding_id: str,
    *,
    trigger_kind: WakeTriggerKind,
    trigger_id: str,
    client,
    wake_deliveries: bool = True,
    wake_incidents: bool = True,
) -> int:
    """触发已注册的环境等待者唤醒处理器。"""
    if client is None:
        return 0
    return int(call_hook(
        "orchestration.wake_environment_waiters",
        engine,
        project_id,
        binding_id,
        trigger_kind=trigger_kind,
        trigger_id=trigger_id,
        client=client,
        wake_deliveries=wake_deliveries,
        wake_incidents=wake_incidents,
        default=0,
    ))


def wake_host_capacity_waiters(
    engine,
    host_id: str,
    *,
    trigger_id: str,
    client,
) -> int:
    """触发已注册的宿主机容量等待者唤醒处理器。"""
    if client is None or not host_id:
        return 0
    return int(call_hook(
        "orchestration.wake_host_capacity_waiters",
        engine,
        host_id,
        trigger_id=trigger_id,
        client=client,
        default=0,
    ))


def run_post_commit_wakes(engine, wakes: Sequence[WakeRequest], *, client) -> int:
    """在外层事务提交释放行锁后，转发执行全部已登记唤醒请求。"""
    if client is None or not wakes:
        return 0
    return int(call_hook("orchestration.run_post_commit_wakes", engine, wakes, client=client, default=0))
