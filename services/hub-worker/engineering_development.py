"""Worker composition for trusted, mutable Workspace development environments."""

from __future__ import annotations

from importlib import import_module
from contextlib import nullcontext
import time
from typing import Callable

from sqlalchemy import select

from database.uow import UnitOfWork
from modules.sandboxes.development_application import WorkspaceDevelopmentApplication
from modules.sandboxes.development_tables import (
    workspace_development_environment_operations as development_operations,
    workspace_development_environments as development_environments,
)
from modules.sandboxes.development_queries import WorkspaceDevelopmentError
from modules.common.errors import WorkspaceFileError
from packages.contracts.execution.storage import DevelopmentStorageRef
from packages.contracts.sandboxes.development import (
    WorkspaceDevelopmentEnvironmentObservation,
    WorkspaceDevelopmentEnvironmentSpec,
)
from packages.contracts.workspaces.candidates import RegisteredWorkspaceReader
from packages.contracts.workspaces.git import WorkspaceBinding


_QUERY_NOT_FOUND = "workspace_development_operation_not_found"
_RETRYABLE_RESOURCE_CODES = frozenset({"shared_host_capacity_exceeded", "resource_conflict"})
_RESOURCE_WAIT_MAX_SECONDS = 1800.0
_RESOURCE_WAIT_INTERVAL_SECONDS = 5.0


def _runner_modules():
    registry_module = import_module("services.dev-runner.workspace_development_registry")
    lifecycle_module = import_module("services.dev-runner.workspace_development_lifecycle")
    return registry_module, lifecycle_module


