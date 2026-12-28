"""跨节点恢复盘点请求与目标机现场盘点契约。"""

from __future__ import annotations

from pydantic import StrictBool

from packages.contracts.common.primitives import Contract, Digest, Identifier, Revision
from packages.contracts.deployments.records import EnvironmentBinding, EnvironmentState


class TargetRequest(Contract):
    hub_incarnation: Identifier
    installation_id: Identifier
    bindings: tuple[EnvironmentBinding, ...]


class TargetInventory(Contract):
    request_digest: Digest
    installation_id: Identifier
    target_id: Identifier
    generation: Revision
    maintenance: StrictBool
    pending_maintenance: dict[Identifier, Digest | None]
    pending_operations: tuple[Identifier, ...]
    unexpected_bindings: tuple[Identifier, ...]
    states: dict[Identifier, EnvironmentState]
