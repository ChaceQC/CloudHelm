"""项目级独立源码验证（只测试）请求与视图契约。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue, field_validator, model_validator

from packages.contracts.common.primitives import Contract, Identifier
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.releases.build_requests import validate_build_args

SOURCE_VERIFICATION_SCHEMA = "source-verification-r1"

SourceVerificationMode = Literal["acceptance", "commands", "ai_review"]
SourceVerificationStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]


class StartSourceVerificationRequest(Contract):
    """对已登记的只读源码版本发起独立验证（验收、自定义命令或只读 AI 审查）。"""

    source_revision_id: Identifier
    mode: SourceVerificationMode = "acceptance"
    commands: tuple[str, ...] = Field(default=(), max_length=16)
    prompt: str | None = Field(default=None, max_length=4096)
    model_config_id: Identifier | None = None
    build_args: dict[str, str] = Field(default_factory=dict, max_length=32)

    @field_validator("commands")
    @classmethod
    def check_commands(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in values:
            if not isinstance(item, str):
                raise ValueError("source_verification_command_invalid")
            stripped = item.strip()
            if not stripped or len(stripped) > 1024 or any(ch in stripped for ch in ("\x00", "\r", "\n")):
                raise ValueError("source_verification_command_invalid")
            cleaned.append(stripped)
        return tuple(cleaned)

    @field_validator("prompt")
    @classmethod
    def check_prompt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("source_verification_prompt_invalid")
        stripped = value.strip()
        return stripped or None

    @field_validator("build_args")
    @classmethod
    def check_build_args(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_build_args(value)

    @model_validator(mode="after")
    def check_mode_requirements(self):
        if self.mode == "commands" and not self.commands:
            raise ValueError("source_verification_commands_required")
        if self.mode != "commands" and self.commands:
            raise ValueError("source_verification_commands_forbidden")
        return self


class SourceVerificationView(Contract):
    """单条独立源码验证记录视图。"""

    verification_id: Identifier
    project_id: Identifier
    source_id: Identifier
    source_revision_id: Identifier
    mode: SourceVerificationMode
    status: SourceVerificationStatus
    commands: tuple[str, ...] = Field(default=(), max_length=16)
    prompt: str | None = Field(default=None, max_length=4096)
    build_operation_id: Identifier | None = None
    acceptance_id: Identifier | None = None
    delivery_id: Identifier | None = None
    summary: dict[str, JsonValue] = Field(default_factory=dict)
    output_markdown: str | None = None
    error_code: Identifier | None = None
    command_id: Identifier
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    finished_at: UtcTimestamp | None = None


class SourceVerificationListView(Contract):
    items: tuple[SourceVerificationView, ...] = Field(default=(), max_length=128)
