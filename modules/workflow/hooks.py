"""跨领域单向解耦钩子注册表入口（与底层 common.hooks 共用同一注册表）。"""

from __future__ import annotations

from modules.common.hooks import (
    call_hook,
    clear_hooks_for_test,
    emit_event,
    get_hook,
    register_hook,
    register_listener,
    require_hook,
)

__all__ = [
    "call_hook",
    "clear_hooks_for_test",
    "emit_event",
    "get_hook",
    "register_hook",
    "register_listener",
    "require_hook",
]
