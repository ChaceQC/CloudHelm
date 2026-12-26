"""The model can call only routes explicitly supplied by the application."""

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


class GatewayFailure(Exception):
    """A fixed code, without the route's exception or input."""


class ToolGateway:
    def __init__(self, routes: Mapping[str, Route], admit_tool: ToolAdmission, *,
                 protocol_revision: AgentToolProtocolRevision):
        self._routes = dict(routes)
        self._admit_tool = admit_tool
        self._protocol_revision = protocol_revision

    async def _invoke(self, name: str, arguments: Any, tool_call_id: str) -> Any:
        try:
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

        def register(declaration: NamedToolDeclaration) -> Tool[Any]:
            # The SDK validates the flat parameter model. Inspect the original batch so even an
            # unknown tool or a call whose arguments failed validation can block its peers.
            async def invoke_named(ctx: RunContext[Any], arguments: declaration.parameters) -> Any:
                response = next(message for message in reversed(ctx.messages) if isinstance(message, ModelResponse))
                calls = response.tool_calls
                if len(calls) > 8:
                    raise ModelRetry("Read-only batches allow at most 8 calls.")
                if len(calls) > 1 and any(call.tool_name not in read_only_names for call in calls):
                    raise ModelRetry("Write, submit, or await in a separate tool batch; only known read-only tools may be batched.")
                return await self._invoke(declaration.action, arguments, ctx.tool_call_id)

            return Tool(invoke_named, name=declaration.model_name, description=declaration.description,
                        sequential=True)

        return [register(declaration) for declaration in available]
