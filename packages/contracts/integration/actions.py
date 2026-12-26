"""GitHub Actions（含 GitHub Enterprise / 自建代理与自定义输入映射）契约。"""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, field_validator

from packages.contracts.common.primitives import Contract, Identifier, Revision

API_VERSION = "2022-11-28"
DEFAULT_API_BASE_URL = "https://api.github.com"
REQUEST_TIMEOUT_SECONDS = 5
MAX_LOOKUPS = 3
LOOKUP_INTERVAL_SECONDS = 1
MAX_RUNS = 100

ActionsRunId = Annotated[int, Field(strict=True, gt=0, le=9007199254740991)]
CorrelationId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
RunStatus = Literal["queued", "in_progress", "completed", "waiting", "requested", "pending"]
RunConclusion = Literal["action_required", "cancelled", "failure", "neutral", "skipped",
                        "stale", "success", "timed_out", "startup_failure"]


def normalize_actions_api_base_url(value: str) -> str:
    trimmed = value.strip().rstrip("/")
    parsed = urlsplit(trimmed)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("actions_api_base_url_invalid")
    if parsed.scheme == "https":
        return trimmed
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return trimmed
    raise ValueError("actions_api_base_url_invalid")


class ActionsTarget(Contract):
    repository: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")
    workflow_id: int = Field(strict=True, gt=0, le=9007199254740991)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    api_base_url: str = Field(default=DEFAULT_API_BASE_URL, min_length=8, max_length=512)
    ref: str | None = Field(default=None, min_length=1, max_length=255)
    correlation_input: str | None = Field(default="cloudhelm_id", min_length=1, max_length=64)
    title_prefix: str | None = Field(default="CloudHelm ", max_length=80)
    inputs: dict[str, str] = Field(default_factory=dict, max_length=32)

    @field_validator("repository")
    @classmethod
    def external_repository(cls, value: str) -> str:
        if value.lower() == "chaceqc/cloudhelm":
            raise ValueError("cloudhelm_ci_excluded")
        return value

    @field_validator("api_base_url")
    @classmethod
    def check_api_base_url(cls, value: str) -> str:
        return normalize_actions_api_base_url(value)

    @field_validator("ref")
    @classmethod
    def check_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or any(ch in cleaned for ch in (" ", "\t", "\r", "\n", "..", "\\")):
            raise ValueError("actions_ref_invalid")
        return cleaned

    @field_validator("inputs")
    @classmethod
    def check_inputs(cls, value: dict[str, str]) -> dict[str, str]:
        for key, item in value.items():
            if not key or len(key) > 64 or len(item) > 512 or "\x00" in key or "\x00" in item:
                raise ValueError("actions_input_invalid")
        return value


class ActionsResult(Contract):
    """matched 表示找到了对应的运行记录，执行结果单看 status 和 conclusion。"""

    state: Literal["matched", "unverified", "rejected", "manual_review"]
    reason: Literal["matched", "read_credential", "dispatch_credential", "tag_unavailable",
                    "tag_mismatch", "ref_unavailable", "ref_mismatch", "dispatch_refused",
                    "lookup_failed", "lookup_limit", "multiple_runs", "missing_run",
                    "run_unavailable", "run_mismatch"]
    run_id: ActionsRunId | None = None
    status: RunStatus | None = None
    conclusion: RunConclusion | None = None


LOOKUP_TIMEOUT = (MAX_LOOKUPS + 1) * REQUEST_TIMEOUT_SECONDS + (MAX_LOOKUPS - 1) * LOOKUP_INTERVAL_SECONDS


class LinkActionsRun(Contract):
    run_id: ActionsRunId


class ActionsRequest(Contract):
    """刷新时使用原操作的目标，请求体为空对象。"""


class ActionsOperation(Contract):
    operation_id: Identifier
    project_id: Identifier
    action: Literal["link", "dispatch"]
    target: ActionsTarget
    correlation_id: CorrelationId | None
    run_id: ActionsRunId | None
    result: ActionsResult | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    revision: Revision = 1
    api_version: str = API_VERSION
    dispatch_limit: int = 1
    dispatch_timeout_seconds: int = LOOKUP_TIMEOUT + 2 * REQUEST_TIMEOUT_SECONDS
    lookup_timeout_seconds: int = LOOKUP_TIMEOUT

    def for_command(self, command_id: Identifier) -> "ActionsCommandResult":
        return ActionsCommandResult(command_id=command_id, **dict(self))


class ActionsCommandResult(ActionsOperation):
    """刷新沿用操作编号，命令编号对应本次请求。"""

    command_id: Identifier


class ActionsOverview(Contract):
    target: ActionsTarget | None
    reason: Literal["ready", "not_configured", "invalid_configuration", "source_mismatch"]
    can_dispatch: bool
    operations: tuple[ActionsOperation, ...]