class EngineeringDevelopmentRuntime:
    """One trusted C5 controller for the registered pool and its live readers."""

    def __init__(self, engine, control_engine, registry, *, controller_factory: Callable | None = None):
        self.engine, self.control_engine, self.registry = engine, control_engine, registry
        registry_module, lifecycle_module = _runner_modules()
        self._controller_type = lifecycle_module.WorkspaceDevelopmentController
        self._runner_failure = lifecycle_module.ProbeFailure
        self._controller_factory = self._controller_type if controller_factory is None else controller_factory
        self._controller = None
        self.application = WorkspaceDevelopmentApplication(
            engine, control_engine,
            prepared_spec_for=registry_module.registered_development_spec,
            runtime_for=self.controller_for,
        )

    def _access(self, operation_id: str, *, reconciliation: bool):
        access = self.application.read_operation(operation_id, reconciliation=reconciliation)
        request = access.intent.request
        spec = getattr(request, "spec", None)
        raw_reference = spec.storage_ref if spec is not None else access.environment["storage_ref_json"]
        try:
            reference = (raw_reference if type(raw_reference) is DevelopmentStorageRef
                         else DevelopmentStorageRef.model_validate(raw_reference))
            registration = self.registry.registration
            if (registration is None or reference != registration.storage
                    or reference.purpose != "workspace"):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise WorkspaceDevelopmentError("workspace_development_storage_not_registered") from None
        return access

    def gate(self, operation_id: str):
        """Re-read authority and the current Task/Workspace state before a side effect."""
        return self._access(operation_id, reconciliation=False)

    def _controller_for_access(self, access):
        if self._controller is None:
            controller = self._controller_factory(self.registry, lambda operation_id: self.gate(operation_id).intent)
            if type(controller) is not self._controller_type:
                raise WorkspaceDevelopmentError("workspace_development_controller_required")
            self._controller = controller
        return self._controller

    def controller_for(self, operation_id: str):
        access = self._access(operation_id, reconciliation=True)
        controller = self._controller_for_access(access)
        if getattr(self, "resources", None) is not None:
            with self.resources.admitted() as storage:
                controller.resource_binding = self.resources.environment(access, storage)
        return controller

    @staticmethod
    def _observation_state(intent, observation):
        request = intent.request
        if observation.state == "failed":
            stopped = (
                observation.stop_fact is not None
                and observation.stop_fact.outcome == "confirmed_stopped"
                or observation.runtime_fact is not None
                and observation.runtime_fact.status == "stopped"
            )
            return "failed" if stopped else "unknown"
        target = {
            "prepare": "ready", "suspend": "suspended", "resume": "ready",
            "reset_data": "ready", "dispose": "disposed",
        }[request.action]
        return "succeeded" if observation.state == target else "unknown"

    @staticmethod
    def _result(operation_id, state, code):
        return {"operation_id": operation_id, "state": state, "code": code}

    def execute(self, operation_id: str):
        try:
            access = self._access(operation_id, reconciliation=True)
            request = access.intent.request
            binding = None
            deadline = time.monotonic() + _RESOURCE_WAIT_MAX_SECONDS
            while True:
                with self.resources.admitted() as storage:
                    journal_type = import_module("services.dev-runner.workspace_development_journal").WorkspaceDevelopmentJournal
                    operation = journal_type(storage).operation(operation_id)
                    start = request.action == "prepare" and operation is None
                    if start:
                        self.gate(operation_id)
                    try:
                        binding = self.resources.environment(access, storage, start=start)
                        break
                    except Exception as error:
                        code = getattr(error, "code", None) or str(error)
                        if not start or code not in _RETRYABLE_RESOURCE_CODES or time.monotonic() >= deadline:
                            raise
                time.sleep(_RESOURCE_WAIT_INTERVAL_SECONDS)
            controller = self._controller_for_access(access)
            controller.resource_binding = binding
            with binding.context() if binding is not None else nullcontext():
                result = self._execute(operation_id, allow_apply=binding is not None)
                if (binding is not None and not binding.stopped and request.action == "dispose"
                        and result["state"] == "succeeded"):
                    binding.stop()
                return result
        except Exception:
            return self._result(operation_id, "unknown", "workspace_development_resources_unsettled")

    def _execute(self, operation_id: str, *, allow_apply: bool):
        """Query the stable physical identity first; apply only a proven absent operation."""
        try:
            access = self._access(operation_id, reconciliation=True)
            controller = self._controller_for_access(access)
        except Exception:
            return self._result(operation_id, "unknown", "workspace_development_hub_state_unavailable")

        try:
            prior = controller.query(operation_id)
            if type(prior) is not WorkspaceDevelopmentEnvironmentObservation:
                return self._result(operation_id, "unknown", "workspace_development_observation_unavailable")
        except Exception as error:
            if getattr(error, "category", None) != _QUERY_NOT_FOUND:
                return self._result(operation_id, "unknown", "workspace_development_query_unsettled")
            if not allow_apply:
                return self._result(operation_id, "unknown", "workspace_development_resource_binding_required")
            try:
                current = self.gate(operation_id)
                applied = controller.apply(current.intent)
            except Exception as error:
                code = getattr(error, "category", None) or getattr(error, "code", None)
                return self._result(operation_id, "unknown", code or "workspace_development_operation_unsettled")
            if type(applied) is not WorkspaceDevelopmentEnvironmentObservation:
                return self._result(operation_id, "unknown", "workspace_development_operation_unsettled")

        try:
            binding = getattr(controller, "resource_binding", None)
            if access.intent.request.action == "dispose" and binding is not None and not binding.stopped:
                final = controller.query(operation_id)
                if final is not None and final.state == "disposed":
                    binding.stop()
            observation = self.application.register_observation(operation_id)
            if type(observation) is not WorkspaceDevelopmentEnvironmentObservation:
                return self._result(operation_id, "unknown", "workspace_development_observation_unavailable")
        except Exception:
            return self._result(operation_id, "unknown", "workspace_development_receipt_unsettled")

        state = self._observation_state(access.intent, observation)
        if state == "succeeded":
            return self._result(operation_id, state, "workspace_development_operation_registered")
        if state == "failed":
            return self._result(operation_id, state, "workspace_development_environment_failed")
        return self._result(operation_id, "unknown", "workspace_development_operation_unsettled")

    def registered_readers(self, binding: WorkspaceBinding):
        """Return only journal-backed readers for the one open, exact Workspace binding."""
        try:
            with UnitOfWork(self.control_engine) as uow:
                rows = uow.connection.execute(select(development_environments).where(
                    development_environments.c.workspace_id == binding.workspace_id,
                    development_environments.c.state != "disposed",
                ).limit(2)).mappings().all()
                if len(rows) > 1:
                    raise ValueError
                if not rows:
                    return ()
                environment = rows[0]
                current_binding = WorkspaceBinding.model_validate(environment["binding_json"])
                if current_binding != binding:
                    return ()
                operations = uow.connection.execute(select(
                    development_operations.c.operation_id,
                ).where(
                    development_operations.c.environment_id == environment["environment_id"],
                ).order_by(development_operations.c.accepted_environment_revision.desc()).limit(1)).all()
                if len(operations) != 1:
                    raise ValueError
                operation_id = operations[0][0]
            access = self._access(operation_id, reconciliation=True)
            access_binding = WorkspaceBinding.model_validate(access.environment["binding_json"])
            if (access_binding != binding
                    or access.intent.request.binding.workspace_id != binding.workspace_id
                    or access.environment["environment_id"] != environment["environment_id"]):
                raise ValueError
            readers = self.controller_for(operation_id).registered_readers(binding)
            if not isinstance(readers, tuple) or len(readers) > 32:
                raise ValueError
            checked = tuple(RegisteredWorkspaceReader.model_validate(item.model_dump())
                            for item in readers if type(item) is RegisteredWorkspaceReader)
            if (len(checked) != len(readers)
                    or len({item.container_id for item in checked}) != len(checked)):
                raise ValueError
            return checked
        except Exception:
            raise WorkspaceFileError("workspace_development_readers_unavailable") from None

    def read_logs(self, environment_id, *, service="", max_lines=80, max_bytes=8192):
        with UnitOfWork(self.control_engine) as uow:
            operation_id = uow.connection.scalar(select(development_operations.c.operation_id).where(
                development_operations.c.environment_id == environment_id,
            ).order_by(development_operations.c.accepted_environment_revision.desc()).limit(1))
        if operation_id is None:
            raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
        try:
            return self.controller_for(operation_id).read_logs(environment_id, service=service,
                                                              max_lines=max_lines, max_bytes=max_bytes)
        except self._runner_failure as error:
            raise WorkspaceFileError(error.category, details=error.details) from None

    def _active_controller_for_environment(self, environment_id: str):
        with UnitOfWork(self.control_engine) as uow:
            operation_id = uow.connection.scalar(select(development_operations.c.operation_id).where(
                development_operations.c.environment_id == environment_id,
            ).order_by(development_operations.c.accepted_environment_revision.desc()).limit(1))
        if operation_id is None:
            raise WorkspaceDevelopmentError("workspace_development_operation_not_found", status_code=404)
        controller = self.controller_for(operation_id)
        binding = controller.resource_binding
        if binding is None or binding.stopped:
            raise WorkspaceDevelopmentError("workspace_development_resource_binding_required")
        reservation_id = binding.request.resources.identity.reservation_id
        if binding.dispatcher.reconcile(reservation_id).state != "active":
            raise WorkspaceDevelopmentError("workspace_development_resources_unsettled")
        self.resources.application.check_start(reservation_id)
        return controller

    def run_sandbox_tool(self, spec, name, query, *, expected_manifest_digest: str | None = None):
        runner = import_module("services.dev-runner.workspace_sandbox")
        controller = self._active_controller_for_environment(query.environment_id)
        try:
            return runner.run_workspace_sandbox_tool(
                controller, spec, name, query,
                expected_manifest_digest=expected_manifest_digest,
            )
        except self._runner_failure as error:
            raise WorkspaceFileError(error.category, details=error.details) from None

    def sync_workspace_development_source(self, spec, environment) -> WorkspaceDevelopmentEnvironmentObservation:
        """对已就绪开发环境执行轻量源码同步并返回最新认证观测。"""
        environment_id = environment["environment_id"]
        controller = self._active_controller_for_environment(environment_id)
        source_module = import_module("services.dev-runner.workspace_development_source")
        journal_module = import_module("services.dev-runner.workspace_development_journal")
        try:
            with controller._storage() as storage:
                controller._check_storage(storage)
                observed = source_module.observe_workspace_source(
                    storage, spec.binding, resolve_migration=True,
                )
                stored = journal_module.WorkspaceDevelopmentJournal(storage).read_environment(environment_id)
            if stored is None or stored.get("state") != "ready":
                raise self._runner_failure(
                    "workspace_development_sync_requires_resume",
                    details={
                        "reason": "开发环境当前未处于就绪状态，请先恢复开发环境。",
                        "changed_aspects": ["environment_not_ready"],
                    },
                )
            base_spec = WorkspaceDevelopmentEnvironmentSpec.model_validate(stored["spec"])
            current_spec = base_spec.model_copy(update={
                "binding": spec.binding,
                "source_manifest_digest": observed.manifest_digest,
            })
            return controller.sync_source(
                current_spec,
                expected_environment_revision=environment["environment_revision"],
            )
        except self._runner_failure as error:
            raise WorkspaceFileError(error.category, details=error.details) from None

    def cancel_environment(self, environment_id: str, *, control_command_id: str, client=None):
        from .engineering_development_cancellation import cancel_development_environment

        return cancel_development_environment(
            self, environment_id, control_command_id=control_command_id, client=client,
        )

    def close(self):
        controller = self._controller
        if controller is not None:
            controller.close()
            self._controller = None
