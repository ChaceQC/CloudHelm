"""编排域钩子注册：为下层工作流与执行回调提供自动推进、部署分析和唤醒入口。"""

from __future__ import annotations

from modules.orchestration.autopilot_completion import (
    enqueue_after_cleanup_in_uow,
    enqueue_after_human_test_in_uow,
)
from modules.orchestration.deployment_analysis import authorize_analysis
from modules.orchestration.deployment_results import read_selected
from modules.orchestration.deployment_rework import should_enqueue_deployment_triage
from modules.orchestration.development_workflow import enqueue_after_agent_run_in_uow
from modules.orchestration.waking import (
    run_post_commit_wakes,
    wake_environment_waiters,
    wake_host_capacity_waiters,
)
from modules.workflow.hooks import register_hook


def register_orchestration_hooks() -> None:
    """注册编排域对外提供的命名钩子。"""
    register_hook("orchestration.authorize_deployment_analysis", authorize_analysis)
    register_hook("orchestration.enqueue_after_agent_run_in_uow", enqueue_after_agent_run_in_uow)
    register_hook("orchestration.enqueue_after_cleanup_in_uow", enqueue_after_cleanup_in_uow)
    register_hook("orchestration.enqueue_after_human_test_in_uow", enqueue_after_human_test_in_uow)
    register_hook("orchestration.read_deployment_selected", read_selected)
    register_hook("orchestration.run_post_commit_wakes", run_post_commit_wakes)
    register_hook("orchestration.should_enqueue_deployment_triage", should_enqueue_deployment_triage)
    register_hook("orchestration.wake_environment_waiters", wake_environment_waiters)
    register_hook("orchestration.wake_host_capacity_waiters", wake_host_capacity_waiters)
