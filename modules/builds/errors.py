"""构建模块边界错误定义，只暴露固定错误码，不泄露驱动、路径或进程细节。"""

from modules.collaboration.errors import TaskBoundaryError


class BuildBoundaryError(TaskBoundaryError):
    pass
