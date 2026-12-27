"""本地 Runner 宿主配置与资源请求测试夹具。"""

from importlib import import_module

from modules.bootstrap_hooks import register_all_hooks
from packages.contracts.execution.protocol import PoolRegistration, RunnerRegistration, resource_request_digest

register_all_hooks()
from packages.contracts.execution.resources import (
    AllocationIdentity,
    HostResourcePool,
    ResourceRequest,
    ResourceVector,
)

LocalRunnerConfiguration = import_module("services.dev-runner.resource_cli").LocalRunnerConfiguration
host = import_module("services.dev-runner.resource_host")
limits = import_module("services.dev-runner.resource_limits")
ledger = import_module("services.dev-runner.resource_ledger")
recovery = import_module("services.dev-runner.resource_recovery")
IMAGE = "sha256:" + "a" * 64
ARGV = ("true",)
CAPACITY = ResourceVector(memory_mib=64, cpu_millicores=100, pids=8, disk_bytes=4 * 1024**2)


def configuration(hub="hub", generation=1):
    pool = HostResourcePool(
        host_resource_pool_id="shared", physical_host_id=ledger.observed_host_id(),
        executor_instance_ids=("one", "two"), capacity_revision=1, configured_budget=CAPACITY,
        measured_allocatable_capacity=CAPACITY, unknown_occupancy_upper_bound=ResourceVector(),
        host_identity_evidence_ref="host", capacity_evidence_ref="capacity", group_limits_evidence_ref="limits",
    )
    registration = PoolRegistration(pool=pool, hub_incarnation=hub, resource_generation=generation)
    return host.HostConfiguration(registrations=tuple(LocalRunnerConfiguration(
        pool=registration, argv=ARGV, runner=RunnerRegistration(
            executor_instance_id=key, physical_host_id=pool.physical_host_id, host_resource_pool_id="shared",
            hub_incarnation=hub, resource_generation=generation, maximum=CAPACITY, cpu_period_us=100000,
            capability_evidence_ref="evidence", image_id=IMAGE, recipe_digest=limits.recipe_digest(IMAGE, ARGV),
        )) for key in pool.executor_instance_ids))


def request(key, runner):
    identity = AllocationIdentity(
        reservation_id=key, operation_id="op-" + key, resource_group_id="group-" + key,
        resource_group_digest=runner.registration.recipe_digest, host_resource_pool_id="shared",
        executor_instance_id=runner.registration.executor_instance_id, hub_incarnation=runner.registration.hub_incarnation,
        resource_generation=runner.registration.resource_generation, cpu_period_us=100000,
    )
    value = ResourceRequest(identity=identity, request_digest=IMAGE, request_vector=CAPACITY,
                            accounted_vector=CAPACITY, hard_limits=CAPACITY)
    return value.model_copy(update={"request_digest": resource_request_digest(value)})
