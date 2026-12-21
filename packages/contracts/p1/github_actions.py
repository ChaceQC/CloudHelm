"""GitHub Actions 首批支持的目标和关联结果。"""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from packages.contracts.p0.decision_common import Contract

API_VERSION = "2022-11-28"
REQUEST_TIMEOUT_SECONDS = 5
MAX_LOOKUPS = 3
LOOKUP_INTERVAL_SECONDS = 1
MAX_RUNS = 100

ActionsRunId = Annotated[int, Field(strict=True, gt=0, le=9007199254740991)]
CorrelationId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
RunStatus = Literal["queued", "in_progress", "completed", "waiting", "requested", "pending"]
RunConclusion = Literal["action_required", "cancelled", "failure", "neutral", "skipped",
                        "stale", "success", "timed_out", "startup_failure"]


class ActionsTarget(Contract):
    repository: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")
    workflow_id: int = Field(strict=True, gt=0, le=9007199254740991)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")

    @field_validator("repository")
    @classmethod
    def external_repository(cls, value: str) -> str:
        if value.lower() == "chaceqc/cloudhelm":
            raise ValueError("cloudhelm_ci_excluded")
        return value


class ActionsResult(Contract):
    """matched 表示找到了对应的运行记录，执行结果单看 status 和 conclusion。"""

    state: Literal["matched", "unverified", "rejected", "manual_review"]
    reason: Literal["matched", "read_credential", "dispatch_credential", "tag_unavailable",
                    "tag_mismatch", "dispatch_refused", "lookup_failed", "lookup_limit",
                    "multiple_runs", "missing_run", "run_unavailable", "run_mismatch"]
    run_id: ActionsRunId | None = None
    status: RunStatus | None = None
    conclusion: RunConclusion | None = None
