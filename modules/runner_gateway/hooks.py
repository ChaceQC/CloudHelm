"""Runner 网关域钩子注册：提供资源操作锁校验与远端节点检查分派能力。"""

from __future__ import annotations

from modules.runner_gateway.node_checks import (
    NodeChecks,
    node_runner,
    recover_node_check,
    verification_stopped,
)
from modules.runner_gateway.operation_access import (
    lock_resource_operation,
    require_resource_progress,
)
from modules.workflow.hooks import register_hook


def register_runner_gateway_hooks() -> None:
    """注册 Runner 网关域对外提供的命名钩子。"""
    register_hook("runner_gateway.create_node_checks", NodeChecks)
    register_hook("runner_gateway.lock_resource_operation", lock_resource_operation)
    register_hook("runner_gateway.node_runner", node_runner)
    register_hook("runner_gateway.recover_node_check", recover_node_check)
    register_hook("runner_gateway.require_resource_progress", require_resource_progress)
    register_hook("runner_gateway.verification_stopped", verification_stopped)
