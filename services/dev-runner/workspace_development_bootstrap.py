"""通用开发容器启动命令辅助函数。"""

from __future__ import annotations

from .workspace_development_inputs import ResolvedDevService


def idle_dev_command() -> list[str]:
    """保持开发容器常驻并在收到 SIGTERM/SIGINT 时立即退出。"""
    return ["sh", "-c", "trap 'exit 0' TERM INT; while :; do sleep 3600 & wait $!; done"]


def service_command(service: ResolvedDevService) -> list[str] | None:
    """按服务类型返回容器启动命令：显式命令优先，纯中间件沿用镜像默认入口，开发容器常驻。"""
    if service.command:
        return list(service.command)
    if service.mount_workspace:
        return idle_dev_command()
    return None
