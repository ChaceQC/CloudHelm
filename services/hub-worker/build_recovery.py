"""Schedule one provably unstarted Build on an approved clean Runner from trusted Linux maintenance."""

import json
import logging
import os
import re
from contextlib import closing

from dbos import DBOSClient, DBOSPortableJSONSerializer, PortableWorkflowError, error as dbos_error
from sqlalchemy import func, select

from database.commands import get_by_id
from database.connection import create_engine_from_settings
from database.readiness import DatabaseNotReady, assert_runtime_ready
from database.settings import DatabaseConfigurationError, load_database_settings
from database.uow import DatabaseFailure, UnitOfWork
from modules.builds.commands import resolve_build_operation_in_uow
from modules.common.errors import BuildBoundaryError
from modules.builds.queries import build_view
from modules.builds.runner_dispatch import read_dispatch
from modules.builds.workflows import build_recovery_dispatch
from modules.common.errors import TaskBoundaryError
from modules.execution import engineering_registry as registry
from modules.execution.registry import read_runner
from modules.execution.tables import resource_runner_credentials
from modules.identity.actors import AuthoritativeResource, actor_for_command
from modules.identity.authorization import authorize_current
from modules.identity.cli import SafeArgumentParser
from modules.common.errors import IdentityError
from modules.workflow.engineering import engineering_binding_matches, enqueue_engineering
from modules.workflow.tables import workflow_bindings
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, BUILD_WORKFLOW, DBOS_SCHEMA
from modules.common.safe_paths import PrivateRoot, directory_at, exists_at
from packages.contracts.workflow.commands import EngineeringWorkflowDispatch

from modules.operations.priority import build_deadline
from .engineering_remote_build import _reservation, _runners


def _check_failed_workflow(uow, client, record, installation_id):
    command = get_by_id(uow.connection, record.command_id)
    advance_revision = record.accepted_task_version if record.accepted_task_version is not None else 1
    original = EngineeringWorkflowDispatch(
        command_id=record.command_id, operation_id=record.operation_id,
        workflow_id="engineering-" + record.operation_id, business_kind="build",
        business_id=record.build_run_id, advance_revision=advance_revision,
        workflow_name=BUILD_WORKFLOW, request_digest=command.envelope.request_digest,
    )
    if not engineering_binding_matches(uow.connection, original):
        raise BuildBoundaryError("build_original_workflow_binding_mismatch")
    try:
        status = client.retrieve_workflow(original.workflow_id).get_status()
    except dbos_error.DBOSNonExistentWorkflowError:
        raise BuildBoundaryError("build_original_workflow_missing") from None
    failure = status.error
    if (status.status != "ERROR" or status.workflow_id != original.workflow_id or status.name != BUILD_WORKFLOW
            or (status.application_name, status.app_version) != (APPLICATION_NAME, APPLICATION_VERSION)
            or status.executor_id != "cloudhelm-hub-" + installation_id
            or status.input != {"args": (record.operation_id,), "kwargs": {}}
            or not isinstance(failure, PortableWorkflowError)):
        raise BuildBoundaryError("build_original_preflight_failure_not_confirmed")


def _check_runners(uow, original, clean, runner_id):
    if (original is None or clean is None or clean.resource_runner_id != runner_id
            or clean.resource_runner_id == original.resource_runner_id
            or clean.storage.storage_id == original.storage.storage_id):
        raise BuildBoundaryError("build_recovery_clean_runner_required")
    try:
        old_runner = read_runner(uow, original.resource_runner_id)
        runner, backing = _runners(uow, runner_id)
    except ValueError:
        raise BuildBoundaryError("build_recovery_runner_not_registered") from None
    if (old_runner.storage != original.storage or old_runner.host_resource_pool_id != runner.host_resource_pool_id
            or old_runner.physical_host_id != runner.physical_host_id or runner.storage != clean.storage
            or backing.executor_instance_id != clean.storage_runner_id
            or runner.storage_owner_reservation_id != clean.storage_owner_reservation_id
            or runner.storage_owner_reservation_id == old_runner.storage_owner_reservation_id):
        raise BuildBoundaryError("build_recovery_runner_binding_mismatch")
    credentials = resource_runner_credentials.c
    if not uow.connection.scalar(select(select(1).where(
            credentials.host_resource_pool_id == runner.host_resource_pool_id,
            credentials.revoked.is_(False), credentials.expires_at > func.clock_timestamp()).exists())):
        raise BuildBoundaryError("build_recovery_runner_credential_required")


