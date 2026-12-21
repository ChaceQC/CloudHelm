"""环境版本核对结果。只保留修订号、服务标识和镜像摘要。"""

from typing import Literal

from packages.contracts.p0.decision_common import Contract, Identifier
from packages.contracts.p0.engineering_contracts import UtcTimestamp


class DriftDifference(Contract):
    service: str
    field: str
    expected: str | None
    actual: str | None


class DriftRecord(Contract):
    drift_id: Identifier
    binding_id: Identifier
    observation_id: Identifier
    observed_at: UtcTimestamp
    kind: Literal["planned", "partial", "unexpected", "matched"]
    differences: tuple[DriftDifference, ...]
