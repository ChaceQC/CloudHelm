"""只允许就地重启已登记的便签后端，不接收命令、容器名或镜像地址。"""

from typing import Literal

from pydantic import Field, model_validator

from packages.contracts.p0.decision_common import Contract, Digest, Identifier, Revision
from packages.contracts.p0.engineering_contracts import UtcTimestamp
from packages.contracts.p0.permit_contracts import PermitBinding, StepPermit, TimeMapping
from packages.contracts.p1.delivery_records import EnvironmentBinding


class RestartRequest(Contract):
    incident_revision: Revision


class RestartApproval(Contract):
    plan_digest: Digest


class QuickApproveRestartRequest(Contract):
    incident_revision: Revision | None = None


class RestartPlan(Contract):
    incident_id: Identifier
    incident_revision: Revision
    binding: EnvironmentBinding
    deployment_id: Identifier
    environment_revision: Revision
    release_id: Identifier
    config_revision_id: Identifier
    database_revision: Identifier
    service: Literal["backend"] = "backend"
    loaded_image_id: Digest
    backend_state: Literal["running", "stopped"]
    observation_id: Identifier
    state_digest: Digest
    executor_instance: Identifier
    generation: Revision
    policy_revision: Revision
    authorization_revision: Revision
    expires_at: UtcTimestamp
    impact: str = "重启期间便签读写会短暂中断。沿用原容器和镜像，前端和数据库保持运行。"


class RestartJob(Contract):
    operation_id: str = Field(pattern=r"^restart-[0-9a-f]{32}$")
    plan_digest: Digest
    plan: RestartPlan
    # 已发过许可的操作只能按原编号查结果。
    grant_id: Identifier | None = None

    @model_validator(mode="after")
    def check_digest(self):
        from modules.delivery.release_recipe import delivery_digest

        if delivery_digest(self.plan) != self.plan_digest:
            raise ValueError("restart_plan_digest_mismatch")
        return self


class RestartPermitRequest(Contract):
    operation_id: Identifier
    plan_digest: Digest
    mapping: TimeMapping
    actual_state_digest: Digest
    container_digest: Digest
    before_digest: Digest

    def binding(self, plan: RestartPlan) -> PermitBinding:
        from modules.delivery.release_recipe import delivery_digest

        return PermitBinding(operation_id=self.operation_id, plan_digest=self.plan_digest,
            step_id="restart_backend", input_digest=delivery_digest(self), executor_instance=plan.executor_instance,
            hub_incarnation=self.mapping.hub_incarnation, generation=plan.generation,
            environment_execution_id=self.operation_id, environment_config_revision_id=plan.config_revision_id,
            expected_environment_revision_id="environment-" + str(plan.environment_revision),
            control_revision=plan.incident_revision, authorization_revision=plan.authorization_revision,
            predecessor_results_digest=delivery_digest([]), actual_state_digest=plan.state_digest)


class RestartPermit(Contract):
    grant: StepPermit | None


class RestartResult(Contract):
    operation_id: Identifier
    plan_digest: Digest
    grant_id: Identifier | None
    executor_instance: Identifier
    generation: Revision
    status: Literal["succeeded", "unknown", "not_started"]
    observed_at: UtcTimestamp
    container_digest: Digest | None = None
    before_digest: Digest | None = None
    after_digest: Digest | None = None
    loaded_image_id: Digest | None = None


class RestartOperation(RestartJob):
    incident_id: Identifier
    command_id: Identifier
    requested_by: Identifier
    created_at: UtcTimestamp
    approval_command_id: Identifier | None = None
    approved_by: Identifier | None = None
    approved_at: UtcTimestamp | None = None
    status: Literal["pending", "approved", "expired", "invalidated", "issued", "unknown", "succeeded", "not_started"]
    result: RestartResult | None = None
    revision: Revision = 1


class RestartList(Contract):
    items: tuple[RestartOperation, ...]
    can_request: bool
    can_approve: bool
