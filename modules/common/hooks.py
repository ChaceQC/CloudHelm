"""跨领域单向解耦钩子注册表内核。

下层领域模块只通过本注册表调用命名钩子，不反向导入上层业务域或运行时服务模块；
进程启动或测试初始化时由顶层装配模块集中注册全部钩子处理器。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_HOOKS: dict[str, Callable[..., Any]] = {}
_LISTENERS: dict[str, list[Callable[..., Any]]] = {}


def register_hook(name: str, handler: Callable[..., Any]) -> None:
    """注册单个命名钩子处理器，同名重复注册会更新为最新实现。"""
    _HOOKS[name] = handler


def get_hook(name: str) -> Callable[..., Any] | None:
    """读取已注册的命名钩子，未注册时返回 None。"""
    return _HOOKS.get(name)


def require_hook(name: str, *, missing_error: str = "workflow_hook_not_registered") -> Callable[..., Any]:
    """读取必需的命名钩子，未注册时直接抛出 RuntimeError。"""
    handler = _HOOKS.get(name)
    if handler is None:
        raise RuntimeError(f"{missing_error}:{name}")
    return handler


def call_hook(name: str, *args: Any, default: Any = None, **kwargs: Any) -> Any:
    """调用可选命名钩子；未注册时返回 default。"""
    handler = _HOOKS.get(name)
    if handler is None:
        return default
    return handler(*args, **kwargs)


def register_listener(event_name: str, handler: Callable[..., Any]) -> None:
    """为指定事件追加监听器并按函数对象去重。"""
    bucket = _LISTENERS.setdefault(event_name, [])
    if handler not in bucket:
        bucket.append(handler)


def emit_event(event_name: str, *args: Any, **kwargs: Any) -> list[Any]:
    """在当前调用上下文按注册顺序同步触发全部监听器。"""
    return [handler(*args, **kwargs) for handler in _LISTENERS.get(event_name, ())]


def clear_hooks_for_test() -> None:
    """供隔离测试清空全部钩子与监听器。"""
    _HOOKS.clear()
    _LISTENERS.clear()
