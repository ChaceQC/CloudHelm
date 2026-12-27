"""Execution binding supplied by trusted Hub composition, including read-only recovery."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from modules.execution.docker_endpoint import use_socket
from modules.workflow.hooks import register_hook

_GROUP = ContextVar("cloudhelm_resource_group", default=None)


def current_group():
    return _GROUP.get()


register_hook("execution.current_resource_group", current_group)


class BoundGroup:
    def __init__(self, request, registration, dispatcher, *, stopped=False):
        from .resource_development import runtime_directory
        from .resource_limits import DockerScratchBoundary

        self.request, self.registration, self.dispatcher = request, registration, dispatcher
        self.binding = DockerScratchBoundary.binding(self, request.resources)
        self.unit = "cloudhelmresource" + self.binding[9:] + ".slice"
        self.path = Path("/sys/fs/cgroup") / self.unit
        self.socket = runtime_directory(self.binding) / "docker.sock"
        self.stopped = stopped

    @contextmanager
    def context(self):
        register_hook("execution.current_resource_group", current_group)
        token = _GROUP.set(self)
        try:
            with use_socket(self.socket):
                yield self
        finally:
            _GROUP.reset(token)

    def observe(self):
        limits = self.request.resources.hard_limits
        period = self.request.resources.identity.cpu_period_us
        expected = {"cpu.max": f"{limits.cpu_millicores * period // 1000} {period}",
                    "memory.max": str(limits.memory_mib * 1024**2), "memory.swap.max": "0",
                    "pids.max": str(limits.pids)}
        actual = {name: (self.path / name).read_text(encoding="utf-8").strip() for name in expected}
        if actual != expected:
            raise ValueError("resource_bound_group_kernel_limits_mismatch")
        return {"unit": self.unit, "kernel_limits": actual,
                "memory_peak_bytes": int((self.path / "memory.peak").read_text(encoding="utf-8")),
                "pids_peak": int((self.path / "pids.peak").read_text(encoding="utf-8"))}

    def stop(self):
        allocation = self.dispatcher.stop(self.request.resources.identity.reservation_id)
        if allocation.state != "released":
            raise ValueError("resource_bound_group_stop_unconfirmed")
        self.stopped = True

    def stopped_environment_receipt(self, spec, storage):
        """Read the original managed stop, with the backing still separately charged."""
        from database.uow import UnitOfWork
        from modules.execution.reservations import read_reservation
        from modules.sandboxes.development_queries import read_development_environment
        from packages.contracts.execution.resources import ResourceAllocation
        from packages.contracts.sandboxes.development import workspace_development_operation_id
        from packages.contracts.execution.protocol import (
            DEVELOPMENT_BACKEND,
            ExecutorReceipt,
            ReserveResourcesRequest,
            allocation_from_receipt,
            engineering_group_id,
            engineering_reservation_id,
            match_runner,
        )

        resource, registration = self.request.resources, self.registration
        identity = resource.identity
        reservation_id = engineering_reservation_id(identity.operation_id, spec.storage_ref)
        if (not self.stopped or self.request.backend != DEVELOPMENT_BACKEND
                or registration.storage != spec.storage_ref or self.dispatcher.runner.registration != registration
                or identity.reservation_id != reservation_id
                or identity.resource_group_id != engineering_group_id(identity.operation_id)):
            raise ValueError("resource_bound_environment_identity_mismatch")
        match_runner(registration, resource, self.request.backend)
        with UnitOfWork(self.dispatcher.application.control_engine) as uow:
            row = read_reservation(uow, reservation_id)
            environment = read_development_environment(uow.connection, spec.environment_id)
            if (environment["task_id"] != spec.binding.task_id
                    or identity.operation_id != workspace_development_operation_id("prepare", environment["created_by_command_id"])
                    or row["operation_id"] != identity.operation_id
                    or ReserveResourcesRequest.model_validate(row["request_json"]) != self.request):
                raise ValueError("resource_bound_environment_identity_mismatch")
            registered = ExecutorReceipt.model_validate(row["receipt_json"])
            allocation = ResourceAllocation.model_validate(row["allocation_json"])
            owner = ResourceAllocation.model_validate(read_reservation(
                uow, registration.storage_owner_reservation_id)["allocation_json"])
        receipt = self.dispatcher.runner.query(reservation_id)
        if (receipt != registered or receipt.sequence != row["receipt_sequence"] or receipt.state != "stopped"
                or receipt.identity != identity or receipt.request_digest != resource.request_digest
                or receipt.process_binding != self.binding or receipt.disk_remaining_bytes != 0
                or receipt.evidence.get("process_group_removed") is not True
                or receipt.evidence.get("runtime_tmpfs_reclaimed") is not True
                or receipt.evidence.get("backing_owner_retained") is not True
                or allocation.state != "released" or allocation_from_receipt(allocation, receipt) != allocation
                or owner.identity.host_resource_pool_id != identity.host_resource_pool_id
                or owner.state not in {"active", "releasing"}
                or owner.accounted_vector.disk_bytes != storage.observe().accounted_backing_bytes):
            raise ValueError("resource_bound_environment_stop_unconfirmed")
        return receipt

    def authorize_network(self, network_id):
        self.dispatcher.runner.authorize_network(self.request.resources.identity.reservation_id, network_id)
