"""从后台推进运行时上下文解析任务应用实例。"""

from __future__ import annotations

from modules.collaboration.application import TaskApplication
from modules.workflow.autopilot import AutopilotContext


def task_app(ctx: AutopilotContext) -> TaskApplication:
    """返回运行时绑定的任务应用实例，未注入时按上下文引擎临时构造。"""
    runtime = ctx.runtime
    return runtime.tasks or TaskApplication(runtime.engine, runtime.control_engine, runtime.client)
