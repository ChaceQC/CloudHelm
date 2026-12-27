"""查询域钩子注册：为协作视图提供任务阶段推导入口。"""

from __future__ import annotations

from modules.queries.task_stage import derive_task_stage
from modules.workflow.hooks import register_hook


def register_queries_hooks() -> None:
    """注册查询域对外提供的命名钩子。"""
    register_hook("queries.derive_task_stage", derive_task_stage)
