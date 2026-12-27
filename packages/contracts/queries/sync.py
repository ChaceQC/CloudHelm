"""项目级同步事件流与分页游标契约。"""

from typing import Annotated, Literal

from pydantic import Field

from packages.contracts.common.primitives import Contract, Identifier, Revision

SYNC_SCHEMA = "sync-r1"
CursorToken = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,180}$")]
SyncDomain = Literal[
    "overview",
    "inbox",
    "tasks",
    "merge_queue",
    "releases",
    "deployments",
    "environments",
    "incidents",
    "operations",
    "deliveries",
    "project",
    "actions",
]


class SyncEvent(Contract):
    cursor: Revision
    event_id: Identifier
    project_id: Identifier
    aggregate_kind: Identifier
    aggregate_id: Identifier
    aggregate_version: Revision
    event_type: Identifier
    schema_version: Identifier
    affected_domains: tuple[SyncDomain, ...] = ()
    affected_binding_ids: tuple[Identifier, ...] = ()


class SyncBatch(Contract):
    schema_revision: Literal["sync-r1"] = SYNC_SCHEMA
    stream_id: Identifier
    cursor: Revision
    events: tuple[SyncEvent, ...] = Field(max_length=32)
