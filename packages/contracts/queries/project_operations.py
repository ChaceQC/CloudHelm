"""项目级操作列表与单操作直查契约，仅返回脱敏摘要与领域只读详情。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision
from packages.contracts.common.references import UtcTimestamp
from packages.contracts.queries.sync import CursorToken

ProjectOperationKind = Literal[
    "build",
    "workspace",
    "development",
    "source",
    "deployment",
    "source_push",
    "github_actions",
    "restart",
    "backup",
    "restore",
    "final_check",
    "release_check",
    "merge",
    "preview",
    "preview_stop",
    "storage",
    "runner_warmup",
]
ProjectOperationOwnerKind = Literal[
    "task",
    "human_test",
    "environment",
    "incident",
    "project",
]


class ProjectOperationSummary(Contract):
    operation_id: Identifier
    kind: ProjectOperationKind
    owner_kind: ProjectOperationOwnerKind
    owner_id: Identifier
    command_id: Identifier
    record_id: Identifier
    authorization_action: Identifier
    input_version: Identifier
    control_revision: Revision | None
    owner_name: Annotated[str, Field(max_length=160)] | None = None
    object_id: Identifier | None = None
    object_name: Annotated[str, Field(max_length=160)] | None = None
    task_id: Identifier | None = None
    delivery_id: Identifier | None = None
    action: Annotated[str, Field(max_length=64)] | None = None
    state: Annotated[str, Field(max_length=64)]
    code: Annotated[str, Field(max_length=128)] | None = None
    summary: Annotated[str, Field(max_length=512)] | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp | None = None


class ProjectOperationListView(Contract):
    items: tuple[ProjectOperationSummary, ...] = Field(default=(), max_length=100)
    next_cursor: CursorToken | None = None


class ProjectOperationDetailView(Contract):
    summary: ProjectOperationSummary
    detail: dict[str, Any]
