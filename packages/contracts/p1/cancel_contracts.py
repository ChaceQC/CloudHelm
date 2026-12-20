"""部署取消申请和原执行器核对后的停止记录。"""

from typing import Literal

from pydantic import Field

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p1.delivery_records import EnvironmentState


class CancelDeploymentRequest(Contract):
    plan_digest: Digest
    expected_control_revision: Revision


class DeploymentCancellation(Contract):
    command_id: Identifier
    operation_id: Identifier
    plan_digest: Digest
    control_revision: Revision
    status: Literal["cancel_requested", "stopped"]
    code: Identifier


class RemoteStopQuery(Contract):
    operation_id: Identifier
    plan_digest: Digest


class RemoteStopReceipt(RemoteStopQuery):
    control_revision: Revision
    executor_instance: Identifier
    generation: Revision
    closed_grant_ids: tuple[Identifier, ...] = Field(max_length=16 * 65)
    result_digests: dict[Identifier, Digest] = Field(max_length=16)
    state: EnvironmentState
    observed_at: UtcTimestamp
