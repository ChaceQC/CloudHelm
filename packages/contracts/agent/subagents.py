"""主会话动态派发、协作、等待、合并与取消子 Agent 的工具参数和状态模型。"""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from packages.contracts.agent.model_configs import ReasoningEffort
from packages.contracts.agent.model_usage import SafeIdentifier
from packages.contracts.agent.turns import AgentSessionState
from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.tasks.facts import WritableGlob

SubagentAccessMode = Literal["write_isolated", "read_only"]
SubagentBaseSource = Literal["task_base", "parent_current"]
SubagentAmount = Annotated[
    str, Field(pattern=r"^(0|[1-9][0-9]{0,18})(\.[0-9]{1,12})?$", max_length=32),
]


def _require_non_blank_text(value: str, error_code: str) -> str:
    trimmed = value.strip()
    if not trimmed or "\x00" in trimmed:
        raise ValueError(error_code)
    return trimmed


class AgentSpawnRequest(Contract):
    """派生一个新的子 Agent 会话，可选择独立写工作区或共享只读视角。"""

    title: Annotated[str, Field(min_length=1, max_length=160)]
    goal: Annotated[str, Field(min_length=1, max_length=4096)]
    access_mode: SubagentAccessMode
    writable_globs: tuple[WritableGlob, ...] = Field(default=(), max_length=128)
    base_from: SubagentBaseSource = "parent_current"
    model_name: SafeIdentifier | None = None
    reasoning_effort: ReasoningEffort | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        return _require_non_blank_text(value, "subagent_title_invalid")

    @field_validator("goal")
    @classmethod
    def check_goal(cls, value: str) -> str:
        return _require_non_blank_text(value, "subagent_goal_invalid")

    @model_validator(mode="after")
    def check_access_mode(self):
        if self.access_mode == "read_only" and self.writable_globs:
            raise ValueError("subagent_read_only_forbids_writable_globs")
        return self


class AgentSendRequest(Contract):
    """向已有的子 Agent 会话继续发送引导或排队消息。"""

    child_session_id: Identifier
    content: Annotated[str, Field(min_length=1, max_length=16384)]
    mode: Literal["steer", "queue"] = "queue"
    interrupt_streaming: StrictBool = False

    @field_validator("content")
    @classmethod
    def check_content(cls, value: str) -> str:
        return _require_non_blank_text(value, "subagent_message_content_invalid")

    @model_validator(mode="after")
    def check_interrupt_mode(self):
        if self.interrupt_streaming and self.mode != "steer":
            raise ValueError("subagent_interrupt_requires_steer")
        return self


class AgentStatusRequest(Contract):
    """查看单个指定子会话或当前全部子会话的运行状态。"""

    child_session_id: Identifier | None = None


class AgentWaitRequest(Contract):
    """等待一组子会话完成当前阶段，支持全部完成或任意一个完成即返回。"""

    child_session_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    mode: Literal["all", "any"] = "all"

    @model_validator(mode="after")
    def check_distinct_sessions(self):
        if len(set(self.child_session_ids)) != len(self.child_session_ids):
            raise ValueError("subagent_wait_duplicate_session_id")
        return self


class AgentIntegrateRequest(Contract):
    """把写代码子 Agent 在独立工作区里的改动合并回主工作区。"""

    child_session_id: Identifier


class AgentCancelRequest(Contract):
    """停止指定子 Agent 会话并释放其占用的工作区锁。"""

    child_session_id: Identifier
    reason: Annotated[str, Field(min_length=1, max_length=256)] | None = None

    @field_validator("reason")
    @classmethod
    def check_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _require_non_blank_text(value, "subagent_cancel_reason_invalid")


class SubagentSessionStatus(Contract):
    """子 Agent 会话的当前状态、工具活动、文件改动与费用摘要。"""

    session_id: Identifier
    parent_session_id: Identifier
    title: Annotated[str, Field(min_length=1, max_length=160)]
    access_mode: SubagentAccessMode
    state: AgentSessionState
    work_item_id: Identifier | None = None
    workspace_id: Identifier | None = None
    current_tool: Identifier | None = None
    changed_files: tuple[str, ...] = Field(default=(), max_length=256)
    last_activity_at: UtcTimestamp | None = None
    last_summary: Annotated[str, Field(max_length=1024)] | None = None
    known_calculated_cost: SubagentAmount | None = None
    effective_budget_cost: SubagentAmount | None = None


class SubagentConflictFile(Contract):
    """合并子 Agent 改动时发生冲突的文件路径及冲突片段。"""

    path: Annotated[str, Field(min_length=1, max_length=1024)]
    excerpt: Annotated[str, Field(max_length=8192)] = ""


class SubagentIntegrateResult(Contract):
    """把子 Agent 工作区改动三方合并回主工作区的结果。"""

    child_session_id: Identifier
    merged: StrictBool
    changed_files: tuple[str, ...] = Field(default=(), max_length=256)
    conflicts: tuple[SubagentConflictFile, ...] = Field(default=(), max_length=128)
    summary: Annotated[str, Field(min_length=1, max_length=2048)]

    @model_validator(mode="after")
    def check_conflicts(self):
        if self.merged and self.conflicts:
            raise ValueError("subagent_integrate_merged_with_conflicts")
        return self
