"""工具网关：仅暴露应用显式注册的工具，支持只读工具并发并维持写操作串行。"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic_ai import RunContext, Tool
from pydantic_ai.exceptions import CallDeferred, ModelRetry
from pydantic_ai.messages import ModelResponse

from packages.contracts.agent.tool_protocol import (
    AgentToolProtocolRevision,
    NAMED_TOOL_PROTOCOLS,
    NamedToolDeclaration,
)


Route = Callable[[Any, str], Awaitable[Any]]
ToolAdmission = Callable[[str], Awaitable[None]]

MAX_READ_ONLY_BATCH = 8
WORKSPACE_EDIT_TOOL_NAMES = frozenset({
    "workspace_create_file",
    "workspace_apply_patch",
    "workspace_delete_file",
})
BATCH_SEQUENTIAL_TOOL_NAMES = frozenset({"agent_spawn"})


class GatewayFailure(Exception):
    """对外只暴露稳定错误码，不透传底层异常或输入明文。"""


class ToolGateway:
    def __init__(
        self,
        routes: Mapping[str, Route],
        admit_tool: ToolAdmission,
        *,
        protocol_revision: AgentToolProtocolRevision,
        admit_semaphore: asyncio.Semaphore | None = None,
    ):
        self._routes = dict(routes)
        self._admit_tool = admit_tool
        self._protocol_revision = protocol_revision
        self._admit_semaphore = admit_semaphore

    def _resolve_admit_semaphore(self) -> asyncio.Semaphore:
        if self._admit_semaphore is None:
            self._admit_semaphore = asyncio.Semaphore(1)
        return self._admit_semaphore

    async def _invoke(self, name: str, arguments: Any, tool_call_id: str) -> Any:
        try:
            async with self._resolve_admit_semaphore():
                await self._admit_tool(name)
        except Exception as error:
            if getattr(error, "_stop_run", False) and getattr(error, "code", None) in {
                "agent_run_cancelled", "agent_run_deadline_exceeded",
            }:
                raise GatewayFailure(error.code) from None
            raise GatewayFailure("tool_admission_denied") from None
        try:
            return await self._routes[name](arguments, tool_call_id)
        except (CallDeferred, ModelRetry, GatewayFailure):
            raise
        except Exception as error:
            if getattr(error, "_stop_run", False):
                code = getattr(error, "code", None)
                if code in {"agent_run_cancelled", "agent_run_deadline_exceeded"}:
                    raise GatewayFailure(code) from None
                raise GatewayFailure("tool_admission_denied") from None
            raise GatewayFailure("tool_execution_failed") from None

    def tools(self) -> list[Tool[Any]]:
        available = [tool for tool in NAMED_TOOL_PROTOCOLS[self._protocol_revision] if tool.action in self._routes]
        read_only_names = {tool.model_name for tool in available if tool.read_only}
        read_or_edit_names = read_only_names | {
            tool.model_name for tool in available if tool.model_name in WORKSPACE_EDIT_TOOL_NAMES
        }
        batch_sequential_names = {
            tool.model_name for tool in available if tool.model_name in BATCH_SEQUENTIAL_TOOL_NAMES
        }

        def register(declaration: NamedToolDeclaration) -> Tool[Any]:
            # 检查本轮完整工具批次：允许纯只读并发、只读与工作区文件写混合（经 barrier 按序落盘），
            # 以及同批多个 agent_spawn 按序执行；沙箱、提交候选、构建和等待工具必须单独调用。
            async def invoke_named(ctx: RunContext[Any], arguments: declaration.parameters) -> Any:
                response = next(message for message in reversed(ctx.messages) if isinstance(message, ModelResponse))
                calls = response.tool_calls
                if len(calls) > MAX_READ_ONLY_BATCH:
                    raise ModelRetry(f"单轮最多批量调用 {MAX_READ_ONLY_BATCH} 个工具，请分批执行。")
                if len(calls) > 1:
                    all_read_only = all(call.tool_name in read_only_names for call in calls)
                    all_read_or_edit = all(call.tool_name in read_or_edit_names for call in calls)
                    all_batch_spawn = bool(batch_sequential_names) and all(
                        call.tool_name in batch_sequential_names for call in calls
                    )
                    if not (all_read_only or all_read_or_edit or all_batch_spawn):
                        raise ModelRetry(
                            "沙箱执行、提交候选、构建和等待等工具不能与其他工具合并调用，请单独发起；"
                            "只读工具、工作区文件写工具（create/patch/delete）或同批多个 agent_spawn 可合并调用。"
                        )
                return await self._invoke(declaration.action, arguments, ctx.tool_call_id)

            return Tool(
                invoke_named,
                name=declaration.model_name,
                description=declaration.description,
                sequential=not declaration.read_only,
            )

        return [register(declaration) for declaration in available]
