"""顶层业务域钩子统一装配入口。

由服务端入口、独立 HTTP 门户和测试夹具在启动时显式调用 `register_all_hooks()`，
按从低层到高层的顺序注册全部跨领域单向钩子；底层 `common.hooks` 与 `workflow.hooks`
绝不反向导入本模块。重复调用保持幂等，且不会覆盖外部运行时额外注册的钩子。
"""

from __future__ import annotations

from modules.agent_runtime.hooks import register_agent_runtime_hooks
from modules.collaboration.hooks import register_collaboration_hooks
from modules.delivery.hooks import register_delivery_hooks
from modules.integration.hooks import register_integration_hooks
from modules.maintenance.hooks import register_maintenance_hooks
from modules.operations.hooks import register_operations_hooks
from modules.orchestration.hooks import register_orchestration_hooks
from modules.projects.hooks import register_projects_hooks
from modules.queries.hooks import register_queries_hooks
from modules.releases.hooks import register_releases_hooks
from modules.runner_gateway.hooks import register_runner_gateway_hooks
from modules.sandboxes.hooks import register_sandboxes_hooks
from modules.workspaces.hooks import register_workspaces_hooks


def register_all_hooks() -> None:
    """幂等注册全部 13 个业务域对外提供的跨领域命名钩子。"""
    register_projects_hooks()
    register_workspaces_hooks()
    register_integration_hooks()
    register_sandboxes_hooks()
    register_agent_runtime_hooks()
    register_collaboration_hooks()
    register_releases_hooks()
    register_delivery_hooks()
    register_maintenance_hooks()
    register_runner_gateway_hooks()
    register_operations_hooks()
    register_orchestration_hooks()
    register_queries_hooks()
