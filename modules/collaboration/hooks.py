"""协作域钩子注册：为返工检查、合并后回调与运行反馈提供统一入口。"""

from __future__ import annotations

from modules.collaboration.engineering_operations import enqueue_cancellation_if_ready
from modules.collaboration.repair_source import register_task_commit
from modules.collaboration.rework import receive_feedback_in_uow, receive_run_feedback_in_uow
from modules.collaboration.rework_resolution import resolution_is_current
from modules.collaboration.rework_sources import human_rework_composition
from modules.workflow.hooks import register_hook


def register_collaboration_hooks() -> None:
    """注册协作域对外提供的命名钩子。"""
    register_hook("collaboration.enqueue_cancellation_if_ready", enqueue_cancellation_if_ready)
    register_hook("collaboration.human_rework_composition", human_rework_composition)
    register_hook("collaboration.receive_feedback_in_uow", receive_feedback_in_uow)
    register_hook("collaboration.receive_run_feedback_in_uow", receive_run_feedback_in_uow)
    register_hook("collaboration.register_task_commit", register_task_commit)
    register_hook("collaboration.rework_resolution_is_current", resolution_is_current)
