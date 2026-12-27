"""临时库里每台独立演练节点单独使用一个宿主资源池。"""

from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.execution.registry import register_pool_in_uow

register_all_hooks()
from packages.contracts.deployments.records import TargetRegistration
from packages.contracts.execution.protocol import PoolRegistration
from packages.contracts.execution.resources import HostResourcePool, ResourceVector


def register_target_pool(uow: UnitOfWork, target: TargetRegistration) -> None:
    pool = HostResourcePool(
        host_resource_pool_id=f"pool-{target.physical_host_id}", physical_host_id=target.physical_host_id,
        executor_instance_ids=(target.executor_instance,), capacity_revision=1,
        configured_budget=target.capacity, measured_allocatable_capacity=target.capacity,
        unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref="fixture-host", capacity_evidence_ref="fixture-capacity",
        group_limits_evidence_ref="fixture-limits",
    )
    register_pool_in_uow(uow, PoolRegistration(pool=pool, hub_incarnation="fixture-hub", resource_generation=1))