def _check_journals(original, clean, command_id):
    with (registry.EngineeringRegistry(original).pin() as old, registry.EngineeringRegistry(clean).pin() as new,
          closing(PrivateRoot(old.archive_root)) as old_archive,
          closing(PrivateRoot(new.archive_root)) as new_archive):
        if exists_at(old_archive.fd, "build-operations"):
            with directory_at(old_archive.fd, "build-operations") as journal:
                if exists_at(journal, command_id):
                    raise BuildBoundaryError("build_recovery_original_journal_present")
        if exists_at(new_archive.fd, "build-operations"):
            with directory_at(new_archive.fd, "build-operations") as journal:
                if os.listdir(journal):
                    raise BuildBoundaryError("build_recovery_target_journal_not_empty")


def schedule(uow, client, operation_id, expected_commit, runner_id, original, clean):
    connection = uow.connection
    baseline = assert_runtime_ready(connection, role="worker")
    record = resolve_build_operation_in_uow(uow, operation_id)
    resource = (
        AuthoritativeResource(record.project_id, "project", record.project_id)
        if record.source_kind == "source_revision"
        else AuthoritativeResource(record.project_id, "operation", record.operation_id, task_id=record.task_id)
    )
    authorization = authorize_current(uow, actor_for_command(uow, record.command_id), resource, "operation.reconcile")
    if record.fixed_inputs.source_commit != expected_commit:
        raise BuildBoundaryError("build_recovery_candidate_mismatch")
    dispatch = build_recovery_dispatch(record, runner_id)
    if connection.scalar(select(workflow_bindings.c.workflow_id).where(
            workflow_bindings.c.workflow_id == dispatch.workflow_id)) is not None:
        raise BuildBoundaryError("build_recovery_already_scheduled")
    _check_failed_workflow(uow, client, record, baseline.installation_id)
    view = build_view(connection, record)
    if (view.state != "accepted" or view.execution is not None or view.content_verified
            or _reservation(connection, operation_id) is not None or read_dispatch(connection, operation_id) is not None):
        raise BuildBoundaryError("build_recovery_physical_effect_not_excluded")
    _check_runners(uow, original, clean, runner_id)
    _check_journals(original, clean, record.command_id)
    deadline = build_deadline(connection, record)
    if connection.scalar(select(func.clock_timestamp())) >= deadline:
        raise BuildBoundaryError("build_recovery_window_expired")
    workflow_id = enqueue_engineering(connection, client, dispatch)
    return {"status": "scheduled", "operation_id": operation_id, "workflow_id": workflow_id,
            "runner_id": runner_id, "deadline": deadline.isoformat(),
            "authorization_decision_id": authorization.envelope.decision_id}


def main(argv=None):
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--expected-commit", required=True, help="Full SHA fixed by the original Build.")
    parser.add_argument("--runner-id", required=True)
    parser.add_argument("--runner-registry-file", required=True,
                        help="Private engineering registration of the clean Runner.")
    arguments = parser.parse_args(argv)
    logging.disable(logging.CRITICAL)
    engine = client = None
    try:
        if (not re.fullmatch(r"build-operation-[a-f0-9]{32}", arguments.operation_id)
                or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", arguments.expected_commit)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", arguments.runner_id)):
            raise BuildBoundaryError("build_recovery_request_invalid")
        from modules.bootstrap_hooks import register_all_hooks

        register_all_hooks()
        original = registry.load_registration()
        clean = registry.load_registration(arguments.runner_registry_file)
        engine = create_engine_from_settings(load_database_settings("worker"))
        client = DBOSClient(
            system_database_engine=engine, dbos_system_schema=DBOS_SCHEMA,
            application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(), use_listen_notify=False,
            retry_connection_errors=False, system_database_polling_concurrency=1, observability_query_timeout_sec=5,
        )
        with UnitOfWork(engine) as uow:
            result = schedule(uow, client, arguments.operation_id, arguments.expected_commit,
                              arguments.runner_id, original, clean)
        print(json.dumps(result))
        return 0
    except (TaskBoundaryError, IdentityError) as failure:
        code = failure.code
    except (DatabaseConfigurationError, DatabaseNotReady, DatabaseFailure, registry.EngineeringRegistryError) as failure:
        code = str(failure)
    except Exception:
        code = "build_recovery_unavailable"  # Never print raw SQL, paths, or SDK errors.
    finally:
        if client is not None:
            client.destroy()
        if engine is not None:
            engine.dispose()
    print(json.dumps({"status": "rejected", "code": code}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
