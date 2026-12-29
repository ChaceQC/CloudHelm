"""Bounded local DBOS runtime; business workflow implementations stay in their domain."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from threading import Event

from dbos import DBOS, DBOSClient, DBOSConfig, DBOSPortableJSONSerializer

from database.connection import create_business_pools, create_engine_from_settings
from database.notifications import PostgresNotificationHub
from database.readiness import assert_runtime_ready
from database.settings import load_database_settings
from database.uow import UnitOfWork
from modules.bootstrap_hooks import register_all_hooks
from modules.workflow.preflight import (
    EXTERNAL_PROBE_QUEUE,
    EXTERNAL_PROBE_WORKFLOW,
    MAINTENANCE_SCHEDULES,
    MODEL_PROBE_QUEUE,
    NOTIFICATIONS_QUEUE,
    NOTIFICATIONS_WORKFLOW,
    workflow_inventory,
)
from modules.workflow.version import APPLICATION_NAME, APPLICATION_VERSION, DBOS_SCHEMA, WORKFLOW_QUEUES

from .process_lock import acquire_worker_process_lock

WORKER_QUEUES = tuple(sorted({
    *WORKFLOW_QUEUES.values(),
    "models",
    "maintenance",
    MODEL_PROBE_QUEUE,
    EXTERNAL_PROBE_QUEUE,
    NOTIFICATIONS_QUEUE,
}))
ENGINEERING_CONCURRENCY_ENV = "CLOUDHELM_WORKER_ENGINEERING_CONCURRENCY"
DEFAULT_ENGINEERING_CONCURRENCY = 2
MAX_ENGINEERING_CONCURRENCY = 16
PROBE_CONCURRENCY_ENV = "CLOUDHELM_WORKER_PROBE_CONCURRENCY"
DEFAULT_PROBE_CONCURRENCY = 4
MAX_PROBE_CONCURRENCY = 16
MODEL_CONCURRENCY_ENV = "CLOUDHELM_WORKER_MODEL_CONCURRENCY"
DEFAULT_MODEL_CONCURRENCY = 4
MAX_MODEL_CONCURRENCY = 16
MAX_EXECUTOR_THREADS = 4


def _engineering_concurrency() -> int:
    raw = os.environ.get(ENGINEERING_CONCURRENCY_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_ENGINEERING_CONCURRENCY
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_ENGINEERING_CONCURRENCY
    return max(1, min(MAX_ENGINEERING_CONCURRENCY, value))


def _probe_concurrency() -> int:
    raw = os.environ.get(PROBE_CONCURRENCY_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_PROBE_CONCURRENCY
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_PROBE_CONCURRENCY
    return max(1, min(MAX_PROBE_CONCURRENCY, value))


def _model_concurrency() -> int:
    raw = os.environ.get(MODEL_CONCURRENCY_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_MODEL_CONCURRENCY
    try:
        value = int(raw.strip())
    except ValueError:
        return DEFAULT_MODEL_CONCURRENCY
    return max(1, min(MAX_MODEL_CONCURRENCY, value))


def _executor_threads(
    engineering_concurrency: int,
    probe_concurrency: int = DEFAULT_PROBE_CONCURRENCY,
    model_concurrency: int = DEFAULT_MODEL_CONCURRENCY,
) -> int:
    return max(
        MAX_EXECUTOR_THREADS,
        4 + engineering_concurrency * 2 + probe_concurrency + model_concurrency * 2 + 2,
    )


class WorkerRuntimeError(RuntimeError):
    pass


def emit_status(status: str, **fields: str | int) -> None:
    print(json.dumps({"status": status, "time": datetime.now(timezone.utc).isoformat(),
                      **fields}, ensure_ascii=False), flush=True)


def _local_environment() -> None:
    # Check names only; do not read inherited DBOS credentials or cloud overrides.
    if any(name.startswith("DBOS_") for name in os.environ):
        raise WorkerRuntimeError("external_dbos_environment_not_supported")


def _start_dbos(application, engine, installation_id: str, engineering, agent_runtime, *,
                enable_autopilot: bool = True) -> None:
    from modules.builds.workflows import register_build_workflows
    from modules.orchestration.development_workflow import register_development_autopilot_handlers
    from modules.collaboration.workflows import register_task_workflows
    from modules.orchestration.delivery_handlers import register_delivery_autopilot_handlers
    from modules.delivery.deployment_workflows import register_deployment_workflows
    from modules.releases.workflows import register_release_workflows
    from modules.repositories.workflows import (
        PUSH_RECONCILIATION_WORKFLOW,
        reconcile_push,
        register_repository_workflows,
    )
    from modules.workspaces.workflows import register_workspace_workflows
    from modules.sandboxes.development_workflows import register_development_environment_workflows
    from modules.agent_runtime.workflows import (
        MODEL_PROBE_WORKFLOW, REPLY_TIMEOUT_WORKFLOW, model_probe, register_agent_workflows, reply_timeouts,
    )
    from modules.orchestration.integration_handlers import register_integration_autopilot_handlers
    from modules.integration.workflows import register_merge_workflows
    from modules.orchestration.operations_handlers import register_operations_autopilot_handlers
    from modules.operations.retention import DATA_RETENTION_WORKFLOW, data_retention, register_retention_workflow
    from modules.operations.workflows import external_probe, notifications, register_operations_workflows
    from modules.common.outcomes import AutopilotOutcome
    from modules.workflow.autopilot import (
        AutopilotRuntime,
        clear_autopilot_handlers,
        register_autopilot_workflows,
    )
    from modules.sandboxes.preview_workflows import preview_maintenance, register_preview_workflows

    engineering_concurrency = _engineering_concurrency()
    probe_concurrency = _probe_concurrency()
    model_concurrency = _model_concurrency()
    executor_threads = _executor_threads(
        engineering_concurrency,
        probe_concurrency,
        model_concurrency,
    )
    DBOS(config=DBOSConfig(
        name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
        executor_id=f"cloudhelm-hub-{installation_id}", system_database_engine=engine,
        dbos_system_schema=DBOS_SCHEMA, run_migrations=False,
        serializer=DBOSPortableJSONSerializer(), use_listen_notify=True,
        max_executor_threads=executor_threads, sys_db_polling_concurrency=1,
        enable_otlp=False, enable_patching=False,
        log_level="CRITICAL", console_log_level="CRITICAL",
    ))
    from functools import partial
    from modules.integration.check_execution import execute_check
    from modules.releases.validation import execute_release_validation
    from .engineering_runtime import register_engineering_hooks
    from .engineering_verification import run_source_verification

    register_all_hooks()
    register_engineering_hooks()

    def compose(operation_id: str):
        from modules.integration.composition_runtime import execute_composition

        return execute_composition(engineering, operation_id)

    def validate_release(operation_id: str):
        return execute_release_validation(engineering, operation_id).model_dump(mode="json")

    def verify_source(verification_id: str):
        return run_source_verification(engineering, verification_id)

    check = partial(execute_check, engineering)
    register_task_workflows(application)
    register_repository_workflows(engineering)
    register_workspace_workflows(engineering.workspace_operation)
    register_build_workflows(engineering.build)
    register_release_workflows(validate_release, source_verifier=verify_source)
    register_deployment_workflows(application.control_engine)
    register_development_environment_workflows(engineering.development_environment)
    register_agent_workflows(agent_runtime)
    register_merge_workflows(engineering.merge_operation, check, compose)
    register_preview_workflows(engineering.preview_environment, engineering.preview_maintenance)
    register_operations_workflows(application.engine, client=application.dbos_client)
    register_retention_workflow(application.engine, application.dbos_client)
    clear_autopilot_handlers()
    if enable_autopilot:
        register_development_autopilot_handlers()
        register_integration_autopilot_handlers()
        register_delivery_autopilot_handlers()
        register_operations_autopilot_handlers()
    register_autopilot_workflows(AutopilotRuntime(
        engine=application.engine,
        control_engine=application.control_engine,
        client=application.dbos_client,
        tasks=application,
        engineering=engineering,
        agent_runtime=agent_runtime,
        # 专项演练自行推进，每条唤醒记录都明确标注等待手动操作。
        suspended=None if enable_autopilot else AutopilotOutcome("waiting_user", "autopilot_disabled"),
    ))
    _ = (MODEL_PROBE_WORKFLOW, model_probe)
    DBOS.listen_queues(WORKER_QUEUES)
    DBOS.launch()
    for queue in WORKER_QUEUES:
        if queue == MODEL_PROBE_QUEUE:
            DBOS.register_queue(queue, worker_concurrency=4, global_concurrency=4,
                                polling_interval_sec=0.2)
            continue
        if queue == EXTERNAL_PROBE_QUEUE:
            DBOS.register_queue(queue, worker_concurrency=probe_concurrency, global_concurrency=probe_concurrency,
                                polling_interval_sec=0.5)
            continue
        if queue == NOTIFICATIONS_QUEUE:
            DBOS.register_queue(queue, worker_concurrency=2, global_concurrency=2,
                                polling_interval_sec=0.5)
            continue
        if queue == "models":
            DBOS.register_queue(
                queue,
                worker_concurrency=model_concurrency,
                global_concurrency=model_concurrency,
                polling_interval_sec=0.2,
            )
            continue
        if queue in {"engineering", "validation"}:
            limit = engineering_concurrency
        else:
            limit = 1
        DBOS.register_queue(queue, worker_concurrency=limit, global_concurrency=limit,
                            polling_interval_sec=1.0)
    maintenance = {
        "workspaces.preview.maintenance.v1": preview_maintenance,
        REPLY_TIMEOUT_WORKFLOW: reply_timeouts,
        EXTERNAL_PROBE_WORKFLOW: external_probe,
        NOTIFICATIONS_WORKFLOW: notifications,
        PUSH_RECONCILIATION_WORKFLOW: reconcile_push,
        DATA_RETENTION_WORKFLOW: data_retention,
    }
    for name, (workflow_name, queue_name, cron_expr) in MAINTENANCE_SCHEDULES.items():
        if DBOS.get_schedule(name) is None:
            DBOS.create_schedule(schedule_name=name, workflow_fn=maintenance[workflow_name],
                                 schedule=cron_expr, queue_name=queue_name)


def run_worker(stop: Event, *, shutdown_grace_seconds: int = 10) -> None:
    """Process entry only. No API imports, schema migration, lease or forced takeover."""
    if not 0 <= shutdown_grace_seconds <= 30:
        raise WorkerRuntimeError("worker_shutdown_grace_invalid")
    register_all_hooks()
    logging.disable(logging.CRITICAL)
    _local_environment()
    settings = load_database_settings("worker")
    pools = create_business_pools(settings)
    client = None
    dbos_client_engine = None
    system_engine = None
    engineering = None
    notifier = None
    dbos_attempted = False
    try:
        with UnitOfWork(pools.control) as uow:
            baseline = assert_runtime_ready(uow.connection, role="worker")
        acquire_worker_process_lock(baseline.installation_id)
        with UnitOfWork(pools.control) as uow:
            current = assert_runtime_ready(uow.connection, role="worker")
            if current != baseline:
                raise WorkerRuntimeError("worker_installation_changed_during_startup")
        if stop.is_set():
            return
        from modules.collaboration.application import TaskApplication
        from .engineering_runtime import create_engineering_runtime

        dbos_client_engine = create_engine_from_settings(settings, purpose="dbos_client")
        client = DBOSClient(
            system_database_engine=dbos_client_engine, dbos_system_schema=DBOS_SCHEMA,
            application_name=APPLICATION_NAME, serializer=DBOSPortableJSONSerializer(),
            use_listen_notify=False, retry_connection_errors=False,
            system_database_polling_concurrency=1, observability_query_timeout_sec=5,
        )
        with UnitOfWork(pools.control) as uow:
            inventory = workflow_inventory(uow.connection, client, baseline.installation_id)
            if inventory["issues"]:
                raise WorkerRuntimeError(inventory["issues"][0])
        system_engine = create_engine_from_settings(settings, purpose="dbos")
        engineering = create_engineering_runtime(pools, client=client)
        application = TaskApplication(
            pools.normal,
            pools.control,
            client,
            build_control=engineering,
            development_control=engineering,
        )
        from modules.agent_runtime.application import AgentRuntimeApplication
        notifier = PostgresNotificationHub(
            settings.url.get_secret_value(),
            application_name="cloudhelm_worker_notify",
        )
        agent_runtime = AgentRuntimeApplication(pools.normal, client,
                                               control_engine=pools.control,
                                               source_loader=engineering.load_source_context,
                                               code_reader=engineering.read_source_code,
                                               deployment_loader=engineering.load_deployment_materials,
                                               handoff_loader=engineering.load_handoff_context,
                                               workspace_reader=engineering.read_workspace_code,
                                               workspace_editor=engineering.read_workspace_code,
                                               stage_workspace_content=engineering.stage_mutation_content,
                                               apply_workspace_edit=engineering.apply_workspace_mutation_sync,
                                               development_application=engineering.development,
                                               environment_log_reader=engineering._development.read_logs,
                                               build_definition_loader=engineering.build_definition,
                                               build_result_reader=engineering.read_build_result,
                                               workspace_sandbox_runner=engineering._development.run_sandbox_tool,
                                               sync_workspace_environment=engineering._development.sync_workspace_development_source,
                                               candidate_reader=engineering.read_candidate_code,
                                               engineering_registration=engineering.registry.registration,
                                               preview_installation=engineering.preview_installation,
                                               notification_hub=notifier,
                                               subagent_bridge=engineering.subagent_bridge())
        dbos_attempted = True
        _start_dbos(application, system_engine, baseline.installation_id, engineering, agent_runtime)
        if not stop.is_set():
            emit_status("ready", installation_id=baseline.installation_id,
                        application_name=APPLICATION_NAME, application_version=APPLICATION_VERSION,
                        pid=os.getpid())
            stop.wait()
        emit_status("shutdown_requested")
    finally:
        try:
            if dbos_attempted:
                DBOS.destroy(destroy_registry=True, workflow_completion_timeout_sec=shutdown_grace_seconds)
        finally:
            try:
                if notifier is not None:
                    notifier.close()
            finally:
                try:
                    if engineering is not None:
                        engineering.close()
                finally:
                    try:
                        if client is not None:
                            client.destroy()
                    finally:
                        try:
                            if dbos_client_engine is not None:
                                dbos_client_engine.dispose()
                        finally:
                            if system_engine is not None:
                                system_engine.dispose()
                            pools.dispose()
