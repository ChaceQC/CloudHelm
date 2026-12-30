"""Fixed Hub role grants; no runtime role owns schema or mutable audit history."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from database.readiness import ROLE_NAMES, require_maintenance_role

DBOS_RUNTIME_ROLE = "cloudhelm_dbos_runtime"
IMMUTABLE_TABLES = (
    "commands", "event_log", "workflow_bindings", "audit_records", "task_declarations",
    "task_inputs", "task_completion_reports", "task_reference_records", "task_evidence_links",
    "task_operation_links", "task_operation_observations",
    "source_revisions",
    "build_runs", "artifact_contents", "project_deliveries", "engineering_operations",
    "releases", "environment_configs", "deployment_plans", "deployment_approvals", "environment_revisions",
)
TASK_MUTABLE_TABLES = (
    "tasks",
    "work_items",
    "task_wait_conditions",
    "task_run_links",
)
WORKSPACE_INSERTS = {
    "api": ("repositories", "repository_operations", "workspaces"),
    "worker": ("repositories", "workspaces", "workspace_candidates"),
}
WORKSPACE_RECEIPT_COLUMNS = (
    "workspace_revision", "write_generation", "binding_json", "binding_digest",
    "files_json", "files_digest", "materialization_operation_id", "storage_id",
)
WORKSPACE_DEVELOPMENT_INSERTS = {
    "api": ("workspace_development_environments", "workspace_development_environment_operations"),
    "worker": ("workspace_development_environments", "workspace_development_environment_operations"),
}
WORKSPACE_DEVELOPMENT_CONTROL_COLUMNS = (
    "environment_revision", "workspace_revision", "write_generation", "binding_json", "binding_digest",
    "source_manifest_digest", "updated_at",
)
WORKSPACE_DEVELOPMENT_RECEIPT_COLUMNS = (
    "environment_revision", "state", "data_revision", "data_generation", "runtime_fact_json", "health_probe_json",
    "ready_probe_json", "stop_fact_json", "updated_at",
    "workspace_revision", "write_generation", "binding_json", "binding_digest", "source_manifest_digest",
    "original_lock_digest", "dependency_cache_key", "toolchain_json", "toolchain_digest", "migration_revision",
)
WORKSPACE_DEVELOPMENT_OPERATION_RECEIPT_COLUMNS = (
    "operation_state", "observation_json", "observation_digest", "closed_at",
)
_IDENTITY_UPDATES = {
    "api": {
        "users": ("revision",), "device_sessions": ("revoked_at", "revision"),
        "projects": (
            "name", "revision", "default_budget_amount", "default_budget_currency",
            "max_auto_continue_rounds", "max_auto_rework_attempts",
            "incident_investigation_budget_amount", "default_deployment_binding_ids", "delivery_policy",
            "web_access_enabled", "web_allowed_domains",
            "default_human_test", "default_human_test_skip_allowed",
        ),
        "project_policies": ("authorization_revision",),
        "role_bindings": ("actions", "revision", "revoked_at"),
        "delegations": ("revoked_at", "revision"),
    },
    "worker": {"users": ("revision",), "projects": ("revision",), "project_policies": ("authorization_revision",)},
}


def apply_runtime_permissions(connection: Connection) -> None:
    """仅由维护角色在业务表与 DBOS 表就绪后调用，按最小权限授予运行账号。"""
    require_maintenance_role(connection)
    has_migration_history = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.schema_migration_history') IS NOT NULL"))
    )
    has_user_credentials = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.user_credentials') IS NOT NULL"))
    )
    has_login_pairing_codes = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.login_pairing_codes') IS NOT NULL"))
    )
    has_agent_session_inputs = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.agent_session_inputs') IS NOT NULL"))
    )
    has_agent_tool_io = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.agent_tool_io') IS NOT NULL"))
    )
    has_agent_session_turns = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.agent_session_turns') IS NOT NULL"))
    )
    has_source_verifications = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.source_verifications') IS NOT NULL"))
    )
    has_session_access_tokens = bool(
        connection.scalar(text("SELECT to_regclass('cloudhelm.session_access_tokens') IS NOT NULL"))
    )
    has_dual_token_sessions = bool(
        connection.scalar(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'cloudhelm' "
                "AND table_name = 'device_sessions' "
                "AND column_name = 'refresh_token_digest'"
                ")"
            )
        )
    )
    for role in ("api", "worker"):
        name = ROLE_NAMES[role]
        connection.exec_driver_sql(f"REVOKE ALL ON SCHEMA cloudhelm FROM {name}")
        connection.exec_driver_sql(f"GRANT USAGE ON SCHEMA cloudhelm TO {name}")
        connection.exec_driver_sql(f"REVOKE ALL ON ALL TABLES IN SCHEMA cloudhelm FROM {name}")
        connection.exec_driver_sql(f"GRANT SELECT ON ALL TABLES IN SCHEMA cloudhelm TO {name}")
        if has_migration_history:
            connection.exec_driver_sql(f"REVOKE ALL ON cloudhelm.schema_migration_history FROM {name}")
            connection.exec_driver_sql(f"GRANT SELECT ON cloudhelm.schema_migration_history TO {name}")
        connection.exec_driver_sql(
            f"GRANT INSERT, UPDATE (status, updated_at, last_observed_at, value_json) ON cloudhelm.incidents TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (enabled, interval_seconds, executor_instance, generation, last_sequence, "
            "next_scheduled_at, inflight_sequence, inflight_scheduled_at, inflight_expires_at, "
            "last_scheduled_at, last_observed_at, last_received_at, last_gap_at, last_gap_reason, "
            "last_sampler_error, consecutive_gaps, updated_at) "
            f"ON cloudhelm.probe_schedules TO {name}"
        )
        connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.notification_outbox TO {name}")
        connection.exec_driver_sql(f"GRANT UPDATE (result_json) ON cloudhelm.probe_trials TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.priority_decisions TO {name}")
        connection.exec_driver_sql(
            "GRANT UPDATE (latest_response_id, release_id, budget_amount, budget_currency) "
            f"ON cloudhelm.incident_investigations TO {name}"
        )
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (metadata_json) ON cloudhelm.incident_responses TO {name}")
        connection.exec_driver_sql(
            f"GRANT INSERT, UPDATE (session_id) ON cloudhelm.incident_investigation_runs TO {name}"
        )
        connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.incident_repairs TO {name}")
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (status, investigate_count, restart_count, rollback_count, repair_count, "
            "rework_attempts_used, rework_attempts_limit, repair_budget_amount, repair_budget_currency, "
            "repair_budget_spent, stop_reason, pending_todo_kind, pending_target_id, last_action_kind, "
            "last_response_id, summary_json, updated_at) "
            f"ON cloudhelm.incident_remediation_states TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (status, approval_revision, preauthorization_revision, grant_id, value_json, "
            f"updated_at, finished_at) ON cloudhelm.environment_restarts TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (status, plan_digest, grant_id, preauthorization_revision, size_bytes, "
            f"sha256_digest, manifest_json, completed_at) ON cloudhelm.environment_backups TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (status, reason_code, value_json, updated_at, passed_at) "
            f"ON cloudhelm.deployment_monitoring_observations TO {name}"
        )
        connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.probe_policies TO {name}")
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (runner_id, physical_host_id, status, last_verified_at, last_error_code, metadata_json, updated_at) "
            f"ON cloudhelm.artifact_locations TO {name}"
        )
        connection.exec_driver_sql(
            f"GRANT INSERT, UPDATE (status, revoked_at, revoked_reason, result_json) ON cloudhelm.source_acceptances TO {name}"
        )
        if has_source_verifications:
            connection.exec_driver_sql(
                "GRANT INSERT, UPDATE (status, build_operation_id, acceptance_id, summary_json, "
                "output_markdown, error_code, updated_at, finished_at) "
                f"ON cloudhelm.source_verifications TO {name}"
            )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (state, stage, reservation_id, acceptance_ref_json, human_test_ref_json, "
            "artifacts_digest, verification_config_digest, value_json, digest, revoked_at, revoked_reason, "
            f"updated_at, finished_at) ON cloudhelm.release_validations TO {name}"
        )
        connection.exec_driver_sql(
            f"GRANT UPDATE (revoked_at, revoked_reason, revoked_by_command_id) ON cloudhelm.releases TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT UPDATE (release_id, incident_id, parent_delivery_id, source_deployment_id, "
            f"rework_limit, budget_limit_amount, budget_limit_currency) ON cloudhelm.project_deliveries TO {name}"
        )
        connection.exec_driver_sql(
            "GRANT INSERT, UPDATE (state, config_revision_id, resolved_config_revision_id, missing_json, "
            f"source_command_id, updated_at, resolved_at) ON cloudhelm.delivery_config_todos TO {name}"
        )
        if role == "api":
            # PostgreSQL 只需一列 UPDATE 权限即可在采纳时锁定分析记录。
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (lock_revision) ON cloudhelm.deployment_analyses TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.deployment_adoptions TO {name}")
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (active_target, record_json) ON cloudhelm.github_actions_operations TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT ON cloudhelm.probe_trials, cloudhelm.notification_policies TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (name, config_json, secret_sha256, enabled, updated_at), DELETE ON cloudhelm.notification_channels TO {name}"
            )
            connection.exec_driver_sql(f"REVOKE SELECT ON cloudhelm.notification_channel_secret_payloads FROM {name}")
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (ciphertext), DELETE ON cloudhelm.notification_channel_secret_payloads TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT INSERT, UPDATE (status, plan_digest, grant_id, plan_json, result_json, "
                f"approval_command_id, finished_at) ON cloudhelm.environment_restores TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT UPDATE (acknowledged_at, acknowledged_by) ON cloudhelm.incidents TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (acknowledged_at, acknowledged_by, status, next_attempt_at, delivered_at, "
                "suppression_reason, last_detail, reconciliation_status, manual_resolved_by, manual_resolved_at, "
                f"manual_resolution_note) ON cloudhelm.notification_outbox TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.notification_attempts TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.priority_grants TO {name}")
            connection.exec_driver_sql(
                "GRANT INSERT, UPDATE (status, decision_command_id, decided_by, decided_at) "
                f"ON cloudhelm.emergency_budgets TO {name}"
            )
        else:
            connection.exec_driver_sql(
                f"GRANT UPDATE (handoff_json, evidence_json, output_ref_json) ON cloudhelm.deployment_analyses TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, DELETE ON cloudhelm.probe_samples, cloudhelm.drift_records TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT, DELETE ON cloudhelm.evidence_logs TO {name}")
            connection.exec_driver_sql(
                "GRANT INSERT, DELETE, UPDATE (samples, last_at, state, cpu_millicores, memory_bytes, "
                f"duration_ms, failures, gap) ON cloudhelm.evidence_metrics TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (report_json) ON cloudhelm.incident_investigations TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (status, attempts, next_attempt_at, delivered_at, suppression_reason, "
                "last_attempt_at, last_status_code, last_detail, channel_message_ref, reconciliation_status) "
                f"ON cloudhelm.notification_outbox TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT INSERT, UPDATE (finished_at, outcome, status_code, detail, external_ref), DELETE "
                f"ON cloudhelm.notification_attempts TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT UPDATE (status, grant_id, plan_json, result_json, finished_at) ON cloudhelm.environment_restores TO {name}"
            )
        if role == "api":
            connection.exec_driver_sql(f"GRANT UPDATE (human_conclusion_key) ON cloudhelm.task_inputs TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.agent_sessions, cloudhelm.agent_runs TO {name}")
            connection.exec_driver_sql(f"GRANT UPDATE (continuation_run_id) ON cloudhelm.agent_operation_waits TO {name}")
            connection.exec_driver_sql(
                f"GRANT UPDATE (state, version, epoch_id, deleted_at, auto_continue_rounds) ON cloudhelm.agent_sessions TO {name}"
            )
            if has_agent_session_inputs:
                connection.exec_driver_sql(
                    f"GRANT UPDATE (title, last_activity_at) ON cloudhelm.agent_sessions TO {name}"
                )
                connection.exec_driver_sql(
                    "GRANT INSERT, UPDATE (content, mode, interrupt_streaming, model_override_json, state, updated_at) "
                    f"ON cloudhelm.agent_session_inputs TO {name}"
                )
            if has_agent_session_turns:
                connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.agent_session_turns TO {name}")
            connection.exec_driver_sql(
                f"GRANT UPDATE (state, result_json, cancel_requested_at, cancel_reason) ON cloudhelm.agent_runs TO {name}"
            )
            connection.exec_driver_sql(f"REVOKE SELECT ON cloudhelm.model_config_secrets FROM {name}")
            connection.exec_driver_sql(
                "GRANT SELECT (secret_version_id, scope_kind, project_id, config_id, key_hint, status, "
                f"created_by_user_id, created_at), INSERT, UPDATE (status) ON cloudhelm.model_config_secrets TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.model_config_revisions TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT, UPDATE, DELETE ON cloudhelm.model_config_defaults TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.model_config_commands TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.sync_streams, cloudhelm.sync_dispatch_events TO {name}")
            connection.exec_driver_sql(f"GRANT UPDATE (last_cursor) ON cloudhelm.sync_streams TO {name}")
        for table in (*IMMUTABLE_TABLES, *TASK_MUTABLE_TABLES, "outbox", "task_fact_sources", "autopilot_jobs"):
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.{table} TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (applicability) ON cloudhelm.verification_dependencies TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (state, record_json) ON cloudhelm.workspace_handoffs TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (state, record_json) ON cloudhelm.merge_queue TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (revision, state, record_json) ON cloudhelm.human_test_sessions TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (state, entry_origin, record_json) ON cloudhelm.preview_environments TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (state, session_digest, record_json) ON cloudhelm.preview_authorizations TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT, UPDATE (request_json, reason, updated_at) ON cloudhelm.preview_environment_intents TO {name}")
        connection.exec_driver_sql(f"GRANT USAGE ON SEQUENCE cloudhelm.merge_queue_position_seq TO {name}")
        for table in TASK_MUTABLE_TABLES:
            connection.exec_driver_sql(f"GRANT UPDATE ON cloudhelm.{table} TO {name}")
        for table, columns in {**_IDENTITY_UPDATES[role], "outbox": ("dispatched_at",),
                               "task_fact_sources": ("enabled",)}.items():
            connection.exec_driver_sql(f"GRANT UPDATE ({', '.join(columns)}) ON cloudhelm.{table} TO {name}")
        for table in WORKSPACE_INSERTS[role]:
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.{table} TO {name}")
        if role == "worker":
            connection.exec_driver_sql(
                f"GRANT UPDATE (state, reason_code, attempts, finished_at) ON cloudhelm.autopilot_jobs TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT UPDATE (registered_at, source_revision_id, failure_code, failed_at) ON cloudhelm.repository_operations TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (source_revision, target_branch, subdirectory, latest_source_revision_id, "
                "latest_commit, source_json, source_digest, repository_url, credential_id, updated_at) "
                f"ON cloudhelm.repositories TO {name}"
            )
            for table in ("agent_sessions", "agent_runs", "agent_operation_waits"):
                connection.exec_driver_sql(f"GRANT INSERT, UPDATE ON cloudhelm.{table} TO {name}")
            for table in ("agent_histories", "agent_model_requests", "agent_model_request_results",
                          "agent_run_stream_chunks"):
                connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.{table} TO {name}")
            if has_agent_session_inputs:
                connection.exec_driver_sql(
                    "GRANT INSERT, UPDATE (state, consumed_by_run_id, consumed_at, updated_at) "
                    f"ON cloudhelm.agent_session_inputs TO {name}"
                )
            if has_agent_tool_io:
                connection.exec_driver_sql(
                    "GRANT INSERT, UPDATE (output_json, ok, duration_ms, truncated, finished_at), DELETE "
                    f"ON cloudhelm.agent_tool_io TO {name}"
                )
            if has_agent_session_turns:
                connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.agent_session_turns TO {name}")
            connection.exec_driver_sql(f"GRANT DELETE ON cloudhelm.agent_run_stream_chunks TO {name}")
            connection.exec_driver_sql(f"GRANT DELETE ON cloudhelm.outbox TO {name}")
            connection.exec_driver_sql(f"GRANT DELETE ON cloudhelm.sync_dispatch_events TO {name}")
            connection.exec_driver_sql(f"GRANT UPDATE (retained_from) ON cloudhelm.sync_streams TO {name}")
            connection.exec_driver_sql(f"GRANT UPDATE (lock_revision) ON cloudhelm.delivery_remote_credentials TO {name}")
            connection.exec_driver_sql(
                f"GRANT UPDATE ({', '.join(WORKSPACE_RECEIPT_COLUMNS)}) ON cloudhelm.workspaces TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT UPDATE ({', '.join(WORKSPACE_DEVELOPMENT_RECEIPT_COLUMNS)}) "
                "ON cloudhelm.workspace_development_environments TO " + name
            )
            connection.exec_driver_sql(
                f"GRANT UPDATE ({', '.join(WORKSPACE_DEVELOPMENT_OPERATION_RECEIPT_COLUMNS)}) "
                "ON cloudhelm.workspace_development_environment_operations TO " + name
            )
        if role == "api":
            connection.exec_driver_sql(
                f"GRANT UPDATE ({', '.join(WORKSPACE_DEVELOPMENT_CONTROL_COLUMNS)}) "
                "ON cloudhelm.workspace_development_environments TO " + name
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (latest_source_revision_id, latest_commit, updated_at) "
                f"ON cloudhelm.repositories TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (workspace_revision, write_generation, binding_json, binding_digest) "
                f"ON cloudhelm.workspaces TO {name}"
            )
        for table in WORKSPACE_DEVELOPMENT_INSERTS[role]:
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.{table} TO {name}")
        connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.resource_reservations TO {name}")
        # PostgreSQL requires UPDATE on at least one column for SELECT FOR
        # UPDATE. Worker remains restricted to lock_revision; API can also
        # update registration_json during same-host SSH pool expansion.
        connection.exec_driver_sql(f"GRANT UPDATE (lock_revision) ON cloudhelm.resource_pools TO {name}")
        if role == "worker":
            connection.exec_driver_sql(
                "GRANT UPDATE (allocation_json, receipt_json, receipt_sequence) "
                f"ON cloudhelm.resource_reservations TO {name}"
            )
        if role == "api":
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.device_sessions TO {name}")
            if has_dual_token_sessions:
                connection.exec_driver_sql(
                    "GRANT UPDATE (revoked_at, revision, refresh_token_digest, "
                    "previous_refresh_token_digest, last_refreshed_at) "
                    f"ON cloudhelm.device_sessions TO {name}"
                )
            if has_session_access_tokens:
                connection.exec_driver_sql(
                    "GRANT SELECT, INSERT, UPDATE (expires_at), DELETE "
                    f"ON cloudhelm.session_access_tokens TO {name}"
                )
            if has_user_credentials:
                connection.exec_driver_sql(
                    "GRANT SELECT, UPDATE (failed_attempts, locked_until, password_hash, "
                    f"password_updated_at, updated_at) ON cloudhelm.user_credentials TO {name}"
                )
            if has_login_pairing_codes:
                connection.exec_driver_sql(
                    "GRANT SELECT, INSERT, UPDATE (consumed_at, consumed_session_id) "
                    f"ON cloudhelm.login_pairing_codes TO {name}"
                )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.projects, cloudhelm.project_policies TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.role_bindings TO {name}")
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (registration_json) ON cloudhelm.resource_pools TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (registration_json, digest, executor_reconciliation) "
                f"ON cloudhelm.delivery_targets TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (revoked) ON cloudhelm.delivery_remote_credentials TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.environment_bindings TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.environment_authorizations TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.deployment_closeouts TO {name}")
            connection.exec_driver_sql(
                "GRANT UPDATE (config_revision, adopted_config_revision_id, active_operation_id, "
                "target_plan_id, target_release_id, target_config_revision_id, "
                "confirmed_plan_id, confirmed_operation_id, confirmed_release_id, "
                "confirmed_config_revision_id, confirmed_at, confirmed_state_source) "
                f"ON cloudhelm.environment_bindings TO {name}"
            )
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (revoked_at) ON cloudhelm.environment_secrets TO {name}"
            )
            connection.exec_driver_sql(f"REVOKE SELECT ON cloudhelm.environment_secret_payloads FROM {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.environment_secret_payloads TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.environment_config_files TO {name}")
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (status, revoked_at) ON cloudhelm.git_credentials TO {name}"
            )
            connection.exec_driver_sql(f"REVOKE SELECT ON cloudhelm.git_credential_payloads FROM {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.git_credential_payloads TO {name}")
            connection.exec_driver_sql(
                f"GRANT INSERT, UPDATE (status, revoked_at) ON cloudhelm.registry_credentials TO {name}"
            )
            connection.exec_driver_sql(f"REVOKE SELECT ON cloudhelm.registry_credential_payloads FROM {name}")
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.registry_credential_payloads TO {name}")
        if role == "worker":
            for table in ("delivery_remote_samples", "delivery_remote_grants", "delivery_remote_results",
                          "delivery_remote_closeouts"):
                connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.{table} TO {name}")
            connection.exec_driver_sql(f"GRANT DELETE ON cloudhelm.delivery_remote_samples TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT, DELETE ON cloudhelm.delivery_target_observations TO {name}")
            # The worker offers, stops and closes; its channel facade records what the Runner reports.
            connection.exec_driver_sql(f"GRANT UPDATE (lock_revision) ON cloudhelm.resource_runner_credentials TO {name}")
            connection.exec_driver_sql(
                "GRANT INSERT, UPDATE (stop_json, acceptance_json, state) "
                f"ON cloudhelm.build_runner_dispatches TO {name}"
            )
            connection.exec_driver_sql(f"GRANT INSERT ON cloudhelm.build_runner_inspections TO {name}")
            connection.exec_driver_sql(f"GRANT INSERT, UPDATE (report_json) ON cloudhelm.runner_check_steps TO {name}")
            connection.exec_driver_sql(
                f"GRANT UPDATE (digest) ON cloudhelm.delivery_targets TO {name}"
            )
            connection.exec_driver_sql(
                "GRANT UPDATE (environment_revision, config_revision, adopted_config_revision_id, "
                "confirmed_plan_id, confirmed_operation_id, confirmed_release_id, "
                "confirmed_config_revision_id, confirmed_at, confirmed_state_source, "
                "target_plan_id, target_release_id, target_config_revision_id, active_operation_id) "
                f"ON cloudhelm.environment_bindings TO {name}"
            )
    connection.exec_driver_sql(f"REVOKE ALL ON ALL TABLES IN SCHEMA dbos FROM {DBOS_RUNTIME_ROLE}")
    connection.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA dbos TO {DBOS_RUNTIME_ROLE}")
    connection.exec_driver_sql(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA dbos FROM {DBOS_RUNTIME_ROLE}")
    connection.exec_driver_sql(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA dbos TO {DBOS_RUNTIME_ROLE}")
    connection.exec_driver_sql(f"REVOKE INSERT, UPDATE, DELETE ON dbos.dbos_migrations FROM {DBOS_RUNTIME_ROLE}")
    connection.exec_driver_sql(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA dbos REVOKE ALL ON TABLES FROM {DBOS_RUNTIME_ROLE}"
    )
    connection.exec_driver_sql(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA dbos REVOKE ALL ON SEQUENCES FROM {DBOS_RUNTIME_ROLE}"
    )
