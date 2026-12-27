-- PostgreSQL 16.13 导出的 Hub 首装结构。
-- 首装流程负责创建 cloudhelm schema、管理 Alembic 版本表、初始化 DBOS 和设置权限。

CREATE TABLE cloudhelm.agent_histories (
    history_key character varying(71) NOT NULL,
    session_id character varying(160) NOT NULL,
    value_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_agent_histories_value_bounded CHECK ((octet_length((value_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.agent_inbox_deliveries (
    message_id character varying(160) NOT NULL,
    recipient_session_id character varying(160) NOT NULL,
    state character varying(16) DEFAULT 'queued'::character varying NOT NULL,
    delivered_at timestamp with time zone,
    processed_at timestamp with time zone,
    CONSTRAINT ck_agent_inbox_deliveries_state CHECK (
        (state = 'queued' AND delivered_at IS NULL AND processed_at IS NULL) OR
        (state = 'delivered' AND delivered_at IS NOT NULL AND processed_at IS NULL) OR
        (state = 'processed' AND delivered_at IS NOT NULL AND processed_at IS NOT NULL)
    )
);

CREATE TABLE cloudhelm.agent_messages (
    message_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    sender_session_id character varying(160) NOT NULL,
    recipient_session_id character varying(160) NOT NULL,
    recipient_key character varying(32) NOT NULL,
    from_run_id character varying(160) NOT NULL,
    kind character varying(16) NOT NULL,
    conversation_id character varying(160) NOT NULL,
    correlation_id character varying(160) NOT NULL,
    body character varying(4096) NOT NULL,
    path character varying(1024),
    plan_revision bigint NOT NULL,
    contract_revision bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_agent_messages_contract_revision CHECK (contract_revision BETWEEN 0 AND 9007199254740991),
    CONSTRAINT ck_agent_messages_distinct_sessions CHECK (sender_session_id <> recipient_session_id),
    CONSTRAINT ck_agent_messages_plan_revision CHECK (plan_revision BETWEEN 0 AND 9007199254740991),
    CONSTRAINT ck_agent_messages_question_reference CHECK (
        conversation_id = correlation_id AND ((kind = 'question' AND correlation_id = message_id)
        OR (kind = 'answer' AND correlation_id <> message_id))
    )
);

CREATE TABLE cloudhelm.agent_model_request_results (
    request_record_id character varying(160) NOT NULL,
    revision integer NOT NULL,
    result_json jsonb NOT NULL,
    price_revision character varying(80) NOT NULL,
    calculation_json jsonb,
    calculated_cost numeric(28,12),
    billed_amount numeric(28,12),
    billed_currency character varying(3),
    reconciliation_evidence_ref character varying(160),
    reservation_bound_exceeded boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_agent_model_request_results_billed_amount CHECK (((billed_amount IS NULL) OR (billed_amount >= (0)::numeric))),
    CONSTRAINT ck_agent_model_request_results_calculated_cost CHECK (((calculated_cost IS NULL) OR (calculated_cost >= (0)::numeric))),
    CONSTRAINT ck_agent_model_request_results_calculation_bounded CHECK ((octet_length((calculation_json)::text) <= 8192)),
    CONSTRAINT ck_agent_model_request_results_result_bounded CHECK ((octet_length((result_json)::text) <= 8192)),
    CONSTRAINT ck_agent_model_request_results_revision CHECK ((revision > 0))
);

CREATE TABLE cloudhelm.agent_model_requests (
    request_record_id character varying(160) NOT NULL,
    run_id character varying(160) NOT NULL,
    emergency_budget_id character varying(160),
    request_sequence integer NOT NULL,
    body_digest character varying(71) NOT NULL,
    body_bytes integer NOT NULL,
    reserved_cost numeric(28,12) NOT NULL,
    state character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_agent_model_requests_admission_values CHECK (((request_sequence >= 0) AND (body_bytes >= 0) AND (reserved_cost >= (0)::numeric))),
    CONSTRAINT ck_agent_model_requests_state CHECK (((state)::text = 'unknown'::text))
);

CREATE TABLE cloudhelm.agent_operation_waits (
    wait_condition_id character varying(160) NOT NULL,
    session_id character varying(160) NOT NULL,
    from_run_id character varying(160) NOT NULL,
    tool_call_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    control_revision bigint NOT NULL,
    input_validity_revision bigint NOT NULL,
    continuation_run_id character varying(160),
    reply_deadline timestamp with time zone,
    timed_out_at timestamp with time zone,
    CONSTRAINT ck_agent_operation_waits_control_revision CHECK (((control_revision >= 0) AND (control_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_agent_operation_waits_input_revision CHECK (((input_validity_revision >= 0) AND (input_validity_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.agent_run_stream_chunks (
    run_id character varying(160) NOT NULL,
    seq integer NOT NULL,
    kind character varying(32) NOT NULL,
    payload_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_agent_run_stream_chunks_kind CHECK (((kind)::text = ANY ((ARRAY['request_started'::character varying, 'thinking_delta'::character varying, 'text_delta'::character varying, 'tool_call'::character varying, 'tool_result'::character varying, 'handoff_started'::character varying, 'truncated'::character varying])::text[]))),
    CONSTRAINT ck_agent_run_stream_chunks_payload_bounded CHECK ((octet_length((payload_json)::text) <= 4096)),
    CONSTRAINT ck_agent_run_stream_chunks_seq_bounded CHECK (((seq >= 1) AND (seq <= 4096)))
);

CREATE TABLE cloudhelm.agent_runs (
    run_id character varying(160) NOT NULL,
    session_id character varying(160) NOT NULL,
    source_command_id character varying(160) NOT NULL,
    workflow_id character varying(160) NOT NULL,
    request_digest character varying(71) NOT NULL,
    start_json jsonb NOT NULL,
    state character varying(16) DEFAULT 'queued'::character varying NOT NULL,
    request_count integer DEFAULT 0 NOT NULL,
    reserved_cost numeric(28,12) DEFAULT 0 NOT NULL,
    started_at timestamp with time zone,
    deadline_at timestamp with time zone,
    result_json jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    cancel_requested_at timestamp with time zone,
    cancel_reason character varying(256),
    CONSTRAINT ck_agent_runs_admission_totals CHECK (((request_count >= 0) AND (reserved_cost >= (0)::numeric))),
    CONSTRAINT ck_agent_runs_result_bounded CHECK ((octet_length((result_json)::text) <= 16384)),
    CONSTRAINT ck_agent_runs_start_bounded CHECK ((octet_length((start_json)::text) <= 65536)),
    CONSTRAINT ck_agent_runs_state CHECK (((state)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying, 'succeeded'::character varying, 'failed'::character varying, 'interrupted'::character varying])::text[])))
);

CREATE TABLE cloudhelm.agent_sessions (
    session_id character varying(160) NOT NULL,
    task_id character varying(160),
    work_item_id character varying(160),
    analysis_id character varying(160),
    incident_id character varying(160),
    CONSTRAINT ck_agent_sessions_owner CHECK (num_nonnulls(work_item_id, analysis_id, incident_id) = 1 AND (task_id IS NULL) = (work_item_id IS NULL)),
    CONSTRAINT uq_agent_sessions_analysis_id UNIQUE (analysis_id),
    source_command_id character varying(160) NOT NULL,
    version bigint DEFAULT 0 NOT NULL,
    auto_continue_rounds integer DEFAULT 0 NOT NULL,
    state character varying(16) DEFAULT 'idle'::character varying NOT NULL,
    epoch_id character varying(160) NOT NULL,
    history_key character varying(71),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT ck_agent_sessions_state CHECK (((state)::text = ANY ((ARRAY['idle'::character varying, 'queued'::character varying, 'running'::character varying, 'paused'::character varying, 'failed'::character varying, 'completed'::character varying])::text[]))),
    CONSTRAINT ck_agent_sessions_version CHECK (((version >= 0) AND (version <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.audit_records (
    decision_id character varying(160) NOT NULL,
    audit_session_id character varying(160) NOT NULL,
    authentication_source character varying(32) NOT NULL,
    caller_kind character varying(16),
    subject_id character varying(160),
    delegator_id character varying(160),
    device_session_id character varying(160),
    delegation_id character varying(160),
    source_command_id character varying(160),
    project_id character varying(160),
    scope_json jsonb,
    target_json jsonb,
    action character varying(48) NOT NULL,
    role character varying(32),
    role_binding_id character varying(160),
    permission_revision bigint,
    policy_revision bigint,
    resource_revision bigint,
    outcome character varying(16) NOT NULL,
    reason_code character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_audit_records_audit_allowed_identity_bound CHECK ((((outcome)::text <> 'allowed'::text) OR ((subject_id IS NOT NULL) AND (scope_json IS NOT NULL) AND (target_json IS NOT NULL) AND (((authentication_source)::text = 'maintenance'::text) OR ((project_id IS NOT NULL) AND (permission_revision IS NOT NULL) AND (policy_revision IS NOT NULL)))))),
    CONSTRAINT ck_audit_records_audit_authentication_source CHECK (((authentication_source)::text = ANY ((ARRAY['device_session'::character varying, 'recorded_command'::character varying, 'maintenance'::character varying, 'anonymous'::character varying])::text[]))),
    CONSTRAINT ck_audit_records_audit_caller_kind CHECK (((caller_kind IS NULL) OR ((caller_kind)::text = ANY ((ARRAY['human'::character varying, 'agent'::character varying])::text[])))),
    CONSTRAINT ck_audit_records_audit_outcome CHECK (((outcome)::text = ANY ((ARRAY['allowed'::character varying, 'denied'::character varying])::text[])))
);

CREATE TABLE cloudhelm.build_runner_dispatches (
    operation_id character varying(160) NOT NULL,
    executor_instance_id character varying(160) NOT NULL,
    submission_json jsonb NOT NULL,
    stop_json jsonb,
    acceptance_json jsonb,
    state character varying(16) DEFAULT 'open'::character varying NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_build_runner_dispatches_bounded_submission CHECK ((octet_length((submission_json)::text) <= 131072)),
    CONSTRAINT ck_build_runner_dispatches_state CHECK (((state)::text = ANY ((ARRAY['open'::character varying, 'closed'::character varying])::text[])))
);

CREATE TABLE cloudhelm.build_runner_inspections (
    "position" bigint NOT NULL,
    operation_id character varying(160) NOT NULL,
    value_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_build_runner_inspections_bounded_payload CHECK ((octet_length((value_json)::text) <= 65536))
);

ALTER TABLE cloudhelm.build_runner_inspections ALTER COLUMN "position" ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME cloudhelm.build_runner_inspections_position_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE cloudhelm.build_runs (
    build_run_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_kind character varying(32) NOT NULL,
    repository_id character varying(160) NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    source_commit character varying(64) NOT NULL,
    source_manifest_digest character varying(71) NOT NULL,
    variant_digest character varying(71) NOT NULL,
    task_id character varying(160),
    candidate_id character varying(160),
    expected_task_version bigint,
    accepted_task_version bigint,
    control_revision bigint,
    input_validity_revision bigint,
    input_set_key character varying(71),
    request_json jsonb NOT NULL,
    command_request_digest character varying(71) NOT NULL,
    request_digest character varying(71) NOT NULL,
    fixed_inputs_json jsonb NOT NULL,
    build_input_digest character varying(71) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    accepted_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_build_runs_operation_identity CHECK (
        ((build_run_id)::text = ('build-'::text || (command_id)::text))
        AND ((operation_id)::text = ('build-operation-'::text || (command_id)::text))
    ),
    CONSTRAINT ck_build_runs_source_kind CHECK (source_kind IN ('source_revision', 'candidate')),
    CONSTRAINT ck_build_runs_source_identity CHECK (
        ((source_commit)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)
        AND ((source_manifest_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)
        AND ((variant_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)
    ),
    CONSTRAINT ck_build_runs_source_task_fields CHECK (
        (
            source_kind = 'source_revision'
            AND task_id IS NULL AND candidate_id IS NULL
            AND expected_task_version IS NULL AND accepted_task_version IS NULL
            AND control_revision IS NULL AND input_validity_revision IS NULL
            AND input_set_key IS NULL
        )
        OR (
            source_kind = 'candidate'
            AND task_id IS NOT NULL AND candidate_id IS NOT NULL
            AND expected_task_version IS NOT NULL AND accepted_task_version IS NOT NULL
            AND control_revision IS NOT NULL AND input_validity_revision IS NOT NULL
            AND input_set_key IS NOT NULL
            AND expected_task_version BETWEEN 1 AND 9007199254740990
            AND accepted_task_version = expected_task_version + 1
            AND control_revision BETWEEN 0 AND 9007199254740991
            AND input_validity_revision BETWEEN 1 AND 9007199254740991
        )
    ),
    CONSTRAINT ck_build_runs_digests CHECK (
        ((command_request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)
        AND ((request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)
        AND ((build_input_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)
    ),
    CONSTRAINT ck_build_runs_request_binding CHECK (
        jsonb_typeof(request_json) = 'object'::text
        AND octet_length((request_json)::text) <= 65536
        AND (request_json ->> 'source_kind'::text) IS NOT DISTINCT FROM (source_kind)::text
        AND (
            (
                source_kind = 'source_revision'
                AND (request_json ->> 'source_revision_id'::text) IS NOT DISTINCT FROM (source_revision_id)::text
                AND (request_json ->> 'task_id'::text) IS NULL
                AND (request_json ->> 'candidate_id'::text) IS NULL
                AND (request_json ->> 'expected_version'::text) IS NULL
                AND (request_json ->> 'expected_control_revision'::text) IS NULL
                AND (request_json ->> 'expected_input_validity_revision'::text) IS NULL
            )
            OR (
                source_kind = 'candidate'
                AND (request_json ->> 'source_revision_id'::text) IS NULL
                AND (request_json ->> 'task_id'::text) IS NOT DISTINCT FROM (task_id)::text
                AND (request_json ->> 'candidate_id'::text) IS NOT DISTINCT FROM (candidate_id)::text
                AND (request_json ->> 'expected_version'::text) IS NOT DISTINCT FROM (expected_task_version)::text
                AND (request_json ->> 'expected_control_revision'::text) IS NOT DISTINCT FROM (control_revision)::text
                AND (request_json ->> 'expected_input_validity_revision'::text) IS NOT DISTINCT FROM (input_validity_revision)::text
            )
        )
    ),
    CONSTRAINT ck_build_runs_fixed_inputs_binding CHECK (
        jsonb_typeof(fixed_inputs_json) = 'object'::text
        AND octet_length((fixed_inputs_json)::text) <= 131072
        AND (fixed_inputs_json ->> 'source_kind'::text) IS NOT DISTINCT FROM (source_kind)::text
        AND (fixed_inputs_json #>> '{source,source_kind}'::text[]) IS NOT DISTINCT FROM (source_kind)::text
        AND (fixed_inputs_json #>> '{source,repository_id}'::text[]) IS NOT DISTINCT FROM (repository_id)::text
        AND (fixed_inputs_json #>> '{source,source_revision_id}'::text[]) IS NOT DISTINCT FROM (source_revision_id)::text
        AND (fixed_inputs_json #>> '{source,commit_sha}'::text[]) IS NOT DISTINCT FROM (source_commit)::text
        AND (fixed_inputs_json #>> '{source,file_manifest_digest}'::text[]) IS NOT DISTINCT FROM (source_manifest_digest)::text
        AND (fixed_inputs_json ->> 'variant_digest'::text) IS NOT DISTINCT FROM (variant_digest)::text
        AND (fixed_inputs_json -> 'definition'::text) IS NOT DISTINCT FROM (request_json -> 'definition'::text)
        AND (
            (
                source_kind = 'source_revision'
                AND ((fixed_inputs_json -> 'task_context'::text) IS NULL
                     OR (fixed_inputs_json -> 'task_context'::text) = 'null'::jsonb)
            )
            OR (
                source_kind = 'candidate'
                AND (fixed_inputs_json #>> '{task_context,task_id}'::text[]) IS NOT DISTINCT FROM (task_id)::text
                AND (fixed_inputs_json #>> '{task_context,candidate,candidate_id}'::text[]) IS NOT DISTINCT FROM (candidate_id)::text
                AND (fixed_inputs_json #>> '{task_context,candidate,binding,project_id}'::text[]) IS NOT DISTINCT FROM (project_id)::text
                AND (fixed_inputs_json #>> '{task_context,candidate,binding,task_id}'::text[]) IS NOT DISTINCT FROM (task_id)::text
                AND (fixed_inputs_json #> '{task_context,source_input_set_ref}'::text[]) IS NOT DISTINCT FROM (request_json -> 'input_set_ref'::text)
            )
        )
    )
);

CREATE TABLE cloudhelm.commands (
    command_id character varying(160) NOT NULL,
    caller_kind character varying(16) NOT NULL,
    subject_id character varying(160) NOT NULL,
    delegator_id character varying(160),
    project_id character varying(160) NOT NULL,
    resource_kind character varying(160) NOT NULL,
    resource_id character varying(160) NOT NULL,
    idempotency_key character varying(160) NOT NULL,
    request_schema_revision character varying(64) NOT NULL,
    release_id character varying(160),
    request_digest character varying(71) NOT NULL,
    envelope_json jsonb NOT NULL,
    status_code smallint NOT NULL,
    result_json jsonb NOT NULL,
    audit_session_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_commands_caller_kind CHECK (((caller_kind)::text = ANY ((ARRAY['human'::character varying, 'agent'::character varying, 'executor'::character varying])::text[]))),
    CONSTRAINT ck_commands_envelope_object CHECK ((jsonb_typeof(envelope_json) = 'object'::text)),
    CONSTRAINT ck_commands_result_object CHECK ((jsonb_typeof(result_json) = 'object'::text)),
    CONSTRAINT ck_commands_result_status CHECK (((status_code >= 200) AND (status_code < 500)))
);

CREATE TABLE cloudhelm.delegations (
    delegation_id character varying(160) NOT NULL,
    agent_subject_id character varying(160) NOT NULL,
    delegator_user_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    actions character varying(48)[] NOT NULL,
    issued_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    CONSTRAINT ck_delegations_delegation_action_count CHECK (((cardinality(actions) >= 1) AND (cardinality(actions) <= 20))),
    CONSTRAINT ck_delegations_delegation_actions_not_null CHECK ((array_position(actions, NULL::character varying) IS NULL)),
    CONSTRAINT ck_delegations_delegation_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_delegations_delegation_valid_interval CHECK ((expires_at > issued_at))
);

CREATE TABLE cloudhelm.delivery_remote_closeouts (
    id character varying(160) NOT NULL,
    credential_id character varying(160) NOT NULL,
    operation_id character varying(160),
    step_id character varying(160),
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    CONSTRAINT ck_delivery_remote_closeouts_bounded_payload CHECK ((octet_length((value_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.delivery_remote_credentials (
    credential_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    target_id character varying(160) NOT NULL,
    installation_id character varying(160) NOT NULL,
    token_digest bytea NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked boolean DEFAULT false NOT NULL,
    lock_revision integer DEFAULT 0 NOT NULL
);

CREATE TABLE cloudhelm.delivery_remote_grants (
    id character varying(160) NOT NULL,
    credential_id character varying(160) NOT NULL,
    operation_id character varying(160),
    step_id character varying(160),
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    CONSTRAINT ck_delivery_remote_grants_bounded_payload CHECK ((octet_length((value_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.delivery_remote_results (
    id character varying(160) NOT NULL,
    credential_id character varying(160) NOT NULL,
    operation_id character varying(160),
    step_id character varying(160),
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    CONSTRAINT ck_delivery_remote_results_bounded_payload CHECK ((octet_length((value_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.delivery_remote_samples (
    id character varying(160) NOT NULL,
    credential_id character varying(160) NOT NULL,
    operation_id character varying(160),
    step_id character varying(160),
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_delivery_remote_samples_bounded_payload CHECK ((octet_length((value_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.delivery_target_observations (
    observation_id character varying(160) NOT NULL,
    binding_id character varying(160) NOT NULL,
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_delivery_target_observations_bounded_observation CHECK ((octet_length((value_json)::text) <= 131072))
);

CREATE TABLE cloudhelm.delivery_targets (
    project_id character varying(160) NOT NULL,
    target_id character varying(160) NOT NULL,
    installation_id character varying(160) NOT NULL,
    physical_host_id character varying(160) NOT NULL,
    registration_json jsonb NOT NULL,
    digest character varying(71) NOT NULL,
    executor_reconciliation jsonb,
    CONSTRAINT ck_delivery_targets_bounded_executor_reconciliation CHECK (((jsonb_typeof(executor_reconciliation) = 'object'::text) AND (octet_length((executor_reconciliation)::text) <= 4096))),
    CONSTRAINT ck_delivery_targets_bounded_registration CHECK ((octet_length((registration_json)::text) <= 16384))
);

CREATE TABLE cloudhelm.deployment_approvals (
    plan_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    operation_id character varying(160) NOT NULL,
    delivery_id character varying(160),
    CONSTRAINT ck_deployment_approvals_bounded_payload CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 524288))),
    CONSTRAINT ck_deployment_approvals_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))
);

CREATE TABLE cloudhelm.deployment_closeouts (
    operation_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_deployment_closeouts_bounded_payload CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 524288))),
    CONSTRAINT ck_deployment_closeouts_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))
);

CREATE TABLE cloudhelm.deployment_plans (
    plan_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    delivery_id character varying(160),
    binding_id character varying(160) NOT NULL,
    release_id character varying(160) NOT NULL,
    config_revision_id character varying(160) NOT NULL,
    CONSTRAINT ck_deployment_plans_bounded_payload CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 524288))),
    CONSTRAINT ck_deployment_plans_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))
);

CREATE TABLE cloudhelm.device_sessions (
    session_id character varying(160) NOT NULL,
    user_id character varying(160) NOT NULL,
    token_digest bytea NOT NULL,
    issued_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    CONSTRAINT ck_device_sessions_session_digest_length CHECK ((octet_length(token_digest) = 32)),
    CONSTRAINT ck_device_sessions_session_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_device_sessions_session_valid_interval CHECK ((expires_at > issued_at))
);

CREATE TABLE cloudhelm.environment_bindings (
    binding_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    environment_id character varying(160) NOT NULL,
    target_id character varying(160) NOT NULL,
    installation_id character varying(160) NOT NULL,
    value_json jsonb NOT NULL,
    digest character varying(71) NOT NULL,
    environment_revision bigint DEFAULT 0 NOT NULL,
    config_revision bigint DEFAULT 0 NOT NULL,
    adopted_config_revision_id character varying(160),
    confirmed_plan_id character varying(160),
    confirmed_operation_id character varying(160),
    confirmed_release_id character varying(160),
    confirmed_config_revision_id character varying(160),
    confirmed_at timestamp with time zone,
    confirmed_state_source character varying(32) DEFAULT 'none'::character varying NOT NULL,
    target_plan_id character varying(160),
    target_release_id character varying(160),
    target_config_revision_id character varying(160),
    active_operation_id character varying(160),
    CONSTRAINT ck_environment_bindings_revisions CHECK ((((environment_revision >= 0) AND (environment_revision <= '9007199254740991'::bigint)) AND ((config_revision >= 0) AND (config_revision <= '9007199254740991'::bigint)))),
    CONSTRAINT ck_environment_bindings_confirmed_state_source CHECK ((confirmed_state_source)::text = ANY ((ARRAY['none'::character varying, 'deployment'::character varying, 'emergency_handback'::character varying])::text[]))
);

CREATE TABLE cloudhelm.environment_configs (
    config_revision_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_environment_configs_bounded_payload CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 524288))),
    CONSTRAINT ck_environment_configs_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))
);

CREATE TABLE cloudhelm.environment_revisions (
    binding_id character varying(160) NOT NULL,
    environment_revision bigint NOT NULL,
    plan_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE cloudhelm.environment_secrets (
    secret_version_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    binding_id character varying(160) NOT NULL,
    name character varying(80) NOT NULL,
    version bigint NOT NULL,
    secret_ref character varying(256) NOT NULL,
    kind character varying(16) NOT NULL,
    content_sha256 character varying(71) NOT NULL,
    size_bytes integer NOT NULL,
    filename character varying(255),
    created_by character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_environment_secrets_content_sha256 CHECK (((content_sha256)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_environment_secrets_kind CHECK (((kind)::text = ANY ((ARRAY['env'::character varying, 'file'::character varying])::text[]))),
    CONSTRAINT ck_environment_secrets_size_bounded CHECK (((size_bytes >= 1) AND (size_bytes <= 262144))),
    CONSTRAINT ck_environment_secrets_version_positive CHECK (((version >= 1) AND (version <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.environment_secret_payloads (
    secret_version_id character varying(160) NOT NULL,
    ciphertext bytea NOT NULL,
    CONSTRAINT ck_environment_secret_payloads_ciphertext_bounded CHECK (((octet_length(ciphertext) >= 54) AND (octet_length(ciphertext) <= 262197)))
);

CREATE TABLE cloudhelm.environment_config_files (
    file_version_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    binding_id character varying(160) NOT NULL,
    slot_name character varying(80) NOT NULL,
    version bigint NOT NULL,
    content_sha256 character varying(71) NOT NULL,
    size_bytes integer NOT NULL,
    content_utf8 text NOT NULL,
    created_by character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_environment_config_files_content_bounded CHECK ((octet_length(content_utf8) <= 65536)),
    CONSTRAINT ck_environment_config_files_content_sha256 CHECK (((content_sha256)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_environment_config_files_size_bounded CHECK (((size_bytes >= 0) AND (size_bytes <= 65536))),
    CONSTRAINT ck_environment_config_files_version_positive CHECK (((version >= 1) AND (version <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.event_log (
    event_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    aggregate_kind character varying(160) NOT NULL,
    aggregate_id character varying(160) NOT NULL,
    aggregate_version bigint NOT NULL,
    event_type character varying(160) NOT NULL,
    schema_version character varying(160) NOT NULL,
    correlation_id character varying(160),
    payload jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_event_log_aggregate_version CHECK (((aggregate_version >= 0) AND (aggregate_version <= '9007199254740991'::bigint))),
    CONSTRAINT ck_event_log_payload_object CHECK ((jsonb_typeof(payload) = 'object'::text))
);

CREATE TABLE cloudhelm.human_test_sessions (
    session_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    round_id character varying(160) NOT NULL,
    revision bigint NOT NULL,
    state character varying(24) NOT NULL,
    record_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_human_test_sessions_record_bounded CHECK (((jsonb_typeof(record_json) = 'object'::text) AND (octet_length((record_json)::text) <= 131072))),
    CONSTRAINT ck_human_test_sessions_record_identity CHECK (((NOT ((record_json ->> 'session_id'::text) IS DISTINCT FROM (session_id)::text)) AND (NOT ((record_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((record_json ->> 'task_id'::text) IS DISTINCT FROM (task_id)::text)) AND (NOT ((record_json ->> 'round_id'::text) IS DISTINCT FROM (round_id)::text)) AND (NOT ((record_json ->> 'revision'::text) IS DISTINCT FROM (revision)::text)) AND (NOT ((record_json ->> 'state'::text) IS DISTINCT FROM (state)::text)))),
    CONSTRAINT ck_human_test_sessions_revision CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_human_test_sessions_state CHECK (((state)::text = ANY ((ARRAY['preparing'::character varying, 'awaiting_human'::character varying, 'testing'::character varying, 'completed'::character varying, 'expired'::character varying, 'cancelled'::character varying])::text[])))
);

CREATE TABLE cloudhelm.merge_queue (
    entry_id character varying(160) NOT NULL,
    "position" bigint NOT NULL,
    project_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    target_branch character varying(200) NOT NULL,
    task_id character varying(160) NOT NULL,
    state character varying(24) NOT NULL,
    record_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_merge_queue_bounded CHECK (((jsonb_typeof(record_json) = 'object'::text) AND (octet_length((record_json)::text) <= 65536))),
    CONSTRAINT ck_merge_queue_branch_identity CHECK (((NOT (((record_json #>> '{source,source_id}'::text[]) IS DISTINCT FROM (source_id)::text))) AND (NOT (((record_json #>> '{source,target_branch}'::text[]) IS DISTINCT FROM (target_branch)::text))))),
    CONSTRAINT ck_merge_queue_state CHECK (((state)::text = ANY ((ARRAY['queued'::character varying, 'preparing'::character varying, 'awaiting_evidence'::character varying, 'applying'::character varying, 'merged'::character varying, 'conflict'::character varying, 'withdrawn'::character varying])::text[])))
);

ALTER TABLE cloudhelm.merge_queue ALTER COLUMN "position" ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME cloudhelm.merge_queue_position_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

CREATE TABLE cloudhelm.model_config_commands (
    command_id character varying(160) NOT NULL,
    scope_key character varying(200) NOT NULL,
    user_id character varying(160) NOT NULL,
    action character varying(48) NOT NULL,
    idempotency_key character varying(160) NOT NULL,
    request_digest character varying(71) NOT NULL,
    status_code smallint NOT NULL,
    result_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_model_config_commands_result_bounded CHECK ((octet_length((result_json)::text) <= 65536)),
    CONSTRAINT ck_model_config_commands_result_status CHECK (((status_code >= 200) AND (status_code < 500)))
);

CREATE TABLE cloudhelm.model_config_defaults (
    scope_key character varying(200) NOT NULL,
    scope_kind character varying(16) NOT NULL,
    project_id character varying(160),
    config_id character varying(80) NOT NULL,
    updated_by_user_id character varying(160) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_model_config_defaults_scope_key_binding CHECK (((((scope_kind)::text = 'global'::text) AND (project_id IS NULL) AND ((scope_key)::text = 'global'::text)) OR (((scope_kind)::text = 'project'::text) AND (project_id IS NOT NULL) AND ((scope_key)::text = ('project:'::text || (project_id)::text))))),
    CONSTRAINT ck_model_config_defaults_scope_kind CHECK (((scope_kind)::text = ANY ((ARRAY['global'::character varying, 'project'::character varying])::text[])))
);

CREATE TABLE cloudhelm.model_config_revisions (
    config_id character varying(80) NOT NULL,
    revision bigint NOT NULL,
    scope_kind character varying(16) NOT NULL,
    project_id character varying(160),
    display_name character varying(160) NOT NULL,
    api_protocol character varying(32) NOT NULL,
    base_url character varying(512) NOT NULL,
    auth_mode character varying(16) NOT NULL,
    secret_version_id character varying(160),
    request_options_json jsonb NOT NULL,
    models_json jsonb NOT NULL,
    default_model_name character varying(160) NOT NULL,
    price_revision character varying(80) NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    created_by_user_id character varying(160) NOT NULL,
    source_command_id character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT ck_model_config_revisions_api_protocol CHECK (((api_protocol)::text = ANY ((ARRAY['openai_responses'::character varying, 'openai_chat_completions'::character varying, 'anthropic_messages'::character varying])::text[]))),
    CONSTRAINT ck_model_config_revisions_auth_binding CHECK (((((auth_mode)::text = 'secret_store'::text) AND (secret_version_id IS NOT NULL)) OR (((auth_mode)::text = 'none'::text) AND (secret_version_id IS NULL)))),
    CONSTRAINT ck_model_config_revisions_auth_mode CHECK (((auth_mode)::text = ANY ((ARRAY['secret_store'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_model_config_revisions_models_bounded CHECK ((octet_length((models_json)::text) <= 65536)),
    CONSTRAINT ck_model_config_revisions_request_options_bounded CHECK ((octet_length((request_options_json)::text) <= 4096)),
    CONSTRAINT ck_model_config_revisions_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_model_config_revisions_scope_kind CHECK (((scope_kind)::text = ANY ((ARRAY['global'::character varying, 'project'::character varying])::text[]))),
    CONSTRAINT ck_model_config_revisions_scope_project_binding CHECK (((((scope_kind)::text = 'global'::text) AND (project_id IS NULL)) OR (((scope_kind)::text = 'project'::text) AND (project_id IS NOT NULL))))
);

CREATE TABLE cloudhelm.model_config_secrets (
    secret_version_id character varying(160) NOT NULL,
    scope_kind character varying(16) NOT NULL,
    project_id character varying(160),
    config_id character varying(80) NOT NULL,
    algorithm character varying(32) NOT NULL,
    nonce bytea NOT NULL,
    ciphertext bytea NOT NULL,
    tag bytea NOT NULL,
    key_hint character varying(32) NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    created_by_user_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_model_config_secrets_ciphertext_bounded CHECK (((octet_length(ciphertext) >= 1) AND (octet_length(ciphertext) <= 8192))),
    CONSTRAINT ck_model_config_secrets_nonce_length CHECK ((octet_length(nonce) = 16)),
    CONSTRAINT ck_model_config_secrets_scope_kind CHECK (((scope_kind)::text = ANY ((ARRAY['global'::character varying, 'project'::character varying])::text[]))),
    CONSTRAINT ck_model_config_secrets_scope_project_binding CHECK (((((scope_kind)::text = 'global'::text) AND (project_id IS NULL)) OR (((scope_kind)::text = 'project'::text) AND (project_id IS NOT NULL)))),
    CONSTRAINT ck_model_config_secrets_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'revoked'::character varying])::text[]))),
    CONSTRAINT ck_model_config_secrets_tag_length CHECK ((octet_length(tag) = 32))
);

CREATE TABLE cloudhelm.outbox (
    event_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    dispatched_at timestamp with time zone
);

CREATE TABLE cloudhelm.preview_authorizations (
    authorization_id character varying(160) NOT NULL,
    environment_id character varying(160) NOT NULL,
    subject_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    state character varying(16) NOT NULL,
    ticket_digest character varying(64) NOT NULL,
    session_digest character varying(64),
    record_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_preview_authorizations_record_bounded CHECK (((jsonb_typeof(record_json) = 'object'::text) AND (octet_length((record_json)::text) <= 131072))),
    CONSTRAINT ck_preview_authorizations_record_identity CHECK (((NOT ((record_json ->> 'environment_id'::text) IS DISTINCT FROM (environment_id)::text)) AND (NOT ((record_json ->> 'command_id'::text) IS DISTINCT FROM (command_id)::text)) AND (NOT ((record_json ->> 'state'::text) IS DISTINCT FROM (state)::text)) AND (NOT ((record_json #>> '{binding,authorization_id}'::text[]) IS DISTINCT FROM (authorization_id)::text)) AND (NOT ((record_json #>> '{binding,subject_id}'::text[]) IS DISTINCT FROM (subject_id)::text)))),
    CONSTRAINT ck_preview_authorizations_state CHECK (((state)::text = ANY ((ARRAY['active'::character varying, 'revoking'::character varying, 'revoked'::character varying])::text[])))
);

CREATE TABLE cloudhelm.preview_environment_intents (
    operation_id character varying(160) NOT NULL,
    environment_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    action character varying(16) NOT NULL,
    request_json jsonb NOT NULL,
    reason character varying(160),
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE cloudhelm.preview_environments (
    environment_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    state character varying(24) NOT NULL,
    entry_origin character varying(512),
    record_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_preview_environments_record_bounded CHECK (((jsonb_typeof(record_json) = 'object'::text) AND (octet_length((record_json)::text) <= 65536))),
    CONSTRAINT ck_preview_environments_record_identity CHECK (((NOT ((record_json ->> 'environment_id'::text) IS DISTINCT FROM (environment_id)::text)) AND (NOT ((record_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((record_json ->> 'task_id'::text) IS DISTINCT FROM (task_id)::text)) AND (NOT ((record_json ->> 'state'::text) IS DISTINCT FROM (state)::text)) AND (NOT ((record_json ->> 'entry_origin'::text) IS DISTINCT FROM (entry_origin)::text)))),
    CONSTRAINT ck_preview_environments_state CHECK (((state)::text = ANY ((ARRAY['preparing'::character varying, 'ready'::character varying, 'stopping'::character varying, 'stopped'::character varying, 'failed'::character varying])::text[])))
);

CREATE TABLE cloudhelm.git_credentials (
    credential_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    kind character varying(32) NOT NULL,
    label character varying(120) NOT NULL,
    key_hint character varying(80) NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    created_by character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_git_credentials_kind CHECK (((kind)::text = ANY ((ARRAY['https_basic'::character varying, 'ssh_key'::character varying])::text[]))),
    CONSTRAINT ck_git_credentials_revocation_state CHECK (((((status)::text = 'active'::text) AND (revoked_at IS NULL)) OR (((status)::text = 'revoked'::text) AND (revoked_at IS NOT NULL)))),
    CONSTRAINT ck_git_credentials_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'revoked'::character varying])::text[])))
);

CREATE TABLE cloudhelm.git_credential_payloads (
    credential_id character varying(160) NOT NULL,
    ciphertext bytea NOT NULL,
    CONSTRAINT ck_git_credential_payloads_ciphertext_bounded CHECK (((octet_length(ciphertext) >= 54) AND (octet_length(ciphertext) <= 65589)))
);

CREATE TABLE cloudhelm.repositories (
    repository_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_revision bigint NOT NULL,
    kind character varying(32) NOT NULL,
    repository_url character varying(1024),
    credential_id character varying(160),
    target_branch character varying(200) NOT NULL,
    subdirectory character varying(512) DEFAULT ''::character varying NOT NULL,
    latest_source_revision_id character varying(160),
    latest_commit character varying(64),
    source_json jsonb NOT NULL,
    source_digest character varying(71) NOT NULL,
    registered_by_command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    registered_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_repositories_kind CHECK (((kind)::text = ANY ((ARRAY['managed_bare'::character varying, 'external'::character varying])::text[]))),
    CONSTRAINT ck_repositories_latest_commit CHECK (((latest_commit IS NULL) OR ((latest_commit)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text))),
    CONSTRAINT ck_repositories_source_bounded CHECK (((jsonb_typeof(source_json) = 'object'::text) AND (octet_length((source_json)::text) <= 16384))),
    CONSTRAINT ck_repositories_source_digest CHECK (((source_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_repositories_source_identity CHECK (((NOT ((source_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((source_json ->> 'source_id'::text) IS DISTINCT FROM (repository_id)::text)) AND (NOT ((source_json ->> 'source_revision'::text) IS DISTINCT FROM (source_revision)::text)) AND (NOT ((source_json ->> 'kind'::text) IS DISTINCT FROM (kind)::text)) AND (NOT ((source_json ->> 'target_branch'::text) IS DISTINCT FROM (target_branch)::text)) AND (NOT ((source_json ->> 'source_prefix'::text) IS DISTINCT FROM (subdirectory)::text)))),
    CONSTRAINT ck_repositories_source_revision CHECK (((source_revision >= 0) AND (source_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.source_revisions (
    source_revision_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    repository_id character varying(160) NOT NULL,
    branch character varying(200) NOT NULL,
    commit_sha character varying(64) NOT NULL,
    subdirectory character varying(512) DEFAULT ''::character varying NOT NULL,
    tree_id character varying(64) NOT NULL,
    file_manifest_digest character varying(71) NOT NULL,
    git_ref character varying(256) NOT NULL,
    origin_kind character varying(32) NOT NULL,
    origin_operation_id character varying(160),
    value_json jsonb NOT NULL,
    digest character varying(71) NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_source_revisions_commit_sha CHECK (((commit_sha)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)),
    CONSTRAINT ck_source_revisions_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_source_revisions_file_manifest_digest CHECK (((file_manifest_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_source_revisions_git_ref_identity CHECK (((git_ref)::text = ('refs/cloudhelm/revisions/'::text || (source_revision_id)::text))),
    CONSTRAINT ck_source_revisions_origin_kind CHECK (((origin_kind)::text = ANY ((ARRAY['git_url'::character varying, 'empty_repo'::character varying, 'git_fetch'::character varying, 'merge'::character varying])::text[]))),
    CONSTRAINT ck_source_revisions_tree_id CHECK (((tree_id)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)),
    CONSTRAINT ck_source_revisions_value_bounded CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 16384))),
    CONSTRAINT ck_source_revisions_value_identity CHECK (((NOT ((value_json ->> 'source_revision_id'::text) IS DISTINCT FROM (source_revision_id)::text)) AND (NOT ((value_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((value_json ->> 'repository_id'::text) IS DISTINCT FROM (repository_id)::text)) AND (NOT ((value_json ->> 'branch'::text) IS DISTINCT FROM (branch)::text)) AND (NOT ((value_json ->> 'commit_sha'::text) IS DISTINCT FROM (commit_sha)::text)) AND (NOT ((value_json ->> 'subdirectory'::text) IS DISTINCT FROM (subdirectory)::text)) AND (NOT ((value_json ->> 'tree_id'::text) IS DISTINCT FROM (tree_id)::text)) AND (NOT ((value_json ->> 'file_manifest_digest'::text) IS DISTINCT FROM (file_manifest_digest)::text)) AND (NOT ((value_json ->> 'git_ref'::text) IS DISTINCT FROM (git_ref)::text))))
);

CREATE TABLE cloudhelm.project_policies (
    project_id character varying(160) NOT NULL,
    policy_revision bigint DEFAULT '1'::bigint NOT NULL,
    authorization_revision bigint DEFAULT '1'::bigint NOT NULL,
    CONSTRAINT ck_project_policies_authorization_revision_positive CHECK (((authorization_revision >= 1) AND (authorization_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_project_policies_policy_revision_positive CHECK (((policy_revision >= 1) AND (policy_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.repository_operations (
    operation_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    repository_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    expected_project_revision bigint NOT NULL,
    accepted_project_revision bigint NOT NULL,
    request_json jsonb NOT NULL,
    command_request_digest character varying(71) NOT NULL,
    spec_json jsonb NOT NULL,
    request_digest character varying(71) NOT NULL,
    source_revision_id character varying(160),
    accepted_at timestamp with time zone DEFAULT now() NOT NULL,
    registered_at timestamp with time zone,
    failure_code character varying(80),
    failed_at timestamp with time zone,
    CONSTRAINT ck_repository_operations_confirmed_failure CHECK ((((failure_code IS NULL) AND (failed_at IS NULL)) OR (((failure_code)::text = ANY ((ARRAY['git_import_fetch_failed'::character varying, 'source_import_verification_failed'::character varying])::text[])) AND (failed_at IS NOT NULL) AND (registered_at IS NULL) AND (source_revision_id IS NULL)))),
    CONSTRAINT ck_repository_operations_operation_identity CHECK ((((operation_id)::text = ('source-import-'::text || (command_id)::text)) AND ((((spec_json ->> 'kind'::text) = ANY (ARRAY['git_url'::text, 'empty_repo'::text])) AND ((repository_id)::text = ANY (ARRAY[('repo-'::text || (command_id)::text), ('source-'::text || (command_id)::text)]))) OR (((spec_json ->> 'kind'::text) = 'git_fetch'::text) AND ((repository_id)::text <> ''::text))))),
    CONSTRAINT ck_repository_operations_project_revision CHECK ((((expected_project_revision >= 1) AND (expected_project_revision <= '9007199254740990'::bigint)) AND (accepted_project_revision = (expected_project_revision + 1)))),
    CONSTRAINT ck_repository_operations_registration_complete CHECK ((((registered_at IS NULL) AND (source_revision_id IS NULL)) OR ((registered_at IS NOT NULL) AND (source_revision_id IS NOT NULL) AND (failure_code IS NULL) AND (failed_at IS NULL)))),
    CONSTRAINT ck_repository_operations_request_binding CHECK (((jsonb_typeof(request_json) = 'object'::text) AND (octet_length((request_json)::text) <= 4096) AND (NOT ((request_json ->> 'expected_project_revision'::text) IS DISTINCT FROM (expected_project_revision)::text)))),
    CONSTRAINT ck_repository_operations_request_digests CHECK ((((command_request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text) AND ((request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_repository_operations_spec_binding CHECK (((jsonb_typeof(spec_json) = 'object'::text) AND (octet_length((spec_json)::text) <= 16384) AND ((spec_json ->> 'kind'::text) = ANY (ARRAY['git_url'::text, 'empty_repo'::text, 'git_fetch'::text])) AND (NOT ((spec_json #>> '{source,project_id}'::text[]) IS DISTINCT FROM (project_id)::text)) AND (NOT ((spec_json #>> '{source,source_id}'::text[]) IS DISTINCT FROM (repository_id)::text)) AND ((((spec_json ->> 'kind'::text) = 'empty_repo'::text) AND (NOT ((spec_json -> 'repository_url'::text) IS DISTINCT FROM 'null'::jsonb))) OR (((spec_json ->> 'kind'::text) = ANY (ARRAY['git_url'::text, 'git_fetch'::text])) AND (jsonb_typeof((spec_json -> 'repository_url'::text)) = 'string'::text) AND (jsonb_typeof((spec_json -> 'git_ref'::text)) = 'string'::text)))))
);

CREATE TABLE cloudhelm.projects (
    project_id character varying(160) NOT NULL,
    name character varying(160) NOT NULL,
    owner_user_id character varying(160) NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    default_budget_amount character varying(25) DEFAULT '10'::character varying NOT NULL,
    default_budget_currency character varying(3) DEFAULT 'USD'::character varying NOT NULL,
    default_collaboration_mode character varying(16) DEFAULT 'single'::character varying NOT NULL,
    max_auto_continue_rounds integer DEFAULT 8 NOT NULL,
    max_auto_rework_attempts integer DEFAULT 3 NOT NULL,
    incident_investigation_budget_amount character varying(25) DEFAULT '2'::character varying NOT NULL,
    default_deployment_binding_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
    delivery_policy jsonb DEFAULT '{}'::jsonb NOT NULL,
    web_access_enabled boolean DEFAULT false NOT NULL,
    web_allowed_domains jsonb,
    default_human_test character varying(16) DEFAULT 'disabled'::character varying NOT NULL,
    default_human_test_skip_allowed boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_projects_project_default_budget_amount CHECK (((default_budget_amount)::text ~ '^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$'::text)),
    CONSTRAINT ck_projects_project_default_budget_currency CHECK (((default_budget_currency)::text = ANY ((ARRAY['USD'::character varying, 'CNY'::character varying])::text[]))),
    CONSTRAINT ck_projects_project_default_collaboration_mode CHECK (((default_collaboration_mode)::text = ANY ((ARRAY['single'::character varying, 'multi'::character varying])::text[]))),
    CONSTRAINT ck_projects_project_default_deployment_binding_ids CHECK (((jsonb_typeof(default_deployment_binding_ids) = 'array'::text) AND (octet_length((default_deployment_binding_ids)::text) <= 8192))),
    CONSTRAINT ck_projects_project_default_human_test CHECK (((default_human_test)::text = ANY ((ARRAY['disabled'::character varying, 'required'::character varying])::text[]))),
    CONSTRAINT ck_projects_project_default_human_test_skip_allowed CHECK ((((default_human_test)::text = 'required'::text) OR (NOT default_human_test_skip_allowed))),
    CONSTRAINT ck_projects_project_incident_investigation_budget_amount CHECK (((incident_investigation_budget_amount)::text ~ '^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$'::text)),
    CONSTRAINT ck_projects_project_max_auto_continue_rounds CHECK (((max_auto_continue_rounds >= 0) AND (max_auto_continue_rounds <= 32))),
    CONSTRAINT ck_projects_project_max_auto_rework_attempts CHECK (((max_auto_rework_attempts >= 0) AND (max_auto_rework_attempts <= 16))),
    CONSTRAINT ck_projects_project_name_length CHECK (((length((name)::text) >= 1) AND (length((name)::text) <= 160))),
    CONSTRAINT ck_projects_project_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_projects_project_web_allowed_domains CHECK (((web_allowed_domains IS NULL) OR ((jsonb_typeof(web_allowed_domains) = 'array'::text) AND (octet_length((web_allowed_domains)::text) <= 8192))))
);

CREATE TABLE cloudhelm.registry_credentials (
    credential_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    name character varying(80) NOT NULL,
    registry_host character varying(255) NOT NULL,
    auth_kind character varying(16) NOT NULL,
    username character varying(255),
    secret_sha256 character varying(71) NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    created_by character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_registry_credentials_auth_kind CHECK (((auth_kind)::text = ANY ((ARRAY['basic'::character varying, 'bearer'::character varying])::text[]))),
    CONSTRAINT ck_registry_credentials_secret_sha256 CHECK (((secret_sha256)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_registry_credentials_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'revoked'::character varying])::text[])))
);

CREATE TABLE cloudhelm.registry_credential_payloads (
    credential_id character varying(160) NOT NULL,
    ciphertext bytea NOT NULL,
    CONSTRAINT ck_registry_credential_payloads_ciphertext_bounded CHECK (((octet_length(ciphertext) >= 54) AND (octet_length(ciphertext) <= 16437)))
);

CREATE TABLE cloudhelm.releases (
    release_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_kind character varying(32) NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    build_operation_id character varying(160) NOT NULL,
    validation_operation_id character varying(160) NOT NULL,
    variant_digest character varying(71) NOT NULL,
    release_input_digest character varying(71) NOT NULL,
    task_id character varying(160),
    delivery_id character varying(160),
    digest character varying(71) NOT NULL,
    value_json jsonb NOT NULL,
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    revoked_at timestamp with time zone,
    revoked_reason character varying(160),
    revoked_by_command_id character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT uq_releases_project_input_digest UNIQUE (project_id, release_input_digest),
    CONSTRAINT ck_releases_source_kind CHECK (source_kind IN ('source_revision', 'task_merge')),
    CONSTRAINT ck_releases_source_task CHECK (
        (source_kind = 'source_revision' AND task_id IS NULL)
        OR (source_kind = 'task_merge' AND task_id IS NOT NULL)
    ),
    CONSTRAINT ck_releases_bounded_payload CHECK (((jsonb_typeof(value_json) = 'object'::text) AND (octet_length((value_json)::text) <= 524288))),
    CONSTRAINT ck_releases_digest CHECK (((digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_releases_variant_digest CHECK (((variant_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_releases_input_digest CHECK (((release_input_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))
);

CREATE TABLE cloudhelm.resource_pools (
    host_resource_pool_id character varying(160) NOT NULL,
    physical_host_id character varying(160) NOT NULL,
    registration_json jsonb NOT NULL,
    lock_revision bigint DEFAULT '1'::bigint NOT NULL,
    CONSTRAINT ck_resource_pools_lock_revision CHECK (((lock_revision >= 1) AND (lock_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.resource_reservations (
    reservation_id character varying(160) NOT NULL,
    host_resource_pool_id character varying(160) NOT NULL,
    executor_instance_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    request_json jsonb NOT NULL,
    allocation_json jsonb NOT NULL,
    receipt_json jsonb,
    receipt_sequence bigint DEFAULT '0'::bigint NOT NULL,
    CONSTRAINT ck_resource_reservations_receipt_sequence CHECK (((receipt_sequence >= 0) AND (receipt_sequence <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.resource_runner_credentials (
    credential_id character varying(160) NOT NULL,
    host_resource_pool_id character varying(160) NOT NULL,
    token_digest bytea NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked boolean DEFAULT false NOT NULL,
    lock_revision integer DEFAULT 0 NOT NULL
);

CREATE TABLE cloudhelm.resource_runners (
    executor_instance_id character varying(160) NOT NULL,
    host_resource_pool_id character varying(160) NOT NULL,
    registration_json jsonb NOT NULL
);

CREATE TABLE cloudhelm.role_bindings (
    binding_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    user_id character varying(160) NOT NULL,
    role character varying(32) NOT NULL,
    actions character varying(48)[] NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_role_bindings_binding_action_count CHECK (((cardinality(actions) >= 1) AND (cardinality(actions) <= 20))),
    CONSTRAINT ck_role_bindings_binding_actions_not_null CHECK ((array_position(actions, NULL::character varying) IS NULL)),
    CONSTRAINT ck_role_bindings_binding_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_role_bindings_binding_supported_role CHECK (((role)::text = ANY ((ARRAY['developer'::character varying, 'reviewer'::character varying, 'tester'::character varying, 'deployment_approver'::character varying])::text[])))
);

CREATE TABLE cloudhelm.runtime_baseline (
    installation_id character varying(160) NOT NULL,
    singleton_key smallint DEFAULT '1'::smallint NOT NULL,
    mode character varying(32) NOT NULL,
    initialization_operation_id character varying(160) NOT NULL,
    business_revision character varying(32) NOT NULL,
    application_name character varying(160) NOT NULL,
    application_version character varying(160) NOT NULL,
    dbos_sdk_version character varying(32) NOT NULL,
    dbos_schema character varying(63) NOT NULL,
    dbos_schema_version integer,
    dbos_initialized boolean DEFAULT false NOT NULL,
    postgresql_version_num integer NOT NULL,
    initialized_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_runtime_baseline_ready_requires_initialization CHECK ((((mode)::text <> 'ready'::text) OR (dbos_initialized AND (initialized_at IS NOT NULL)))),
    CONSTRAINT ck_runtime_baseline_runtime_mode CHECK (((mode)::text = ANY ((ARRAY['initializing'::character varying, 'ready'::character varying, 'recovery_required'::character varying])::text[]))),
    CONSTRAINT ck_runtime_baseline_single_installation CHECK ((singleton_key = 1))
);

CREATE TABLE cloudhelm.sync_dispatch_events (
    project_id character varying(160) NOT NULL,
    cursor bigint NOT NULL,
    event_id character varying(160) NOT NULL,
    dispatched_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_sync_dispatch_events_cursor_range CHECK (((cursor > 0) AND (cursor <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.sync_streams (
    project_id character varying(160) NOT NULL,
    stream_id character varying(160) NOT NULL,
    last_cursor bigint DEFAULT 0 NOT NULL,
    retained_from bigint DEFAULT 0 NOT NULL,
    CONSTRAINT ck_sync_streams_cursor_range CHECK (((0 <= retained_from) AND (retained_from <= last_cursor) AND (last_cursor <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.task_completion_reports (
    report_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    report_json jsonb NOT NULL,
    report_digest character varying(71) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_task_completion_reports_report_bounded CHECK ((octet_length((report_json)::text) <= 262144))
);

CREATE TABLE cloudhelm.task_declarations (
    declaration_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    declaration_json jsonb NOT NULL,
    declaration_digest character varying(71) NOT NULL,
    created_by_command_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_task_declarations_declaration_bounded CHECK ((octet_length((declaration_json)::text) <= 32768))
);

CREATE TABLE cloudhelm.task_evidence_links (
    task_id character varying(160) NOT NULL,
    evidence_key character varying(71) NOT NULL,
    input_validity_revision bigint NOT NULL,
    input_set_key character varying(71) NOT NULL,
    applicability character varying(16) NOT NULL,
    rule_id character varying(160) NOT NULL,
    rule_revision character varying(160) NOT NULL,
    reason_code character varying(160) NOT NULL,
    CONSTRAINT ck_task_evidence_links_evidence_applicability CHECK (((applicability)::text = ANY ((ARRAY['valid'::character varying, 'needs_review'::character varying, 'superseded'::character varying])::text[]))),
    CONSTRAINT ck_task_evidence_links_evidence_revision CHECK (((input_validity_revision >= 0) AND (input_validity_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.task_fact_sources (
    project_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    source_json jsonb NOT NULL,
    source_digest character varying(71) NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    registered_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_task_fact_sources_source_bounded CHECK ((octet_length((source_json)::text) <= 16384))
);

CREATE TABLE cloudhelm.task_inputs (
    task_id character varying(160) NOT NULL,
    input_validity_revision bigint NOT NULL,
    input_set_key character varying(71) NOT NULL,
    source_key character varying(71) NOT NULL,
    candidate_key character varying(71),
    human_conclusion_key character varying(71),
    CONSTRAINT ck_task_inputs_input_revision CHECK (((input_validity_revision >= 0) AND (input_validity_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.task_operation_links (
    task_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    operation_ref jsonb NOT NULL,
    owner_kind character varying(16) NOT NULL,
    owner_id character varying(160) NOT NULL,
    affects_completion boolean NOT NULL,
    attempt_id character varying(160) NOT NULL,
    executor_id character varying(160) NOT NULL,
    executor_generation bigint NOT NULL,
    input_set_key character varying(71) NOT NULL,
    effect_scope_digest character varying(71) NOT NULL,
    admitted_control_revision bigint NOT NULL,
    CONSTRAINT ck_task_operation_links_operation_control_revision CHECK (((admitted_control_revision >= 0) AND (admitted_control_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_task_operation_links_operation_generation CHECK (((executor_generation >= 0) AND (executor_generation <= '9007199254740991'::bigint))),
    CONSTRAINT ck_task_operation_links_operation_owner CHECK (((owner_kind)::text = ANY ((ARRAY['task'::character varying, 'shared'::character varying, 'independent'::character varying])::text[]))),
    CONSTRAINT ck_task_operation_links_owned_operation_task CHECK ((((owner_kind)::text <> 'task'::text) OR ((owner_id)::text = (task_id)::text)))
);

CREATE TABLE cloudhelm.task_operation_observations (
    observation_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    operation_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    record_digest character varying(71) NOT NULL,
    observation_json jsonb NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_task_operation_observations_observation_bounded CHECK ((octet_length((observation_json)::text) <= 32768))
);

CREATE TABLE cloudhelm.task_reference_records (
    reference_key character varying(71) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    registration_id character varying(160) NOT NULL,
    source_record_id character varying(160) NOT NULL,
    record_kind character varying(32) NOT NULL,
    reference_kind character varying(32) NOT NULL,
    object_id character varying(160) NOT NULL,
    revision character varying(160) NOT NULL,
    authority character varying(160),
    source_content_digest character varying(71) NOT NULL,
    record_digest character varying(71) NOT NULL,
    record_json jsonb NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    registered_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_task_reference_records_reference_bounded CHECK ((octet_length((record_json)::text) <= 131072))
);

CREATE TABLE cloudhelm.task_run_links (
    run_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    run_revision bigint NOT NULL,
    history_key character varying(71),
    fenced_control_revision bigint,
    CONSTRAINT ck_task_run_links_run_fence_revision CHECK (((fenced_control_revision >= 0) AND (fenced_control_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_task_run_links_run_link_revision CHECK (((run_revision >= 0) AND (run_revision <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.task_wait_conditions (
    wait_condition_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    required_for_completion boolean NOT NULL,
    state character varying(16) DEFAULT 'waiting'::character varying NOT NULL,
    input_set_key character varying(71),
    conclusion_evidence_key character varying(71),
    closed_control_revision bigint,
    resume_blocked_reason character varying(160),
    CONSTRAINT ck_task_wait_conditions_wait_conclusion_required CHECK ((((state)::text <> 'satisfied'::text) OR ((input_set_key IS NOT NULL) AND (conclusion_evidence_key IS NOT NULL)))),
    CONSTRAINT ck_task_wait_conditions_wait_control_revision CHECK (((closed_control_revision >= 0) AND (closed_control_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_task_wait_conditions_wait_state CHECK (((state)::text = ANY ((ARRAY['waiting'::character varying, 'satisfied'::character varying, 'closed'::character varying])::text[])))
);

CREATE TABLE cloudhelm.tasks (
    task_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    declaration_id character varying(160) NOT NULL,
    state character varying(16) DEFAULT 'draft'::character varying NOT NULL,
    version bigint DEFAULT '1'::bigint NOT NULL,
    control_revision bigint DEFAULT '0'::bigint NOT NULL,
    input_validity_revision bigint DEFAULT '0'::bigint NOT NULL,
    input_status character varying(16) DEFAULT 'needs_review'::character varying NOT NULL,
    operation_set_revision bigint DEFAULT '0'::bigint NOT NULL,
    ordinary_progress_closed boolean DEFAULT false NOT NULL,
    collaboration_mode character varying(16) DEFAULT 'single'::character varying NOT NULL,
    rework_base_commit character varying(64),
    cancel_command_id character varying(160),
    cancel_requested_at timestamp with time zone,
    cancel_requested_by jsonb,
    cancel_reason character varying(160),
    cancel_control_revision bigint,
    completion_report_id character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT ck_tasks_cancellation_complete CHECK ((((cancel_command_id IS NULL) AND (cancel_requested_at IS NULL) AND (cancel_requested_by IS NULL) AND (cancel_reason IS NULL) AND (cancel_control_revision IS NULL)) OR ((cancel_command_id IS NOT NULL) AND (cancel_requested_at IS NOT NULL) AND (cancel_requested_by IS NOT NULL) AND (cancel_reason IS NOT NULL) AND (cancel_control_revision IS NOT NULL) AND ((cancel_control_revision >= 0) AND (cancel_control_revision <= control_revision))))),
    CONSTRAINT ck_tasks_cancelled_has_intent CHECK ((((state)::text <> 'cancelled'::text) OR (cancel_requested_at IS NOT NULL))),
    CONSTRAINT ck_tasks_completion_excludes_cancel CHECK ((((state)::text <> 'completed'::text) OR (cancel_requested_at IS NULL))),
    CONSTRAINT ck_tasks_operation_set_revision CHECK (((operation_set_revision >= 0) AND (operation_set_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_tasks_task_collaboration_mode CHECK (((collaboration_mode)::text = ANY ((ARRAY['single'::character varying, 'multi'::character varying])::text[]))),
    CONSTRAINT ck_tasks_task_control_revision CHECK (((control_revision >= 0) AND (control_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_tasks_task_input_revision CHECK (((input_validity_revision >= 0) AND (input_validity_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_tasks_task_input_status CHECK (((input_status)::text = ANY ((ARRAY['valid'::character varying, 'needs_review'::character varying, 'superseded'::character varying])::text[]))),
    CONSTRAINT ck_tasks_task_report_required CHECK ((((state)::text = 'completed'::text) = (completion_report_id IS NOT NULL))),
    CONSTRAINT ck_tasks_task_state CHECK (((state)::text = ANY ((ARRAY['draft'::character varying, 'active'::character varying, 'paused'::character varying, 'waiting_input'::character varying, 'completed'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[]))),
    CONSTRAINT ck_tasks_task_version CHECK (((version >= 1) AND (version <= '9007199254740991'::bigint))),
    CONSTRAINT ck_tasks_terminal_progress_closed CHECK (((((state)::text <> ALL ((ARRAY['completed'::character varying, 'cancelled'::character varying])::text[])) AND (cancel_requested_at IS NULL)) OR ordinary_progress_closed))
);

CREATE TABLE cloudhelm.users (
    user_id character varying(160) NOT NULL,
    display_name character varying(160) NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_users_user_display_name_length CHECK (((length((display_name)::text) >= 1) AND (length((display_name)::text) <= 160))),
    CONSTRAINT ck_users_user_revision_positive CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_users_user_status CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'disabled'::character varying])::text[])))
);

CREATE TABLE cloudhelm.verification_dependencies (
    report_id character varying(160) NOT NULL,
    producer_key character varying(71) NOT NULL,
    task_id character varying(160) NOT NULL,
    applicability character varying(16) NOT NULL,
    CONSTRAINT ck_verification_dependencies_verification_applicability CHECK (((applicability)::text = ANY ((ARRAY['valid'::character varying, 'needs_review'::character varying])::text[])))
);

CREATE TABLE cloudhelm.work_items (
    work_item_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    declaration_id character varying(160) NOT NULL,
    revision bigint DEFAULT '1'::bigint NOT NULL,
    state character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    required boolean DEFAULT true NOT NULL,
    goal character varying(4096) NOT NULL,
    owner_session_id character varying(160),
    blocked_reason character varying(160),
    accepted_input_set_key character varying(71),
    acceptance_evidence_key character varying(71),
    run_requirements_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_work_items_run_requirements_bounded CHECK (((jsonb_typeof(run_requirements_json) = 'object'::text) AND (octet_length((run_requirements_json)::text) <= 32768))),
    CONSTRAINT ck_work_items_work_item_acceptance_evidence CHECK ((((state)::text <> 'accepted'::text) OR ((accepted_input_set_key IS NOT NULL) AND (acceptance_evidence_key IS NOT NULL)))),
    CONSTRAINT ck_work_items_work_item_revision CHECK (((revision >= 1) AND (revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_work_items_work_item_state CHECK (((state)::text = ANY ((ARRAY['pending'::character varying, 'ready'::character varying, 'running'::character varying, 'blocked'::character varying, 'submitted'::character varying, 'accepted'::character varying, 'failed'::character varying, 'cancelled'::character varying])::text[])))
);

CREATE TABLE cloudhelm.workflow_bindings (
    workflow_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    business_kind character varying(32) NOT NULL,
    business_id character varying(160) NOT NULL,
    process_type character varying(160) NOT NULL,
    advance_revision bigint NOT NULL,
    workflow_name character varying(160) NOT NULL,
    queue_name character varying(160) NOT NULL,
    application_name character varying(160) NOT NULL,
    application_version character varying(160) NOT NULL,
    request_digest character varying(71) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workflow_bindings_advance_revision CHECK (((advance_revision >= 0) AND (advance_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workflow_bindings_business_kind CHECK (((business_kind)::text = ANY ((ARRAY['task'::character varying, 'project'::character varying, 'workspace'::character varying, 'build'::character varying, 'deployment'::character varying, 'agent_run'::character varying, 'autopilot'::character varying])::text[])))
);

CREATE TABLE cloudhelm.workspace_candidates (
    candidate_id character varying(160) NOT NULL,
    workspace_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    work_item_id character varying(160) NOT NULL,
    owner_user_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    source_revision bigint NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    workspace_revision bigint NOT NULL,
    write_generation bigint NOT NULL,
    candidate_commit character varying(64) NOT NULL,
    parent_commit character varying(64) NOT NULL,
    freeze_operation_id character varying(160) NOT NULL,
    storage_id character varying(160) NOT NULL,
    snapshot_json jsonb NOT NULL,
    snapshot_digest character varying(71) NOT NULL,
    created_by_command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workspace_candidates_candidate_commit CHECK (((candidate_commit)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)),
    CONSTRAINT ck_workspace_candidates_parent_commit CHECK (((parent_commit)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)),
    CONSTRAINT ck_workspace_candidates_snapshot_bounded CHECK (((jsonb_typeof(snapshot_json) = 'object'::text) AND (octet_length((snapshot_json)::text) <= 32768))),
    CONSTRAINT ck_workspace_candidates_snapshot_digest CHECK (((snapshot_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspace_candidates_snapshot_identity CHECK (((NOT ((snapshot_json ->> 'candidate_id'::text) IS DISTINCT FROM (candidate_id)::text)) AND (NOT ((snapshot_json ->> 'source_revision_id'::text) IS DISTINCT FROM (source_revision_id)::text)) AND (NOT ((snapshot_json ->> 'candidate_kind'::text) IS DISTINCT FROM 'workspace_candidate'::text)) AND (NOT ((snapshot_json ->> 'candidate_commit'::text) IS DISTINCT FROM (candidate_commit)::text)) AND (NOT ((snapshot_json ->> 'parent_commit'::text) IS DISTINCT FROM (parent_commit)::text)) AND (NOT ((snapshot_json ->> 'freeze_operation_id'::text) IS DISTINCT FROM (freeze_operation_id)::text)) AND (NOT ((snapshot_json ->> 'storage_id'::text) IS DISTINCT FROM (storage_id)::text)) AND (NOT ((snapshot_json #>> '{binding,workspace_id}'::text[]) IS DISTINCT FROM (workspace_id)::text)) AND (NOT ((snapshot_json #>> '{binding,project_id}'::text[]) IS DISTINCT FROM (project_id)::text)) AND (NOT ((snapshot_json #>> '{binding,task_id}'::text[]) IS DISTINCT FROM (task_id)::text)) AND (NOT ((snapshot_json #>> '{binding,work_item_id}'::text[]) IS DISTINCT FROM (work_item_id)::text)) AND (NOT ((snapshot_json #>> '{binding,owner_user_id}'::text[]) IS DISTINCT FROM (owner_user_id)::text)) AND (NOT ((snapshot_json #>> '{binding,source_id}'::text[]) IS DISTINCT FROM (source_id)::text)) AND (NOT ((snapshot_json #>> '{binding,source_revision}'::text[]) IS DISTINCT FROM (source_revision)::text)) AND (NOT ((snapshot_json #>> '{binding,source_revision_id}'::text[]) IS DISTINCT FROM (source_revision_id)::text)) AND (NOT ((snapshot_json #>> '{binding,workspace_revision}'::text[]) IS DISTINCT FROM (workspace_revision)::text)) AND (NOT ((snapshot_json #>> '{binding,write_generation}'::text[]) IS DISTINCT FROM (write_generation)::text)))),
    CONSTRAINT ck_workspace_candidates_source_revision CHECK (((source_revision >= 0) AND (source_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_candidates_workspace_revision CHECK (((workspace_revision >= 0) AND (workspace_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_candidates_write_generation CHECK (((write_generation >= 0) AND (write_generation <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.workspace_development_environment_operations (
    operation_id character varying(160) NOT NULL,
    environment_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    workspace_id character varying(160) NOT NULL,
    action character varying(16) NOT NULL,
    operation_state character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    expected_environment_revision bigint NOT NULL,
    accepted_environment_revision bigint NOT NULL,
    workspace_revision bigint NOT NULL,
    write_generation bigint NOT NULL,
    binding_json jsonb NOT NULL,
    binding_digest character varying(71) NOT NULL,
    source_manifest_digest character varying(71) NOT NULL,
    data_revision character varying(96),
    data_generation bigint NOT NULL,
    request_json jsonb NOT NULL,
    command_request_digest character varying(71) NOT NULL,
    request_digest character varying(71) NOT NULL,
    observation_json jsonb,
    observation_digest character varying(71),
    command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    accepted_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_at timestamp with time zone,
    CONSTRAINT ck_workspace_development_environment_operations_action CHECK (((action)::text = ANY ((ARRAY['prepare'::character varying, 'suspend'::character varying, 'resume'::character varying, 'reset_data'::character varying, 'dispose'::character varying])::text[]))),
    CONSTRAINT ck_workspace_development_environment_operations_binding CHECK (((jsonb_typeof(binding_json) = 'object'::text) AND (octet_length((binding_json)::text) <= 16384) AND (NOT ((binding_json ->> 'workspace_id'::text) IS DISTINCT FROM (workspace_id)::text)) AND (NOT ((binding_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((binding_json ->> 'task_id'::text) IS DISTINCT FROM (task_id)::text)) AND COALESCE(((binding_json ->> 'base_commit'::text) ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text), false) AND (NOT ((binding_json ->> 'workspace_revision'::text) IS DISTINCT FROM (workspace_revision)::text)) AND (NOT ((binding_json ->> 'write_generation'::text) IS DISTINCT FROM (write_generation)::text)))),
    CONSTRAINT ck_workspace_development_environment_operations_binding_digest CHECK (((binding_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspace_development_environment_operations_closure_receipt CHECK (((((operation_state)::text = ANY ((ARRAY['pending'::character varying, 'unknown'::character varying])::text[])) AND (closed_at IS NULL)) OR (((operation_state)::text = ANY ((ARRAY['succeeded'::character varying, 'failed'::character varying])::text[])) AND (closed_at IS NOT NULL) AND (observation_json IS NOT NULL)))),
    CONSTRAINT ck_workspace_development_environment_operations_data_generation CHECK (((data_generation >= 0) AND (data_generation <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environment_operations_environment_rev CHECK ((((expected_environment_revision >= 0) AND (expected_environment_revision <= '9007199254740990'::bigint)) AND (accepted_environment_revision = (expected_environment_revision + 1)))),
    CONSTRAINT ck_workspace_development_environment_operations_observation CHECK ((((observation_json IS NULL) AND (observation_digest IS NULL)) OR ((observation_json IS NOT NULL) AND (observation_digest IS NOT NULL) AND ((observation_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text) AND (jsonb_typeof(observation_json) = 'object'::text) AND (octet_length((observation_json)::text) <= 32768) AND (NOT ((observation_json ->> 'operation_id'::text) IS DISTINCT FROM (operation_id)::text)) AND (NOT ((observation_json ->> 'request_digest'::text) IS DISTINCT FROM (request_digest)::text)) AND (NOT ((observation_json ->> 'environment_id'::text) IS DISTINCT FROM (environment_id)::text))))),
    CONSTRAINT ck_workspace_development_environment_operations_op_identity CHECK (((operation_id)::text = ((('workspace-dev-env-'::text || (action)::text) || '-'::text) || (command_id)::text))),
    CONSTRAINT ck_workspace_development_environment_operations_operation_state CHECK (((operation_state)::text = ANY ((ARRAY['pending'::character varying, 'unknown'::character varying, 'succeeded'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT ck_workspace_development_environment_operations_prepare_rev CHECK (((((action)::text = 'prepare'::text) AND (expected_environment_revision = 0)) OR (((action)::text <> 'prepare'::text) AND (expected_environment_revision > 0)))),
    CONSTRAINT ck_workspace_development_environment_operations_request CHECK (((jsonb_typeof(request_json) = 'object'::text) AND (octet_length((request_json)::text) <= 32768) AND (NOT ((request_json ->> 'operation_id'::text) IS DISTINCT FROM (operation_id)::text)) AND (NOT ((request_json ->> 'action'::text) IS DISTINCT FROM (action)::text)) AND (NOT ((request_json ->> 'environment_id'::text) IS DISTINCT FROM (environment_id)::text)) AND (NOT ((request_json -> 'binding'::text) IS DISTINCT FROM binding_json)))),
    CONSTRAINT ck_workspace_development_environment_operations_request_digests CHECK ((((command_request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text) AND ((request_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_workspace_development_environment_operations_source_digest CHECK (((source_manifest_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspace_development_environment_operations_workspace_rev CHECK (((workspace_revision >= 0) AND (workspace_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environment_operations_write_gen CHECK (((write_generation >= 0) AND (write_generation <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.workspace_development_environments (
    environment_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    workspace_id character varying(160) NOT NULL,
    work_item_id character varying(160) NOT NULL,
    owner_user_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    source_revision bigint NOT NULL,
    workspace_revision bigint NOT NULL,
    write_generation bigint NOT NULL,
    binding_json jsonb NOT NULL,
    binding_digest character varying(71) NOT NULL,
    profile_revision character varying(64) NOT NULL,
    storage_ref_json jsonb NOT NULL,
    toolchain_json jsonb,
    toolchain_digest character varying(71),
    source_manifest_digest character varying(71) NOT NULL,
    original_lock_digest character varying(71),
    dependency_cache_key character varying(71),
    migration_revision character varying(96),
    data_revision character varying(96),
    data_generation bigint NOT NULL,
    environment_revision bigint NOT NULL,
    state character varying(16) NOT NULL,
    runtime_fact_json jsonb,
    health_probe_json jsonb,
    ready_probe_json jsonb,
    stop_fact_json jsonb,
    created_by_command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workspace_development_environments_binding CHECK (((jsonb_typeof(binding_json) = 'object'::text) AND (octet_length((binding_json)::text) <= 16384) AND (NOT ((binding_json ->> 'workspace_id'::text) IS DISTINCT FROM (workspace_id)::text)) AND (NOT ((binding_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((binding_json ->> 'task_id'::text) IS DISTINCT FROM (task_id)::text)) AND (NOT ((binding_json ->> 'work_item_id'::text) IS DISTINCT FROM (work_item_id)::text)) AND (NOT ((binding_json ->> 'owner_user_id'::text) IS DISTINCT FROM (owner_user_id)::text)) AND (NOT ((binding_json ->> 'source_id'::text) IS DISTINCT FROM (source_id)::text)) AND (NOT ((binding_json ->> 'source_revision'::text) IS DISTINCT FROM (source_revision)::text)) AND COALESCE(((binding_json ->> 'base_commit'::text) ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text), false) AND (NOT ((binding_json ->> 'workspace_revision'::text) IS DISTINCT FROM (workspace_revision)::text)) AND (NOT ((binding_json ->> 'write_generation'::text) IS DISTINCT FROM (write_generation)::text)))),
    CONSTRAINT ck_workspace_development_environments_binding_digest CHECK (((binding_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspace_development_environments_data_generation CHECK (((data_generation >= 0) AND (data_generation <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environments_dependency_cache_key CHECK (((dependency_cache_key IS NULL) OR ((dependency_cache_key)::text ~ '^sha256:[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_workspace_development_environments_environment_id CHECK (((environment_id)::text ~ '^dev-env-[0-9a-f]{32}$'::text)),
    CONSTRAINT ck_workspace_development_environments_environment_revision CHECK (((environment_revision >= 1) AND (environment_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environments_original_lock_digest CHECK (((original_lock_digest IS NULL) OR ((original_lock_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_workspace_development_environments_profile_revision CHECK (((profile_revision)::text = ANY ((ARRAY['compose-dev-r1'::character varying, 'container-dev-r1'::character varying])::text[]))),
    CONSTRAINT ck_workspace_development_environments_source_digest CHECK (((source_manifest_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspace_development_environments_source_revision CHECK (((source_revision >= 0) AND (source_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environments_state CHECK (((state)::text = ANY ((ARRAY['preparing'::character varying, 'ready'::character varying, 'suspended'::character varying, 'failed'::character varying, 'disposed'::character varying])::text[]))),
    CONSTRAINT ck_workspace_development_environments_state_facts CHECK (((((state)::text <> 'ready'::text) OR ((runtime_fact_json IS NOT NULL) AND (NOT ((runtime_fact_json ->> 'status'::text) IS DISTINCT FROM 'running'::text)) AND (NOT ((runtime_fact_json -> 'binding'::text) IS DISTINCT FROM binding_json)) AND (NOT ((runtime_fact_json ->> 'source_manifest_digest'::text) IS DISTINCT FROM (source_manifest_digest)::text)) AND (NOT ((runtime_fact_json #>> '{runner,trust_source}'::text[]) IS DISTINCT FROM 'authenticated_dev_runner'::text)) AND ((health_probe_json IS NULL) OR ((NOT ((health_probe_json ->> 'outcome'::text) IS DISTINCT FROM 'passed'::text)) AND (NOT ((health_probe_json ->> 'process_id'::text) IS DISTINCT FROM (runtime_fact_json ->> 'process_id'::text))) AND (NOT ((health_probe_json -> 'binding'::text) IS DISTINCT FROM binding_json)) AND (NOT ((health_probe_json ->> 'source_manifest_digest'::text) IS DISTINCT FROM (source_manifest_digest)::text)) AND (NOT ((health_probe_json #>> '{runner,trust_source}'::text[]) IS DISTINCT FROM 'authenticated_dev_runner'::text)) AND (NOT ((health_probe_json #>> '{runner,runner_id}'::text[]) IS DISTINCT FROM (runtime_fact_json #>> '{runner,runner_id}'::text[]))) AND (NOT ((health_probe_json #>> '{runner,runner_generation}'::text[]) IS DISTINCT FROM (runtime_fact_json #>> '{runner,runner_generation}'::text[]))))) AND ((ready_probe_json IS NULL) OR ((NOT ((ready_probe_json ->> 'outcome'::text) IS DISTINCT FROM 'passed'::text)) AND (NOT ((ready_probe_json ->> 'process_id'::text) IS DISTINCT FROM (runtime_fact_json ->> 'process_id'::text))) AND (NOT ((ready_probe_json -> 'binding'::text) IS DISTINCT FROM binding_json)) AND (NOT ((ready_probe_json ->> 'source_manifest_digest'::text) IS DISTINCT FROM (source_manifest_digest)::text)) AND ((migration_revision IS NULL) OR ((ready_probe_json ->> 'observed_migration_revision'::text) IS NULL) OR (NOT ((ready_probe_json ->> 'observed_migration_revision'::text) IS DISTINCT FROM (migration_revision)::text))) AND (NOT ((ready_probe_json #>> '{runner,trust_source}'::text[]) IS DISTINCT FROM 'authenticated_dev_runner'::text)) AND (NOT ((ready_probe_json #>> '{runner,runner_id}'::text[]) IS DISTINCT FROM (runtime_fact_json #>> '{runner,runner_id}'::text[]))) AND (NOT ((ready_probe_json #>> '{runner,runner_generation}'::text[]) IS DISTINCT FROM (runtime_fact_json #>> '{runner,runner_generation}'::text[]))))))) AND (((state)::text <> ALL ((ARRAY['suspended'::character varying, 'disposed'::character varying])::text[])) OR ((stop_fact_json IS NOT NULL) AND (NOT ((stop_fact_json ->> 'outcome'::text) IS DISTINCT FROM 'confirmed_stopped'::text)) AND (NOT ((stop_fact_json -> 'binding'::text) IS DISTINCT FROM binding_json)) AND ((runtime_fact_json IS NULL) OR (NOT ((runtime_fact_json ->> 'status'::text) IS DISTINCT FROM 'stopped'::text))) AND (NOT ((stop_fact_json #>> '{runner,trust_source}'::text[]) IS DISTINCT FROM 'authenticated_dev_runner'::text)))))),
    CONSTRAINT ck_workspace_development_environments_storage_ref_bounded CHECK (((jsonb_typeof(storage_ref_json) = 'object'::text) AND (octet_length((storage_ref_json)::text) <= 4096) AND (NOT ((storage_ref_json ->> 'purpose'::text) IS DISTINCT FROM 'workspace'::text)))),
    CONSTRAINT ck_workspace_development_environments_toolchain_digest CHECK (((toolchain_digest IS NULL) OR ((toolchain_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_workspace_development_environments_toolchain_identity CHECK ((((toolchain_json IS NULL) AND (toolchain_digest IS NULL)) OR ((toolchain_json IS NOT NULL) AND (toolchain_digest IS NOT NULL) AND (jsonb_typeof(toolchain_json) = 'object'::text) AND (octet_length((toolchain_json)::text) <= 8192) AND (NOT ((toolchain_json ->> 'artifact_digest'::text) IS DISTINCT FROM (toolchain_digest)::text)) AND (NOT ((toolchain_json #>> '{artifact_ref,kind}'::text[]) IS DISTINCT FROM 'artifact'::text))))),
    CONSTRAINT ck_workspace_development_environments_workspace_revision CHECK (((workspace_revision >= 0) AND (workspace_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspace_development_environments_write_gen CHECK (((write_generation >= 0) AND (write_generation <= '9007199254740991'::bigint)))
);

CREATE TABLE cloudhelm.workspace_handoffs (
    handoff_id character varying(160) NOT NULL,
    workspace_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    state character varying(24) NOT NULL,
    record_json jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workspace_handoffs_record_bounded CHECK (((jsonb_typeof(record_json) = 'object'::text) AND (octet_length((record_json)::text) <= 16777216))),
    CONSTRAINT ck_workspace_handoffs_record_identity CHECK ((((record_json ->> 'state'::text) = (state)::text) AND ((record_json ->> 'handoff_id'::text) = (handoff_id)::text) AND ((record_json ->> 'workspace_id'::text) = (workspace_id)::text) AND ((record_json ->> 'task_id'::text) = (task_id)::text))),
    CONSTRAINT ck_workspace_handoffs_state CHECK (((state)::text = ANY ((ARRAY['handoff_pending'::character varying, 'human_owned'::character varying, 'return_pending'::character varying, 'agent_owned'::character varying])::text[])))
);

CREATE TABLE cloudhelm.workspaces (
    workspace_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    task_id character varying(160) NOT NULL,
    work_item_id character varying(160) NOT NULL,
    owner_user_id character varying(160) NOT NULL,
    source_id character varying(160) NOT NULL,
    source_revision bigint NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    base_commit character varying(64) NOT NULL,
    workspace_revision bigint NOT NULL,
    write_generation bigint NOT NULL,
    binding_json jsonb NOT NULL,
    binding_digest character varying(71) NOT NULL,
    files_json jsonb,
    files_digest character varying(71),
    materialization_operation_id character varying(160),
    storage_id character varying(160),
    created_by_command_id character varying(160) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_workspaces_base_commit CHECK (((base_commit)::text ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'::text)),
    CONSTRAINT ck_workspaces_binding_bounded CHECK (((jsonb_typeof(binding_json) = 'object'::text) AND (octet_length((binding_json)::text) <= 16384))),
    CONSTRAINT ck_workspaces_binding_digest CHECK (((binding_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_workspaces_binding_identity CHECK (((NOT ((binding_json ->> 'workspace_id'::text) IS DISTINCT FROM (workspace_id)::text)) AND (NOT ((binding_json ->> 'project_id'::text) IS DISTINCT FROM (project_id)::text)) AND (NOT ((binding_json ->> 'task_id'::text) IS DISTINCT FROM (task_id)::text)) AND (NOT ((binding_json ->> 'work_item_id'::text) IS DISTINCT FROM (work_item_id)::text)) AND (NOT ((binding_json ->> 'owner_user_id'::text) IS DISTINCT FROM (owner_user_id)::text)) AND (NOT ((binding_json ->> 'source_id'::text) IS DISTINCT FROM (source_id)::text)) AND (NOT ((binding_json ->> 'source_revision'::text) IS DISTINCT FROM (source_revision)::text)) AND (NOT ((binding_json ->> 'source_revision_id'::text) IS DISTINCT FROM (source_revision_id)::text)) AND (NOT ((binding_json ->> 'base_commit'::text) IS DISTINCT FROM (base_commit)::text)) AND (NOT ((binding_json ->> 'workspace_revision'::text) IS DISTINCT FROM (workspace_revision)::text)) AND (NOT ((binding_json ->> 'write_generation'::text) IS DISTINCT FROM (write_generation)::text)))),
    CONSTRAINT ck_workspaces_files_receipt_complete CHECK ((((files_json IS NULL) AND (files_digest IS NULL) AND (materialization_operation_id IS NULL) AND (storage_id IS NULL)) OR ((files_json IS NOT NULL) AND (files_digest IS NOT NULL) AND (materialization_operation_id IS NOT NULL) AND (storage_id IS NOT NULL) AND ((files_digest)::text ~ '^sha256:[0-9a-f]{64}$'::text) AND (jsonb_typeof(files_json) = 'object'::text) AND (octet_length((files_json)::text) <= 32768) AND (NOT ((files_json #>> '{binding,workspace_id}'::text[]) IS DISTINCT FROM (workspace_id)::text)) AND (NOT ((files_json #>> '{binding,project_id}'::text[]) IS DISTINCT FROM (project_id)::text)) AND (NOT ((files_json #>> '{binding,task_id}'::text[]) IS DISTINCT FROM (task_id)::text)) AND (NOT ((files_json #>> '{binding,work_item_id}'::text[]) IS DISTINCT FROM (work_item_id)::text)) AND (NOT ((files_json #>> '{binding,owner_user_id}'::text[]) IS DISTINCT FROM (owner_user_id)::text)) AND (NOT ((files_json #>> '{binding,source_id}'::text[]) IS DISTINCT FROM (source_id)::text)) AND (NOT ((files_json #>> '{binding,source_revision}'::text[]) IS DISTINCT FROM (source_revision)::text)) AND (NOT ((files_json #>> '{binding,source_revision_id}'::text[]) IS DISTINCT FROM (source_revision_id)::text)) AND (NOT ((files_json #>> '{binding,base_commit}'::text[]) IS DISTINCT FROM (base_commit)::text)) AND
CASE
    WHEN ((jsonb_typeof((files_json #> '{binding,workspace_revision}'::text[])) = 'number'::text) AND ((files_json #>> '{binding,workspace_revision}'::text[]) ~ '^(0|[1-9][0-9]{0,15})$'::text)) THEN ((((files_json #>> '{binding,workspace_revision}'::text[]))::numeric >= (0)::numeric) AND (((files_json #>> '{binding,workspace_revision}'::text[]))::numeric <= (workspace_revision)::numeric))
    ELSE false
END AND
CASE
    WHEN ((jsonb_typeof((files_json #> '{binding,write_generation}'::text[])) = 'number'::text) AND ((files_json #>> '{binding,write_generation}'::text[]) ~ '^(0|[1-9][0-9]{0,15})$'::text)) THEN ((((files_json #>> '{binding,write_generation}'::text[]))::numeric >= (0)::numeric) AND (((files_json #>> '{binding,write_generation}'::text[]))::numeric <= (write_generation)::numeric))
    ELSE false
END AND (NOT ((files_json ->> 'operation_id'::text) IS DISTINCT FROM (materialization_operation_id)::text)) AND (NOT ((files_json ->> 'storage_id'::text) IS DISTINCT FROM (storage_id)::text))))),
    CONSTRAINT ck_workspaces_source_revision CHECK (((source_revision >= 0) AND (source_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspaces_workspace_revision CHECK (((workspace_revision >= 0) AND (workspace_revision <= '9007199254740991'::bigint))),
    CONSTRAINT ck_workspaces_write_generation CHECK (((write_generation >= 0) AND (write_generation <= '9007199254740991'::bigint)))
);

ALTER TABLE ONLY cloudhelm.delivery_remote_closeouts
    ADD CONSTRAINT delivery_remote_closeouts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY cloudhelm.delivery_remote_credentials
    ADD CONSTRAINT delivery_remote_credentials_pkey PRIMARY KEY (credential_id);

ALTER TABLE ONLY cloudhelm.delivery_remote_credentials
    ADD CONSTRAINT delivery_remote_credentials_token_digest_key UNIQUE (token_digest);

ALTER TABLE ONLY cloudhelm.delivery_remote_grants
    ADD CONSTRAINT delivery_remote_grants_pkey PRIMARY KEY (id);

ALTER TABLE ONLY cloudhelm.delivery_remote_results
    ADD CONSTRAINT delivery_remote_results_pkey PRIMARY KEY (id);

ALTER TABLE ONLY cloudhelm.delivery_remote_samples
    ADD CONSTRAINT delivery_remote_samples_pkey PRIMARY KEY (id);

ALTER TABLE ONLY cloudhelm.delivery_target_observations
    ADD CONSTRAINT delivery_target_observations_pkey PRIMARY KEY (observation_id);

ALTER TABLE ONLY cloudhelm.delivery_targets
    ADD CONSTRAINT delivery_targets_pkey PRIMARY KEY (project_id, target_id);

ALTER TABLE ONLY cloudhelm.deployment_approvals
    ADD CONSTRAINT deployment_approvals_pkey PRIMARY KEY (plan_id);

ALTER TABLE ONLY cloudhelm.deployment_closeouts
    ADD CONSTRAINT deployment_closeouts_pkey PRIMARY KEY (operation_id);

ALTER TABLE ONLY cloudhelm.deployment_plans
    ADD CONSTRAINT deployment_plans_pkey PRIMARY KEY (plan_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_pkey PRIMARY KEY (binding_id);

ALTER TABLE ONLY cloudhelm.environment_configs
    ADD CONSTRAINT environment_configs_pkey PRIMARY KEY (config_revision_id);

ALTER TABLE ONLY cloudhelm.environment_revisions
    ADD CONSTRAINT environment_revisions_operation_id_key UNIQUE (operation_id);

ALTER TABLE ONLY cloudhelm.environment_revisions
    ADD CONSTRAINT environment_revisions_pkey PRIMARY KEY (binding_id, environment_revision);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT environment_secrets_pkey PRIMARY KEY (secret_version_id);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT environment_secrets_secret_ref_key UNIQUE (secret_ref);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT uq_environment_secrets_binding_name_version UNIQUE (binding_id, name, version);

ALTER TABLE ONLY cloudhelm.environment_secret_payloads
    ADD CONSTRAINT environment_secret_payloads_pkey PRIMARY KEY (secret_version_id);

ALTER TABLE ONLY cloudhelm.environment_config_files
    ADD CONSTRAINT environment_config_files_pkey PRIMARY KEY (file_version_id);

ALTER TABLE ONLY cloudhelm.environment_config_files
    ADD CONSTRAINT uq_environment_config_files_binding_slot_version UNIQUE (binding_id, slot_name, version);

CREATE INDEX ix_environment_secrets_binding_name_version ON cloudhelm.environment_secrets USING btree (project_id, binding_id, name, version DESC);

CREATE INDEX ix_environment_config_files_binding_slot_version ON cloudhelm.environment_config_files USING btree (project_id, binding_id, slot_name, version DESC);

ALTER TABLE ONLY cloudhelm.registry_credentials
    ADD CONSTRAINT registry_credentials_pkey PRIMARY KEY (credential_id);

ALTER TABLE ONLY cloudhelm.registry_credentials
    ADD CONSTRAINT uq_registry_credentials_project_name UNIQUE (project_id, name);

ALTER TABLE ONLY cloudhelm.registry_credential_payloads
    ADD CONSTRAINT registry_credential_payloads_pkey PRIMARY KEY (credential_id);

CREATE INDEX ix_registry_credentials_project_host ON cloudhelm.registry_credentials USING btree (project_id, registry_host);

ALTER TABLE ONLY cloudhelm.merge_queue
    ADD CONSTRAINT merge_queue_pkey PRIMARY KEY (entry_id);

ALTER TABLE ONLY cloudhelm.merge_queue
    ADD CONSTRAINT merge_queue_position_key UNIQUE ("position");

ALTER TABLE ONLY cloudhelm.agent_histories
    ADD CONSTRAINT pk_agent_histories PRIMARY KEY (history_key, session_id);

ALTER TABLE ONLY cloudhelm.agent_inbox_deliveries
    ADD CONSTRAINT pk_agent_inbox_deliveries PRIMARY KEY (message_id, recipient_session_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT pk_agent_messages PRIMARY KEY (message_id);

ALTER TABLE ONLY cloudhelm.agent_model_request_results
    ADD CONSTRAINT pk_agent_model_request_results PRIMARY KEY (request_record_id, revision);

ALTER TABLE ONLY cloudhelm.agent_model_requests
    ADD CONSTRAINT pk_agent_model_requests PRIMARY KEY (request_record_id);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT pk_agent_operation_waits PRIMARY KEY (wait_condition_id);

ALTER TABLE ONLY cloudhelm.agent_run_stream_chunks
    ADD CONSTRAINT pk_agent_run_stream_chunks PRIMARY KEY (run_id, seq);

ALTER TABLE ONLY cloudhelm.agent_runs
    ADD CONSTRAINT pk_agent_runs PRIMARY KEY (run_id);

ALTER TABLE ONLY cloudhelm.agent_sessions
    ADD CONSTRAINT pk_agent_sessions PRIMARY KEY (session_id);

ALTER TABLE ONLY cloudhelm.audit_records
    ADD CONSTRAINT pk_audit_records PRIMARY KEY (decision_id);

ALTER TABLE ONLY cloudhelm.build_runner_dispatches
    ADD CONSTRAINT pk_build_runner_dispatches PRIMARY KEY (operation_id);

ALTER TABLE ONLY cloudhelm.build_runner_inspections
    ADD CONSTRAINT pk_build_runner_inspections PRIMARY KEY ("position");

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT pk_build_runs PRIMARY KEY (build_run_id);

ALTER TABLE ONLY cloudhelm.commands
    ADD CONSTRAINT pk_commands PRIMARY KEY (command_id);

ALTER TABLE ONLY cloudhelm.delegations
    ADD CONSTRAINT pk_delegations PRIMARY KEY (delegation_id);

ALTER TABLE ONLY cloudhelm.device_sessions
    ADD CONSTRAINT pk_device_sessions PRIMARY KEY (session_id);

ALTER TABLE ONLY cloudhelm.event_log
    ADD CONSTRAINT pk_event_log PRIMARY KEY (event_id);

ALTER TABLE ONLY cloudhelm.human_test_sessions
    ADD CONSTRAINT pk_human_test_sessions PRIMARY KEY (session_id);

ALTER TABLE ONLY cloudhelm.model_config_commands
    ADD CONSTRAINT pk_model_config_commands PRIMARY KEY (command_id);

ALTER TABLE ONLY cloudhelm.model_config_defaults
    ADD CONSTRAINT pk_model_config_defaults PRIMARY KEY (scope_key);

ALTER TABLE ONLY cloudhelm.model_config_revisions
    ADD CONSTRAINT pk_model_config_revisions PRIMARY KEY (config_id, revision);

ALTER TABLE ONLY cloudhelm.model_config_secrets
    ADD CONSTRAINT pk_model_config_secrets PRIMARY KEY (secret_version_id);

ALTER TABLE ONLY cloudhelm.outbox
    ADD CONSTRAINT pk_outbox PRIMARY KEY (event_id);

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT pk_preview_authorizations PRIMARY KEY (authorization_id);

ALTER TABLE ONLY cloudhelm.preview_environment_intents
    ADD CONSTRAINT pk_preview_environment_intents PRIMARY KEY (operation_id);

ALTER TABLE ONLY cloudhelm.preview_environments
    ADD CONSTRAINT pk_preview_environments PRIMARY KEY (environment_id);

ALTER TABLE ONLY cloudhelm.git_credential_payloads
    ADD CONSTRAINT pk_git_credential_payloads PRIMARY KEY (credential_id);

ALTER TABLE ONLY cloudhelm.git_credentials
    ADD CONSTRAINT pk_git_credentials PRIMARY KEY (credential_id);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT pk_repositories PRIMARY KEY (repository_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT pk_source_revisions PRIMARY KEY (source_revision_id);

ALTER TABLE ONLY cloudhelm.project_policies
    ADD CONSTRAINT pk_project_policies PRIMARY KEY (project_id);

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT pk_repository_operations PRIMARY KEY (operation_id);

ALTER TABLE ONLY cloudhelm.projects
    ADD CONSTRAINT pk_projects PRIMARY KEY (project_id);

ALTER TABLE ONLY cloudhelm.resource_pools
    ADD CONSTRAINT pk_resource_pools PRIMARY KEY (host_resource_pool_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT pk_resource_reservations PRIMARY KEY (reservation_id);

ALTER TABLE ONLY cloudhelm.resource_runner_credentials
    ADD CONSTRAINT pk_resource_runner_credentials PRIMARY KEY (credential_id);

ALTER TABLE ONLY cloudhelm.resource_runners
    ADD CONSTRAINT pk_resource_runners PRIMARY KEY (executor_instance_id);

ALTER TABLE ONLY cloudhelm.role_bindings
    ADD CONSTRAINT pk_role_bindings PRIMARY KEY (binding_id);

ALTER TABLE ONLY cloudhelm.runtime_baseline
    ADD CONSTRAINT pk_runtime_baseline PRIMARY KEY (installation_id);

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT pk_task_completion_reports PRIMARY KEY (report_id);

ALTER TABLE ONLY cloudhelm.task_declarations
    ADD CONSTRAINT pk_task_declarations PRIMARY KEY (declaration_id);

ALTER TABLE ONLY cloudhelm.task_evidence_links
    ADD CONSTRAINT pk_task_evidence_links PRIMARY KEY (task_id, evidence_key, input_validity_revision);

ALTER TABLE ONLY cloudhelm.task_fact_sources
    ADD CONSTRAINT pk_task_fact_sources PRIMARY KEY (project_id, source_id);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT pk_task_inputs PRIMARY KEY (task_id, input_validity_revision);

ALTER TABLE ONLY cloudhelm.task_operation_links
    ADD CONSTRAINT pk_task_operation_links PRIMARY KEY (task_id, operation_id);

ALTER TABLE ONLY cloudhelm.task_operation_observations
    ADD CONSTRAINT pk_task_operation_observations PRIMARY KEY (observation_id);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT pk_task_reference_records PRIMARY KEY (reference_key);

ALTER TABLE ONLY cloudhelm.task_run_links
    ADD CONSTRAINT pk_task_run_links PRIMARY KEY (run_id);

ALTER TABLE ONLY cloudhelm.task_wait_conditions
    ADD CONSTRAINT pk_task_wait_conditions PRIMARY KEY (wait_condition_id);

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT pk_tasks PRIMARY KEY (task_id);

ALTER TABLE ONLY cloudhelm.users
    ADD CONSTRAINT pk_users PRIMARY KEY (user_id);

ALTER TABLE ONLY cloudhelm.verification_dependencies
    ADD CONSTRAINT pk_verification_dependencies PRIMARY KEY (report_id, producer_key);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT pk_work_items PRIMARY KEY (work_item_id);

ALTER TABLE ONLY cloudhelm.workflow_bindings
    ADD CONSTRAINT pk_workflow_bindings PRIMARY KEY (workflow_id);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT pk_workspace_candidates PRIMARY KEY (candidate_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT pk_workspace_development_environment_operations PRIMARY KEY (operation_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT pk_workspace_development_environments PRIMARY KEY (environment_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT pk_workspaces PRIMARY KEY (workspace_id);

ALTER TABLE ONLY cloudhelm.releases
    ADD CONSTRAINT releases_pkey PRIMARY KEY (release_id);

ALTER TABLE ONLY cloudhelm.sync_dispatch_events
    ADD CONSTRAINT sync_dispatch_events_event_id_key UNIQUE (event_id);

ALTER TABLE ONLY cloudhelm.sync_dispatch_events
    ADD CONSTRAINT sync_dispatch_events_pkey PRIMARY KEY (project_id, cursor);

ALTER TABLE ONLY cloudhelm.sync_streams
    ADD CONSTRAINT sync_streams_pkey PRIMARY KEY (project_id);

ALTER TABLE ONLY cloudhelm.sync_streams
    ADD CONSTRAINT sync_streams_stream_id_key UNIQUE (stream_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT uq_agent_messages_recipient UNIQUE (message_id, recipient_session_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT uq_agent_messages_task_thread UNIQUE (task_id, message_id, conversation_id);

ALTER TABLE ONLY cloudhelm.agent_model_requests
    ADD CONSTRAINT uq_agent_model_requests_run_sequence UNIQUE (run_id, request_sequence);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT uq_agent_operation_wait_call UNIQUE (from_run_id, tool_call_id);

ALTER TABLE ONLY cloudhelm.agent_runs
    ADD CONSTRAINT uq_agent_runs_workflow_id UNIQUE (workflow_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT uq_build_runs_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT uq_build_runs_operation_id UNIQUE (operation_id);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT uq_candidate_task_owner UNIQUE (candidate_id, project_id, task_id);

ALTER TABLE ONLY cloudhelm.commands
    ADD CONSTRAINT uq_commands_scope_key UNIQUE NULLS NOT DISTINCT (caller_kind, subject_id, delegator_id, project_id, resource_kind, resource_id, idempotency_key);

ALTER TABLE ONLY cloudhelm.device_sessions
    ADD CONSTRAINT uq_device_sessions_token_digest UNIQUE (token_digest);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT uq_environment_bindings_logical_environment UNIQUE (project_id, environment_id);

ALTER TABLE ONLY cloudhelm.human_test_sessions
    ADD CONSTRAINT uq_human_test_session_task_round UNIQUE (task_id, round_id);

ALTER TABLE ONLY cloudhelm.model_config_commands
    ADD CONSTRAINT uq_model_config_commands_scope_key UNIQUE (scope_key, user_id, action, idempotency_key);

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT uq_preview_authorizations_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT uq_preview_authorizations_session_digest UNIQUE (session_digest);

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT uq_preview_authorizations_ticket_digest UNIQUE (ticket_digest);

ALTER TABLE ONLY cloudhelm.preview_environments
    ADD CONSTRAINT uq_preview_environments_entry_origin UNIQUE (entry_origin);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT uq_repositories_project_repo UNIQUE (project_id, repository_id);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT uq_repositories_registered_by_command_id UNIQUE (registered_by_command_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT uq_source_revisions_owner UNIQUE (project_id, repository_id, source_revision_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT uq_source_revisions_commit UNIQUE (repository_id, commit_sha, subdirectory);

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT uq_repository_operations_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.resource_pools
    ADD CONSTRAINT uq_resource_pools_physical_host_id UNIQUE (physical_host_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT uq_resource_reservation_pool UNIQUE (reservation_id, host_resource_pool_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT uq_resource_reservations_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT uq_resource_reservations_operation_id UNIQUE (operation_id);

ALTER TABLE ONLY cloudhelm.resource_runner_credentials
    ADD CONSTRAINT uq_resource_runner_credentials_token_digest UNIQUE (token_digest);

ALTER TABLE ONLY cloudhelm.role_bindings
    ADD CONSTRAINT uq_role_binding_subject_role UNIQUE (project_id, user_id, role);

ALTER TABLE ONLY cloudhelm.runtime_baseline
    ADD CONSTRAINT uq_runtime_baseline_initialization_operation_id UNIQUE (initialization_operation_id);

ALTER TABLE ONLY cloudhelm.runtime_baseline
    ADD CONSTRAINT uq_runtime_baseline_singleton_key UNIQUE (singleton_key);

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT uq_task_completion_report_owner UNIQUE (task_id, report_id);

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT uq_task_completion_reports_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT uq_task_completion_reports_task_id UNIQUE (task_id);

ALTER TABLE ONLY cloudhelm.task_declarations
    ADD CONSTRAINT uq_task_declaration_project UNIQUE (project_id, declaration_id);

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT uq_task_project_owner UNIQUE (project_id, task_id);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT uq_task_reference_records_registration_id UNIQUE (registration_id);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT uq_task_references_identity UNIQUE NULLS NOT DISTINCT (project_id, reference_kind, object_id, revision, authority);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT uq_task_references_source_record UNIQUE (project_id, source_id, source_record_id);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT uq_work_item_task_owner UNIQUE (task_id, work_item_id);

ALTER TABLE ONLY cloudhelm.workflow_bindings
    ADD CONSTRAINT uq_workflow_bindings_business_advance UNIQUE (business_kind, business_id, process_type, advance_revision);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT uq_workspace_candidates_created_by_command_id UNIQUE (created_by_command_id);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT uq_workspace_candidates_freeze_operation_id UNIQUE (freeze_operation_id);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT uq_workspace_candidates_storage_id UNIQUE (storage_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT uq_workspace_development_environment_operation_revision UNIQUE (environment_id, accepted_environment_revision);

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT uq_workspace_development_environment_operations_command_id UNIQUE (command_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT uq_workspace_development_environment_scope UNIQUE (environment_id, project_id, task_id, workspace_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT uq_workspace_development_environments_created_by_command_id UNIQUE (created_by_command_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT uq_workspace_owner_binding UNIQUE (workspace_id, project_id, task_id, work_item_id, owner_user_id, source_id, source_revision);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT uq_workspaces_created_by_command_id UNIQUE (created_by_command_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT uq_workspaces_materialization_operation_id UNIQUE (materialization_operation_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT uq_workspaces_storage_id UNIQUE (storage_id);

ALTER TABLE ONLY cloudhelm.workspace_handoffs
    ADD CONSTRAINT workspace_handoffs_pkey PRIMARY KEY (handoff_id);

CREATE INDEX ix_agent_inbox_deliveries_recipient_state ON cloudhelm.agent_inbox_deliveries USING btree (recipient_session_id, state);

CREATE INDEX ix_agent_operation_waits_reply_deadline ON cloudhelm.agent_operation_waits USING btree (reply_deadline, wait_condition_id) WHERE ((reply_deadline IS NOT NULL) AND (timed_out_at IS NULL) AND (continuation_run_id IS NULL));

CREATE INDEX ix_build_runner_dispatches_open ON cloudhelm.build_runner_dispatches USING btree (executor_instance_id) WHERE ((state)::text = 'open'::text);

CREATE INDEX ix_build_runner_inspections_operation ON cloudhelm.build_runner_inspections USING btree (operation_id, "position");

CREATE INDEX ix_human_test_sessions_task_id ON cloudhelm.human_test_sessions USING btree (task_id);

CREATE INDEX ix_merge_queue_project_position ON cloudhelm.merge_queue USING btree (project_id, "position");

CREATE INDEX ix_merge_queue_branch_position ON cloudhelm.merge_queue USING btree (project_id, source_id, target_branch, "position");

CREATE INDEX ix_model_config_revisions_scope ON cloudhelm.model_config_revisions USING btree (scope_kind, project_id, config_id, revision DESC);

CREATE INDEX ix_model_config_secrets_scope_config ON cloudhelm.model_config_secrets USING btree (scope_kind, project_id, config_id);

CREATE INDEX ix_outbox_pending ON cloudhelm.outbox USING btree (created_at, event_id) WHERE (dispatched_at IS NULL);

CREATE INDEX ix_git_credentials_project_created ON cloudhelm.git_credentials USING btree (project_id, created_at DESC);

CREATE INDEX ix_repositories_project_registered ON cloudhelm.repositories USING btree (project_id, registered_at DESC, repository_id DESC);

CREATE INDEX ix_source_revisions_project_created ON cloudhelm.source_revisions USING btree (project_id, created_at DESC, source_revision_id DESC);

CREATE INDEX ix_source_revisions_repo_created ON cloudhelm.source_revisions USING btree (repository_id, created_at DESC, source_revision_id DESC);

CREATE INDEX ix_repository_operations_project_accepted ON cloudhelm.repository_operations USING btree (project_id, accepted_at DESC, operation_id DESC);

CREATE INDEX ix_repository_operations_repo_accepted ON cloudhelm.repository_operations USING btree (repository_id, accepted_at DESC, operation_id DESC);

CREATE INDEX ix_resource_reservations_live_pool ON cloudhelm.resource_reservations USING btree (host_resource_pool_id) WHERE ((allocation_json ->> 'state'::text) IS DISTINCT FROM 'released'::text);

CREATE INDEX ix_verification_dependencies_producer_key ON cloudhelm.verification_dependencies USING btree (producer_key);

CREATE INDEX ix_verification_dependencies_task_id ON cloudhelm.verification_dependencies USING btree (task_id);

CREATE INDEX ix_workspace_development_environment_operations_task_state ON cloudhelm.workspace_development_environment_operations USING btree (task_id, operation_state);

CREATE INDEX ix_workspace_handoffs_task_id ON cloudhelm.workspace_handoffs USING btree (task_id);

CREATE UNIQUE INDEX uq_agent_messages_answer ON cloudhelm.agent_messages USING btree (correlation_id) WHERE (kind = 'answer');

CREATE UNIQUE INDEX uq_agent_runs_active_session ON cloudhelm.agent_runs USING btree (session_id) WHERE ((state)::text = ANY ((ARRAY['queued'::character varying, 'running'::character varying])::text[]));

CREATE UNIQUE INDEX uq_preview_authorizations_open ON cloudhelm.preview_authorizations USING btree (environment_id, subject_id) WHERE ((state)::text = ANY ((ARRAY['active'::character varying, 'revoking'::character varying])::text[]));

CREATE UNIQUE INDEX uq_repository_operations_inflight_repo ON cloudhelm.repository_operations USING btree (project_id, repository_id) WHERE ((failure_code IS NULL) AND (registered_at IS NULL));

CREATE UNIQUE INDEX uq_workspace_development_environment_operations_open ON cloudhelm.workspace_development_environment_operations USING btree (environment_id) WHERE ((operation_state)::text = ANY ((ARRAY['pending'::character varying, 'unknown'::character varying])::text[]));

CREATE UNIQUE INDEX uq_workspace_development_environments_open_workspace ON cloudhelm.workspace_development_environments USING btree (workspace_id) WHERE ((state)::text <> 'disposed'::text);

CREATE UNIQUE INDEX uq_workspace_handoffs_owner ON cloudhelm.workspace_handoffs USING btree (workspace_id) WHERE ((state)::text <> 'agent_owned'::text);

ALTER TABLE ONLY cloudhelm.delivery_remote_closeouts
    ADD CONSTRAINT delivery_remote_closeouts_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES cloudhelm.delivery_remote_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.delivery_remote_credentials
    ADD CONSTRAINT delivery_remote_credentials_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.delivery_remote_grants
    ADD CONSTRAINT delivery_remote_grants_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES cloudhelm.delivery_remote_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.delivery_remote_results
    ADD CONSTRAINT delivery_remote_results_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES cloudhelm.delivery_remote_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.delivery_remote_samples
    ADD CONSTRAINT delivery_remote_samples_credential_id_fkey FOREIGN KEY (credential_id) REFERENCES cloudhelm.delivery_remote_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.delivery_target_observations
    ADD CONSTRAINT delivery_target_observations_binding_id_fkey FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id);

ALTER TABLE ONLY cloudhelm.delivery_targets
    ADD CONSTRAINT delivery_targets_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.deployment_approvals
    ADD CONSTRAINT deployment_approvals_authorization_decision_id_fkey FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.deployment_approvals
    ADD CONSTRAINT deployment_approvals_command_id_fkey FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.deployment_approvals
    ADD CONSTRAINT deployment_approvals_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.deployment_closeouts
    ADD CONSTRAINT deployment_closeouts_authorization_decision_id_fkey FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.deployment_closeouts
    ADD CONSTRAINT deployment_closeouts_command_id_fkey FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.deployment_closeouts
    ADD CONSTRAINT deployment_closeouts_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.deployment_plans
    ADD CONSTRAINT deployment_plans_authorization_decision_id_fkey FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.deployment_plans
    ADD CONSTRAINT deployment_plans_command_id_fkey FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.deployment_plans
    ADD CONSTRAINT deployment_plans_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_adopted_config_revision_id_fkey FOREIGN KEY (adopted_config_revision_id) REFERENCES cloudhelm.environment_configs(config_revision_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_confirmed_plan_id_fkey FOREIGN KEY (confirmed_plan_id) REFERENCES cloudhelm.deployment_plans(plan_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_confirmed_release_id_fkey FOREIGN KEY (confirmed_release_id) REFERENCES cloudhelm.releases(release_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_confirmed_config_revision_id_fkey FOREIGN KEY (confirmed_config_revision_id) REFERENCES cloudhelm.environment_configs(config_revision_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_target_plan_id_fkey FOREIGN KEY (target_plan_id) REFERENCES cloudhelm.deployment_plans(plan_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_target_release_id_fkey FOREIGN KEY (target_release_id) REFERENCES cloudhelm.releases(release_id);

ALTER TABLE ONLY cloudhelm.environment_bindings
    ADD CONSTRAINT environment_bindings_target_config_revision_id_fkey FOREIGN KEY (target_config_revision_id) REFERENCES cloudhelm.environment_configs(config_revision_id);

ALTER TABLE ONLY cloudhelm.environment_configs
    ADD CONSTRAINT environment_configs_authorization_decision_id_fkey FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.environment_configs
    ADD CONSTRAINT environment_configs_command_id_fkey FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.environment_configs
    ADD CONSTRAINT environment_configs_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_revisions
    ADD CONSTRAINT environment_revisions_binding_id_fkey FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id);

ALTER TABLE ONLY cloudhelm.environment_revisions
    ADD CONSTRAINT environment_revisions_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES cloudhelm.deployment_plans(plan_id);

ALTER TABLE ONLY cloudhelm.agent_histories
    ADD CONSTRAINT fk_agent_histories_session_id_agent_sessions FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions(session_id);

ALTER TABLE ONLY cloudhelm.agent_inbox_deliveries
    ADD CONSTRAINT fk_agent_inbox_deliveries_recipient FOREIGN KEY (message_id, recipient_session_id) REFERENCES cloudhelm.agent_messages(message_id, recipient_session_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT fk_agent_messages_from_run_id_agent_runs FOREIGN KEY (from_run_id) REFERENCES cloudhelm.agent_runs(run_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT fk_agent_messages_question FOREIGN KEY (task_id, correlation_id, conversation_id) REFERENCES cloudhelm.agent_messages(task_id, message_id, conversation_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT fk_agent_messages_recipient_session_id_agent_sessions FOREIGN KEY (recipient_session_id) REFERENCES cloudhelm.agent_sessions(session_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT fk_agent_messages_sender_session_id_agent_sessions FOREIGN KEY (sender_session_id) REFERENCES cloudhelm.agent_sessions(session_id);

ALTER TABLE ONLY cloudhelm.agent_messages
    ADD CONSTRAINT fk_agent_messages_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.agent_model_request_results
    ADD CONSTRAINT fk_agent_model_request_results_request_record_id_agent_model_re FOREIGN KEY (request_record_id) REFERENCES cloudhelm.agent_model_requests(request_record_id);

ALTER TABLE ONLY cloudhelm.agent_model_requests
    ADD CONSTRAINT fk_agent_model_requests_run_id_agent_runs FOREIGN KEY (run_id) REFERENCES cloudhelm.agent_runs(run_id);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT fk_agent_operation_waits_continuation_run_id_agent_runs FOREIGN KEY (continuation_run_id) REFERENCES cloudhelm.agent_runs(run_id);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT fk_agent_operation_waits_from_run_id_agent_runs FOREIGN KEY (from_run_id) REFERENCES cloudhelm.agent_runs(run_id);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT fk_agent_operation_waits_session_id_agent_sessions FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions(session_id);

ALTER TABLE ONLY cloudhelm.agent_operation_waits
    ADD CONSTRAINT fk_agent_operation_waits_wait_condition_id_task_wait_conditions FOREIGN KEY (wait_condition_id) REFERENCES cloudhelm.task_wait_conditions(wait_condition_id);

ALTER TABLE ONLY cloudhelm.agent_run_stream_chunks
    ADD CONSTRAINT fk_agent_run_stream_chunks_run_id_agent_runs FOREIGN KEY (run_id) REFERENCES cloudhelm.agent_runs(run_id);

ALTER TABLE ONLY cloudhelm.agent_runs
    ADD CONSTRAINT fk_agent_runs_session_id_agent_sessions FOREIGN KEY (session_id) REFERENCES cloudhelm.agent_sessions(session_id);

ALTER TABLE ONLY cloudhelm.agent_runs
    ADD CONSTRAINT fk_agent_runs_source_command_id_commands FOREIGN KEY (source_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.agent_sessions
    ADD CONSTRAINT fk_agent_sessions_source_command_id_commands FOREIGN KEY (source_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.agent_sessions
    ADD CONSTRAINT fk_agent_sessions_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.audit_records
    ADD CONSTRAINT fk_audit_records_delegation_id_delegations FOREIGN KEY (delegation_id) REFERENCES cloudhelm.delegations(delegation_id);

ALTER TABLE ONLY cloudhelm.audit_records
    ADD CONSTRAINT fk_audit_records_device_session_id_device_sessions FOREIGN KEY (device_session_id) REFERENCES cloudhelm.device_sessions(session_id);

ALTER TABLE ONLY cloudhelm.audit_records
    ADD CONSTRAINT fk_audit_records_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.audit_records
    ADD CONSTRAINT fk_audit_records_role_binding_id_role_bindings FOREIGN KEY (role_binding_id) REFERENCES cloudhelm.role_bindings(binding_id);

ALTER TABLE ONLY cloudhelm.build_runner_dispatches
    ADD CONSTRAINT fk_build_runner_dispatches_executor_instance_id_resource_runner FOREIGN KEY (executor_instance_id) REFERENCES cloudhelm.resource_runners(executor_instance_id);

ALTER TABLE ONLY cloudhelm.build_runner_dispatches
    ADD CONSTRAINT fk_build_runner_dispatches_operation_id_build_runs FOREIGN KEY (operation_id) REFERENCES cloudhelm.build_runs(operation_id);

ALTER TABLE ONLY cloudhelm.build_runner_inspections
    ADD CONSTRAINT fk_build_runner_inspections_operation_id_build_runner_dispatche FOREIGN KEY (operation_id) REFERENCES cloudhelm.build_runner_dispatches(operation_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_command FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_project FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_repository FOREIGN KEY (repository_id) REFERENCES cloudhelm.repositories(repository_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_source_revision FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions(source_revision_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_source_revision_owner FOREIGN KEY (project_id, repository_id, source_revision_id) REFERENCES cloudhelm.source_revisions(project_id, repository_id, source_revision_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_input_set FOREIGN KEY (input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_task FOREIGN KEY (project_id, task_id) REFERENCES cloudhelm.tasks(project_id, task_id);

ALTER TABLE ONLY cloudhelm.build_runs
    ADD CONSTRAINT fk_build_runs_task_input_revision FOREIGN KEY (task_id, input_validity_revision) REFERENCES cloudhelm.task_inputs(task_id, input_validity_revision);

CREATE INDEX ix_build_runs_project_accepted ON cloudhelm.build_runs USING btree (project_id, accepted_at DESC);

CREATE INDEX ix_build_runs_reusable ON cloudhelm.build_runs USING btree (project_id, source_revision_id, build_input_digest);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT fk_candidates_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT fk_candidates_command FOREIGN KEY (created_by_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.workspace_candidates
    ADD CONSTRAINT fk_candidates_workspace_owner FOREIGN KEY (workspace_id, project_id, task_id, work_item_id, owner_user_id, source_id, source_revision) REFERENCES cloudhelm.workspaces(workspace_id, project_id, task_id, work_item_id, owner_user_id, source_id, source_revision);

ALTER TABLE ONLY cloudhelm.commands
    ADD CONSTRAINT fk_commands_authorization_decision_id_audit_records FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.delegations
    ADD CONSTRAINT fk_delegations_delegator_user_id_users FOREIGN KEY (delegator_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.delegations
    ADD CONSTRAINT fk_delegations_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.delegations
    ADD CONSTRAINT fk_delegations_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.device_sessions
    ADD CONSTRAINT fk_device_sessions_user_id_users FOREIGN KEY (user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.event_log
    ADD CONSTRAINT fk_event_log_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.git_credential_payloads
    ADD CONSTRAINT fk_git_credential_payload_credential FOREIGN KEY (credential_id) REFERENCES cloudhelm.git_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.git_credentials
    ADD CONSTRAINT fk_git_credentials_created_by FOREIGN KEY (created_by) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.git_credentials
    ADD CONSTRAINT fk_git_credentials_project FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT fk_repositories_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT fk_repositories_command FOREIGN KEY (registered_by_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT fk_repositories_credential FOREIGN KEY (credential_id) REFERENCES cloudhelm.git_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.repositories
    ADD CONSTRAINT fk_repositories_project FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT fk_source_revisions_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT fk_source_revisions_command FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT fk_source_revisions_project FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT fk_source_revisions_repository FOREIGN KEY (repository_id) REFERENCES cloudhelm.repositories(repository_id);

ALTER TABLE ONLY cloudhelm.source_revisions
    ADD CONSTRAINT fk_source_revisions_project_repo FOREIGN KEY (project_id, repository_id) REFERENCES cloudhelm.repositories(project_id, repository_id);

ALTER TABLE ONLY cloudhelm.human_test_sessions
    ADD CONSTRAINT fk_human_test_sessions_project_id_tasks FOREIGN KEY (project_id, task_id) REFERENCES cloudhelm.tasks(project_id, task_id);

ALTER TABLE ONLY cloudhelm.model_config_commands
    ADD CONSTRAINT fk_model_config_commands_user_id_users FOREIGN KEY (user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.model_config_defaults
    ADD CONSTRAINT fk_model_config_defaults_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.model_config_defaults
    ADD CONSTRAINT fk_model_config_defaults_updated_by_user_id_users FOREIGN KEY (updated_by_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.model_config_revisions
    ADD CONSTRAINT fk_model_config_revisions_created_by_user_id_users FOREIGN KEY (created_by_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.model_config_revisions
    ADD CONSTRAINT fk_model_config_revisions_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.model_config_revisions
    ADD CONSTRAINT fk_model_config_revisions_secret_version_id_model_config_secret FOREIGN KEY (secret_version_id) REFERENCES cloudhelm.model_config_secrets(secret_version_id);

ALTER TABLE ONLY cloudhelm.model_config_secrets
    ADD CONSTRAINT fk_model_config_secrets_created_by_user_id_users FOREIGN KEY (created_by_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.model_config_secrets
    ADD CONSTRAINT fk_model_config_secrets_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT fk_environment_secrets_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT fk_environment_secrets_binding_id_environment_bindings FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id);

ALTER TABLE ONLY cloudhelm.environment_secrets
    ADD CONSTRAINT fk_environment_secrets_created_by_users FOREIGN KEY (created_by) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.environment_secret_payloads
    ADD CONSTRAINT fk_environment_secret_payloads_secret_version_id FOREIGN KEY (secret_version_id) REFERENCES cloudhelm.environment_secrets(secret_version_id);

ALTER TABLE ONLY cloudhelm.environment_config_files
    ADD CONSTRAINT fk_environment_config_files_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.environment_config_files
    ADD CONSTRAINT fk_environment_config_files_binding_id_environment_bindings FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id);

ALTER TABLE ONLY cloudhelm.environment_config_files
    ADD CONSTRAINT fk_environment_config_files_created_by_users FOREIGN KEY (created_by) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.registry_credentials
    ADD CONSTRAINT fk_registry_credentials_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.registry_credentials
    ADD CONSTRAINT fk_registry_credentials_created_by_users FOREIGN KEY (created_by) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.registry_credential_payloads
    ADD CONSTRAINT fk_registry_credential_payloads_credential_id FOREIGN KEY (credential_id) REFERENCES cloudhelm.registry_credentials(credential_id);

ALTER TABLE ONLY cloudhelm.outbox
    ADD CONSTRAINT fk_outbox_event_id_event_log FOREIGN KEY (event_id) REFERENCES cloudhelm.event_log(event_id);

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT fk_preview_authorizations_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.preview_authorizations
    ADD CONSTRAINT fk_preview_authorizations_environment_id_preview_environments FOREIGN KEY (environment_id) REFERENCES cloudhelm.preview_environments(environment_id);

ALTER TABLE ONLY cloudhelm.preview_environment_intents
    ADD CONSTRAINT fk_preview_environment_intents_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.preview_environment_intents
    ADD CONSTRAINT fk_preview_environment_intents_environment_id_preview_e_8535 FOREIGN KEY (environment_id) REFERENCES cloudhelm.preview_environments(environment_id);

ALTER TABLE ONLY cloudhelm.preview_environments
    ADD CONSTRAINT fk_preview_environments_project_id_tasks FOREIGN KEY (project_id, task_id) REFERENCES cloudhelm.tasks(project_id, task_id);

ALTER TABLE ONLY cloudhelm.project_policies
    ADD CONSTRAINT fk_project_policies_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.projects
    ADD CONSTRAINT fk_projects_owner_user_id_users FOREIGN KEY (owner_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT fk_resource_reservations_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT fk_resource_reservations_executor_instance_id_resource_runners FOREIGN KEY (executor_instance_id) REFERENCES cloudhelm.resource_runners(executor_instance_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT fk_resource_reservations_host_resource_pool_id_resource_pools FOREIGN KEY (host_resource_pool_id) REFERENCES cloudhelm.resource_pools(host_resource_pool_id);

CREATE TABLE cloudhelm.engineering_operations (
    operation_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    kind VARCHAR(64) NOT NULL,
    owner_kind VARCHAR(64) NOT NULL,
    owner_id VARCHAR(160) NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    request_digest VARCHAR(71) NOT NULL,
    record_id VARCHAR(160) NOT NULL,
    authorization_action VARCHAR(64) NOT NULL,
    input_version VARCHAR(160) NOT NULL,
    task_id VARCHAR(160),
    control_revision BIGINT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_engineering_operations PRIMARY KEY (operation_id),
    CONSTRAINT fk_engineering_operations_project_id_tasks FOREIGN KEY(project_id, task_id) REFERENCES cloudhelm.tasks (project_id, task_id),
    CONSTRAINT ck_engineering_operations_request_digest CHECK (request_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_engineering_operations_task_owner CHECK (owner_kind <> 'task' OR (task_id IS NOT NULL AND owner_id = task_id AND control_revision IS NOT NULL)),
    CONSTRAINT fk_engineering_operations_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_engineering_operations_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_engineering_operations_task ON cloudhelm.engineering_operations (task_id, owner_kind);
CREATE INDEX ix_engineering_operations_project ON cloudhelm.engineering_operations (project_id, created_at, operation_id);

ALTER TABLE ONLY cloudhelm.resource_reservations
    ADD CONSTRAINT fk_resource_reservations_operation_id_engineering_operations
    FOREIGN KEY (operation_id) REFERENCES cloudhelm.engineering_operations(operation_id);

CREATE INDEX ix_delivery_targets_physical_host_id ON cloudhelm.delivery_targets (physical_host_id);

CREATE TABLE cloudhelm.delivery_archive_stores (
    archive_store_id VARCHAR(160) NOT NULL,
    physical_host_id VARCHAR(160) NOT NULL,
    runner_id VARCHAR(160) NOT NULL,
    CONSTRAINT pk_delivery_archive_stores PRIMARY KEY (archive_store_id),
    CONSTRAINT fk_delivery_archive_stores_physical_host_id_resource_pools FOREIGN KEY(physical_host_id) REFERENCES cloudhelm.resource_pools (physical_host_id),
    CONSTRAINT uq_delivery_archive_stores_runner_id UNIQUE (runner_id),
    CONSTRAINT fk_delivery_archive_stores_runner_id_resource_runners FOREIGN KEY(runner_id) REFERENCES cloudhelm.resource_runners (executor_instance_id)
);

CREATE TABLE cloudhelm.project_build_bindings (
    project_id VARCHAR(160) NOT NULL,
    installation_id VARCHAR(160) NOT NULL,
    platform VARCHAR(32) NOT NULL,
    target_id VARCHAR(160) NOT NULL,
    runner_id VARCHAR(160) NOT NULL,
    archive_store_id VARCHAR(160),
    CONSTRAINT pk_project_build_bindings PRIMARY KEY (project_id, installation_id, platform),
    CONSTRAINT fk_project_build_bindings_project_id_delivery_targets FOREIGN KEY(project_id, target_id) REFERENCES cloudhelm.delivery_targets (project_id, target_id),
    CONSTRAINT fk_project_build_bindings_runner_id_resource_runners FOREIGN KEY(runner_id) REFERENCES cloudhelm.resource_runners (executor_instance_id),
    CONSTRAINT fk_project_build_bindings_archive_store_id_delivery_arc_79d7 FOREIGN KEY(archive_store_id) REFERENCES cloudhelm.delivery_archive_stores (archive_store_id)
);

ALTER TABLE ONLY cloudhelm.resource_runner_credentials
    ADD CONSTRAINT fk_resource_runner_credentials_host_resource_pool_id_resource_p FOREIGN KEY (host_resource_pool_id) REFERENCES cloudhelm.resource_pools(host_resource_pool_id);

ALTER TABLE ONLY cloudhelm.resource_runners
    ADD CONSTRAINT fk_resource_runners_host_resource_pool_id_resource_pools FOREIGN KEY (host_resource_pool_id) REFERENCES cloudhelm.resource_pools(host_resource_pool_id);

ALTER TABLE ONLY cloudhelm.role_bindings
    ADD CONSTRAINT fk_role_bindings_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.role_bindings
    ADD CONSTRAINT fk_role_bindings_user_id_users FOREIGN KEY (user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT fk_repository_operations_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT fk_repository_operations_command FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT fk_repository_operations_project FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.repository_operations
    ADD CONSTRAINT fk_repository_operations_source_revision FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions(source_revision_id);

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT fk_task_completion_reports_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.task_completion_reports
    ADD CONSTRAINT fk_task_completion_reports_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.task_declarations
    ADD CONSTRAINT fk_task_declarations_created_by_command_id_commands FOREIGN KEY (created_by_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.task_declarations
    ADD CONSTRAINT fk_task_declarations_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.task_evidence_links
    ADD CONSTRAINT fk_task_evidence_links_evidence_key_task_reference_records FOREIGN KEY (evidence_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_evidence_links
    ADD CONSTRAINT fk_task_evidence_links_input_set_key_task_reference_records FOREIGN KEY (input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_evidence_links
    ADD CONSTRAINT fk_task_evidence_links_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.task_fact_sources
    ADD CONSTRAINT fk_task_fact_sources_authorization_decision_id_audit_records FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.task_fact_sources
    ADD CONSTRAINT fk_task_fact_sources_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT fk_task_inputs_candidate_key_task_reference_records FOREIGN KEY (candidate_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT fk_task_inputs_human_conclusion_key_task_reference_records FOREIGN KEY (human_conclusion_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT fk_task_inputs_input_set_key_task_reference_records FOREIGN KEY (input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT fk_task_inputs_source_key_task_reference_records FOREIGN KEY (source_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_inputs
    ADD CONSTRAINT fk_task_inputs_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.task_operation_links
    ADD CONSTRAINT fk_task_operation_links_input_set_key_task_reference_records FOREIGN KEY (input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_operation_links
    ADD CONSTRAINT fk_task_operation_links_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.task_operation_observations
    ADD CONSTRAINT fk_task_operation_observations_authorization_decision_i_a4f9 FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.task_operation_observations
    ADD CONSTRAINT fk_task_operation_observations_project_id_task_fact_sources FOREIGN KEY (project_id, source_id) REFERENCES cloudhelm.task_fact_sources(project_id, source_id);

ALTER TABLE ONLY cloudhelm.task_operation_observations
    ADD CONSTRAINT fk_task_operation_observations_task_id_task_operation_links FOREIGN KEY (task_id, operation_id) REFERENCES cloudhelm.task_operation_links(task_id, operation_id);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT fk_task_reference_records_authorization_decision_id_aud_7eeb FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.task_reference_records
    ADD CONSTRAINT fk_task_reference_records_project_id_task_fact_sources FOREIGN KEY (project_id, source_id) REFERENCES cloudhelm.task_fact_sources(project_id, source_id);

ALTER TABLE ONLY cloudhelm.task_run_links
    ADD CONSTRAINT fk_task_run_links_history_key_task_reference_records FOREIGN KEY (history_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_run_links
    ADD CONSTRAINT fk_task_run_links_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.task_wait_conditions
    ADD CONSTRAINT fk_task_wait_conditions_conclusion_evidence_key_task_re_1814 FOREIGN KEY (conclusion_evidence_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_wait_conditions
    ADD CONSTRAINT fk_task_wait_conditions_input_set_key_task_reference_records FOREIGN KEY (input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.task_wait_conditions
    ADD CONSTRAINT fk_task_wait_conditions_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT fk_tasks_cancel_command_id_commands FOREIGN KEY (cancel_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT fk_tasks_completion_report FOREIGN KEY (task_id, completion_report_id) REFERENCES cloudhelm.task_completion_reports(task_id, report_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT fk_tasks_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.tasks
    ADD CONSTRAINT fk_tasks_project_id_task_declarations FOREIGN KEY (project_id, declaration_id) REFERENCES cloudhelm.task_declarations(project_id, declaration_id);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT fk_work_items_acceptance_evidence_key_task_reference_records FOREIGN KEY (acceptance_evidence_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT fk_work_items_accepted_input_set_key_task_reference_records FOREIGN KEY (accepted_input_set_key) REFERENCES cloudhelm.task_reference_records(reference_key);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT fk_work_items_declaration_id_task_declarations FOREIGN KEY (declaration_id) REFERENCES cloudhelm.task_declarations(declaration_id);

ALTER TABLE ONLY cloudhelm.work_items
    ADD CONSTRAINT fk_work_items_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.workflow_bindings
    ADD CONSTRAINT fk_workflow_bindings_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT fk_workspace_development_environment_operations_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT fk_workspace_development_environment_operations_command FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.workspace_development_environment_operations
    ADD CONSTRAINT fk_workspace_development_environment_operations_scope FOREIGN KEY (environment_id, project_id, task_id, workspace_id) REFERENCES cloudhelm.workspace_development_environments(environment_id, project_id, task_id, workspace_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT fk_workspace_development_environments_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT fk_workspace_development_environments_command FOREIGN KEY (created_by_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.workspace_development_environments
    ADD CONSTRAINT fk_workspace_development_environments_workspace_owner FOREIGN KEY (workspace_id, project_id, task_id, work_item_id, owner_user_id, source_id, source_revision) REFERENCES cloudhelm.workspaces(workspace_id, project_id, task_id, work_item_id, owner_user_id, source_id, source_revision);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_authorization FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_command FOREIGN KEY (created_by_command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_owner_user FOREIGN KEY (owner_user_id) REFERENCES cloudhelm.users(user_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_source_revision FOREIGN KEY (project_id, source_id, source_revision_id) REFERENCES cloudhelm.source_revisions(project_id, repository_id, source_revision_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_task_owner FOREIGN KEY (project_id, task_id) REFERENCES cloudhelm.tasks(project_id, task_id);

ALTER TABLE ONLY cloudhelm.workspaces
    ADD CONSTRAINT fk_workspaces_work_item_owner FOREIGN KEY (task_id, work_item_id) REFERENCES cloudhelm.work_items(task_id, work_item_id);

ALTER TABLE ONLY cloudhelm.merge_queue
    ADD CONSTRAINT merge_queue_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.merge_queue
    ADD CONSTRAINT merge_queue_task_id_fkey FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.releases
    ADD CONSTRAINT releases_authorization_decision_id_fkey FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id);

ALTER TABLE ONLY cloudhelm.releases
    ADD CONSTRAINT releases_command_id_fkey FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE ONLY cloudhelm.releases
    ADD CONSTRAINT releases_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.sync_dispatch_events
    ADD CONSTRAINT sync_dispatch_events_event_id_fkey FOREIGN KEY (event_id) REFERENCES cloudhelm.event_log(event_id);

ALTER TABLE ONLY cloudhelm.sync_dispatch_events
    ADD CONSTRAINT sync_dispatch_events_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.sync_streams(project_id);

ALTER TABLE ONLY cloudhelm.sync_streams
    ADD CONSTRAINT sync_streams_project_id_fkey FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id);

ALTER TABLE ONLY cloudhelm.verification_dependencies
    ADD CONSTRAINT verification_dependencies_report_id_fkey FOREIGN KEY (report_id) REFERENCES cloudhelm.event_log(event_id);

ALTER TABLE ONLY cloudhelm.verification_dependencies
    ADD CONSTRAINT verification_dependencies_task_id_fkey FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.workspace_handoffs
    ADD CONSTRAINT workspace_handoffs_task_id_fkey FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id);

ALTER TABLE ONLY cloudhelm.workspace_handoffs
    ADD CONSTRAINT workspace_handoffs_workspace_id_fkey FOREIGN KEY (workspace_id) REFERENCES cloudhelm.workspaces(workspace_id);

CREATE TABLE cloudhelm.runner_check_steps (
    reservation_id character varying(160) NOT NULL REFERENCES cloudhelm.resource_reservations(reservation_id),
    step_key character varying(160) NOT NULL,
    run_id character varying(160) NOT NULL REFERENCES cloudhelm.commands(command_id),
    job_json jsonb NOT NULL,
    report_json jsonb,
    CONSTRAINT pk_runner_check_steps PRIMARY KEY (reservation_id, step_key)
);

CREATE UNIQUE INDEX ix_runner_check_steps_pending ON cloudhelm.runner_check_steps (reservation_id)
    WHERE report_json IS NULL;

CREATE TABLE cloudhelm.probe_policies (
    policy_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    probe_key VARCHAR(160) DEFAULT 'default' NOT NULL,
    source VARCHAR(24) NOT NULL,
    revision BIGINT NOT NULL,
    settings_json JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    CONSTRAINT pk_probe_policies PRIMARY KEY (policy_id),
    CONSTRAINT uq_probe_policies_binding_key_rev UNIQUE (binding_id, probe_key, revision),
    CONSTRAINT fk_probe_policies_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_probe_policies_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE cloudhelm.probe_schedules (
    policy_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    probe_key VARCHAR(160) NOT NULL,
    source VARCHAR(24) NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    interval_seconds BIGINT NOT NULL,
    executor_instance VARCHAR(160),
    generation BIGINT,
    last_sequence BIGINT DEFAULT '0' NOT NULL,
    next_scheduled_at TIMESTAMP WITH TIME ZONE,
    inflight_sequence BIGINT,
    inflight_scheduled_at TIMESTAMP WITH TIME ZONE,
    inflight_expires_at TIMESTAMP WITH TIME ZONE,
    last_scheduled_at TIMESTAMP WITH TIME ZONE,
    last_observed_at TIMESTAMP WITH TIME ZONE,
    last_received_at TIMESTAMP WITH TIME ZONE,
    last_gap_at TIMESTAMP WITH TIME ZONE,
    last_gap_reason VARCHAR(64),
    last_sampler_error VARCHAR(256),
    consecutive_gaps BIGINT DEFAULT '0' NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_probe_schedules PRIMARY KEY (policy_id),
    CONSTRAINT fk_probe_schedules_policy_id_probe_policies FOREIGN KEY(policy_id) REFERENCES cloudhelm.probe_policies (policy_id),
    CONSTRAINT fk_probe_schedules_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id)
);
CREATE INDEX ix_probe_schedules_due ON cloudhelm.probe_schedules (source, enabled, next_scheduled_at);
CREATE INDEX ix_probe_schedules_binding_key ON cloudhelm.probe_schedules (binding_id, probe_key);

CREATE TABLE cloudhelm.probe_trials (
    trial_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    probe_key VARCHAR(160) DEFAULT 'default' NOT NULL,
    source VARCHAR(24) NOT NULL,
    settings_json JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    result_json JSONB,
    command_id VARCHAR(160) NOT NULL,
    CONSTRAINT pk_probe_trials PRIMARY KEY (trial_id),
    CONSTRAINT fk_probe_trials_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_probe_trials_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE cloudhelm.probe_samples (
    policy_id VARCHAR(160) NOT NULL,
    sequence BIGINT NOT NULL,
    executor_instance VARCHAR(160),
    generation BIGINT,
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    result_json JSONB NOT NULL,
    passed BOOLEAN NOT NULL,
    scheduled_at TIMESTAMP WITH TIME ZONE,
    expires_at TIMESTAMP WITH TIME ZONE,
    gap_before BOOLEAN DEFAULT false NOT NULL,
    gap_reason VARCHAR(64),
    sampler_error VARCHAR(256),
    CONSTRAINT pk_probe_samples PRIMARY KEY (policy_id, sequence),
    CONSTRAINT fk_probe_samples_policy_id_probe_policies FOREIGN KEY(policy_id) REFERENCES cloudhelm.probe_policies (policy_id)
);

CREATE TABLE cloudhelm.drift_records (
    drift_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    observation_id VARCHAR(160) NOT NULL,
    observed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    value_json JSONB NOT NULL,
    CONSTRAINT pk_drift_records PRIMARY KEY (drift_id),
    CONSTRAINT fk_drift_records_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_drift_records_observation_id_delivery_target_observations FOREIGN KEY(observation_id) REFERENCES cloudhelm.delivery_target_observations (observation_id)
);

CREATE TABLE cloudhelm.incidents (
    incident_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    group_key VARCHAR(160) NOT NULL,
    status VARCHAR(24) NOT NULL,
    opened_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    last_observed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    previous_id VARCHAR(160),
    acknowledged_at TIMESTAMP WITH TIME ZONE,
    acknowledged_by VARCHAR(160),
    value_json JSONB NOT NULL,
    CONSTRAINT pk_incidents PRIMARY KEY (incident_id),
    CONSTRAINT fk_incidents_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_incidents_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incidents_previous_id_incidents FOREIGN KEY(previous_id) REFERENCES cloudhelm.incidents (incident_id)
);

CREATE TABLE cloudhelm.incident_responses (
    response_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    origin VARCHAR(16) DEFAULT 'manual' NOT NULL,
    target_kind VARCHAR(32) NOT NULL,
    target_id VARCHAR(160) NOT NULL,
    observation_id VARCHAR(160),
    observed_at TIMESTAMP WITH TIME ZONE,
    environment_revision BIGINT,
    release_id VARCHAR(160),
    created_by VARCHAR(160),
    command_id VARCHAR(160),
    metadata_json JSONB DEFAULT '{}'::jsonb NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_incident_responses PRIMARY KEY (response_id),
    CONSTRAINT ck_incident_responses_kind CHECK (kind IN ('investigation', 'restart', 'rollback', 'restore', 'repair', 'backmerge')),
    CONSTRAINT ck_incident_responses_origin CHECK (origin IN ('manual', 'automatic')),
    CONSTRAINT uq_incident_responses_target UNIQUE (incident_id, kind, target_kind, target_id),
    CONSTRAINT fk_incident_responses_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_incident_responses_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incident_responses_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_incident_responses_release_id_releases FOREIGN KEY(release_id) REFERENCES cloudhelm.releases (release_id),
    CONSTRAINT fk_incident_responses_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_incident_responses_incident ON cloudhelm.incident_responses (incident_id, created_at);
CREATE INDEX ix_incident_responses_target ON cloudhelm.incident_responses (target_kind, target_id);

CREATE TABLE cloudhelm.incident_remediation_states (
    incident_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    status VARCHAR(32) DEFAULT 'active' NOT NULL,
    investigate_count BIGINT DEFAULT '0' NOT NULL,
    restart_count BIGINT DEFAULT '0' NOT NULL,
    rollback_count BIGINT DEFAULT '0' NOT NULL,
    repair_count BIGINT DEFAULT '0' NOT NULL,
    rework_attempts_used BIGINT DEFAULT '0' NOT NULL,
    rework_attempts_limit BIGINT DEFAULT '0' NOT NULL,
    repair_budget_amount VARCHAR(25),
    repair_budget_currency VARCHAR(3),
    repair_budget_spent VARCHAR(25) DEFAULT '0' NOT NULL,
    stop_reason VARCHAR(160),
    pending_todo_kind VARCHAR(64),
    pending_target_id VARCHAR(160),
    last_action_kind VARCHAR(32),
    last_response_id VARCHAR(160),
    summary_json JSONB DEFAULT '{}'::jsonb NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_incident_remediation_states PRIMARY KEY (incident_id),
    CONSTRAINT ck_incident_remediation_states_status CHECK (status IN ('active', 'waiting_action', 'waiting_observation', 'waiting_human', 'stopped', 'recovered')),
    CONSTRAINT fk_incident_remediation_states_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_incident_remediation_states_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incident_remediation_states_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id)
);

CREATE TABLE cloudhelm.notification_channels (
    channel_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160),
    name VARCHAR(80) NOT NULL,
    channel_type VARCHAR(24) NOT NULL,
    config_json JSONB NOT NULL,
    secret_sha256 VARCHAR(71),
    enabled BOOLEAN DEFAULT true NOT NULL,
    created_by VARCHAR(160) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_notification_channels PRIMARY KEY (channel_id),
    CONSTRAINT ck_notification_channels_channel_type CHECK (channel_type IN ('webhook', 'slack', 'feishu', 'dingtalk', 'wecom', 'email_smtp')),
    CONSTRAINT ck_notification_channels_secret_sha256 CHECK (secret_sha256 IS NULL OR secret_sha256 ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT fk_notification_channels_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_notification_channels_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_notification_channels_created_by_users FOREIGN KEY(created_by) REFERENCES cloudhelm.users (user_id)
);
CREATE INDEX ix_notification_channels_project_binding ON cloudhelm.notification_channels (project_id, binding_id);

CREATE TABLE cloudhelm.notification_channel_secret_payloads (
    channel_id VARCHAR(160) NOT NULL,
    ciphertext BYTEA NOT NULL,
    CONSTRAINT pk_notification_channel_secret_payloads PRIMARY KEY (channel_id),
    CONSTRAINT ck_notification_channel_secret_payloads_ciphertext_bounded CHECK (octet_length(ciphertext) BETWEEN 54 AND 16437),
    CONSTRAINT fk_notification_channel_secret_payloads_channel_id FOREIGN KEY(channel_id) REFERENCES cloudhelm.notification_channels (channel_id) ON DELETE CASCADE
);

CREATE TABLE cloudhelm.notification_policies (
    policy_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    revision BIGINT NOT NULL,
    settings_json JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    CONSTRAINT pk_notification_policies PRIMARY KEY (policy_id),
    CONSTRAINT uq_notification_policies_binding_id UNIQUE (binding_id, revision),
    CONSTRAINT fk_notification_policies_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_notification_policies_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE cloudhelm.notification_outbox (
    notification_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    policy_id VARCHAR(160) NOT NULL,
    policy_revision BIGINT DEFAULT '1' NOT NULL,
    channel_id VARCHAR(160) DEFAULT 'default' NOT NULL,
    change VARCHAR(24) NOT NULL,
    recipient_id VARCHAR(160) NOT NULL,
    status VARCHAR(24) NOT NULL,
    attempts BIGINT DEFAULT '0' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    next_attempt_at TIMESTAMP WITH TIME ZONE,
    delivered_at TIMESTAMP WITH TIME ZONE,
    acknowledged_at TIMESTAMP WITH TIME ZONE,
    acknowledged_by VARCHAR(160),
    suppression_reason VARCHAR(64),
    silence_until TIMESTAMP WITH TIME ZONE,
    escalation_reason VARCHAR(64),
    escalated_from_id VARCHAR(160),
    last_attempt_at TIMESTAMP WITH TIME ZONE,
    last_status_code BIGINT,
    last_detail VARCHAR(512),
    message_detail VARCHAR(512),
    channel_message_ref VARCHAR(256),
    reconciliation_status VARCHAR(32) DEFAULT 'none' NOT NULL,
    manual_resolved_by VARCHAR(160),
    manual_resolved_at TIMESTAMP WITH TIME ZONE,
    manual_resolution_note VARCHAR(512),
    CONSTRAINT pk_notification_outbox PRIMARY KEY (notification_id),
    CONSTRAINT uq_notification_outbox_incident_change_channel UNIQUE (incident_id, change, channel_id),
    CONSTRAINT ck_notification_outbox_suppression_reason CHECK (suppression_reason IS NULL OR suppression_reason IN ('silenced', 'cooldown', 'incident_recovered', 'incident_acknowledged', 'channel_disabled')),
    CONSTRAINT ck_notification_outbox_suppressed_requires_reason CHECK (status <> 'suppressed' OR suppression_reason IS NOT NULL),
    CONSTRAINT fk_notification_outbox_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_notification_outbox_policy_id_notification_policies FOREIGN KEY(policy_id) REFERENCES cloudhelm.notification_policies (policy_id),
    CONSTRAINT fk_notification_outbox_escalated_from_id_notification_outbox FOREIGN KEY(escalated_from_id) REFERENCES cloudhelm.notification_outbox (notification_id)
);

CREATE TABLE cloudhelm.notification_attempts (
    attempt_id VARCHAR(160) NOT NULL,
    notification_id VARCHAR(160) NOT NULL,
    attempt_no BIGINT NOT NULL,
    kind VARCHAR(24) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    outcome VARCHAR(32) NOT NULL,
    status_code BIGINT,
    detail VARCHAR(512),
    external_ref VARCHAR(256),
    actor_id VARCHAR(160),
    CONSTRAINT pk_notification_attempts PRIMARY KEY (attempt_id),
    CONSTRAINT uq_notification_attempts_no UNIQUE (notification_id, attempt_no),
    CONSTRAINT fk_notification_attempts_notification_id_notification_outbox FOREIGN KEY(notification_id) REFERENCES cloudhelm.notification_outbox (notification_id) ON DELETE CASCADE
);
CREATE INDEX ix_notification_attempts_notification ON cloudhelm.notification_attempts (notification_id, attempt_no);
CREATE INDEX ix_notification_attempts_started_at ON cloudhelm.notification_attempts (started_at);


CREATE INDEX ix_probe_trials_binding ON cloudhelm.probe_trials (binding_id, source, created_at);
CREATE INDEX ix_drift_records_binding ON cloudhelm.drift_records (binding_id, observed_at);
CREATE INDEX ix_incidents_binding_group ON cloudhelm.incidents (binding_id, group_key, opened_at);
CREATE INDEX ix_incidents_previous ON cloudhelm.incidents (previous_id);
CREATE INDEX ix_notification_due ON cloudhelm.notification_outbox (next_attempt_at);
CREATE INDEX ix_environment_observations ON cloudhelm.delivery_target_observations
    (binding_id, observed_at DESC, observation_id DESC);
CREATE INDEX ix_delivery_target_observations_observed_at ON cloudhelm.delivery_target_observations (observed_at);
CREATE INDEX ix_probe_samples_received_at ON cloudhelm.probe_samples (received_at);

CREATE TABLE cloudhelm.evidence_logs (
    binding_id VARCHAR(160) NOT NULL,
    service VARCHAR(63) NOT NULL,
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    lines_json JSONB NOT NULL,
    truncated BOOLEAN NOT NULL,
    gap BOOLEAN NOT NULL,
    CONSTRAINT pk_evidence_logs PRIMARY KEY (binding_id, service, at),
    CONSTRAINT fk_evidence_logs_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id)
);
CREATE INDEX ix_evidence_logs_at ON cloudhelm.evidence_logs (at);

CREATE TABLE cloudhelm.evidence_metrics (
    binding_id VARCHAR(160) NOT NULL,
    period_seconds INTEGER NOT NULL,
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    source VARCHAR(160) NOT NULL,
    last_at TIMESTAMP WITH TIME ZONE NOT NULL,
    samples INTEGER NOT NULL,
    state VARCHAR(16),
    cpu_millicores BIGINT,
    memory_bytes BIGINT,
    duration_ms BIGINT,
    failures INTEGER NOT NULL,
    gap BOOLEAN NOT NULL,
    CONSTRAINT pk_evidence_metrics PRIMARY KEY (binding_id, period_seconds, at, source),
    CONSTRAINT fk_evidence_metrics_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id)
);
CREATE INDEX ix_evidence_metrics_at_period ON cloudhelm.evidence_metrics (at, period_seconds);

CREATE TABLE cloudhelm.incident_investigations (
    incident_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    release_id VARCHAR(160),
    latest_response_id VARCHAR(160),
    budget_amount VARCHAR(25),
    budget_currency VARCHAR(3),
    report_json JSONB NOT NULL,
    CONSTRAINT pk_incident_investigations PRIMARY KEY (incident_id),
    CONSTRAINT fk_incident_investigations_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_incident_investigations_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incident_investigations_release_id_releases FOREIGN KEY(release_id) REFERENCES cloudhelm.releases (release_id)
);

CREATE TABLE cloudhelm.incident_investigation_runs (
    response_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    release_id VARCHAR(160),
    observation_id VARCHAR(160),
    command_id VARCHAR(160) NOT NULL,
    session_id VARCHAR(160),
    run_id VARCHAR(160) NOT NULL,
    origin VARCHAR(16) DEFAULT 'manual' NOT NULL,
    budget_amount VARCHAR(25) NOT NULL,
    budget_currency VARCHAR(3) NOT NULL,
    created_by VARCHAR(160),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_incident_investigation_runs PRIMARY KEY (response_id),
    CONSTRAINT uq_incident_investigation_runs_command_id UNIQUE (command_id),
    CONSTRAINT uq_incident_investigation_runs_run_id UNIQUE (run_id),
    CONSTRAINT fk_incident_investigation_runs_response_id_incident_responses FOREIGN KEY(response_id) REFERENCES cloudhelm.incident_responses (response_id),
    CONSTRAINT fk_incident_investigation_runs_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_incident_investigation_runs_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incident_investigation_runs_release_id_releases FOREIGN KEY(release_id) REFERENCES cloudhelm.releases (release_id),
    CONSTRAINT fk_incident_investigation_runs_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_incident_investigation_runs_incident ON cloudhelm.incident_investigation_runs (incident_id, created_at);

CREATE TABLE cloudhelm.project_deliveries (
    delivery_id varchar(160) PRIMARY KEY,
    project_id varchar(160) NOT NULL REFERENCES cloudhelm.projects(project_id),
    task_id varchar(160) UNIQUE REFERENCES cloudhelm.tasks(task_id),
    command_id varchar(160) NOT NULL UNIQUE REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    origin varchar(32) NOT NULL,
    source_id varchar(160) NOT NULL,
    source_revision_id varchar(160),
    source_commit varchar(64) NOT NULL,
    target_branch varchar(200) NOT NULL,
    release_id varchar(160),
    project_revision bigint NOT NULL,
    policy_json jsonb NOT NULL,
    binding_ids jsonb NOT NULL,
    incident_id varchar(160),
    parent_delivery_id varchar(160),
    source_deployment_id varchar(160),
    rework_limit bigint,
    budget_limit_amount varchar(25),
    budget_limit_currency varchar(3),
    created_at timestamptz DEFAULT now() NOT NULL
);
CREATE INDEX ix_project_deliveries_incident ON cloudhelm.project_deliveries (incident_id);
CREATE INDEX ix_project_deliveries_binding_ids ON cloudhelm.project_deliveries USING gin (binding_ids);
CREATE INDEX ix_project_deliveries_project_created ON cloudhelm.project_deliveries (project_id, created_at DESC, delivery_id DESC);

CREATE TABLE cloudhelm.incident_repairs (
    response_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    task_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    repository_id VARCHAR(160) NOT NULL,
    source_commit VARCHAR(64) NOT NULL,
    maintenance_branch VARCHAR(200) NOT NULL,
    value_json JSONB NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    delivery_id VARCHAR(160),
    origin VARCHAR(16) DEFAULT 'manual' NOT NULL,
    created_by VARCHAR(160),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_incident_repairs PRIMARY KEY (response_id),
    CONSTRAINT uq_incident_repairs_task_id UNIQUE (task_id),
    CONSTRAINT uq_incident_repairs_maintenance_branch UNIQUE (maintenance_branch),
    CONSTRAINT uq_incident_repairs_incident_task UNIQUE (incident_id, task_id),
    CONSTRAINT fk_incident_repairs_response_id_incident_responses FOREIGN KEY(response_id) REFERENCES cloudhelm.incident_responses (response_id),
    CONSTRAINT fk_incident_repairs_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_incident_repairs_task_id_tasks FOREIGN KEY(task_id) REFERENCES cloudhelm.tasks (task_id),
    CONSTRAINT fk_incident_repairs_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_incident_repairs_repository_id_repositories FOREIGN KEY(repository_id) REFERENCES cloudhelm.repositories (repository_id),
    CONSTRAINT fk_incident_repairs_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_incident_repairs_delivery_id_project_deliveries FOREIGN KEY(delivery_id) REFERENCES cloudhelm.project_deliveries (delivery_id)
);
CREATE INDEX ix_incident_repairs_incident ON cloudhelm.incident_repairs (incident_id, created_at);

CREATE TABLE cloudhelm.environment_restarts (
    operation_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160),
    command_id VARCHAR(160) NOT NULL,
    status VARCHAR(24) NOT NULL,
    plan_digest VARCHAR(71) NOT NULL,
    approval_revision BIGINT,
    preauthorization_revision BIGINT,
    grant_id VARCHAR(160),
    value_json JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_environment_restarts PRIMARY KEY (operation_id),
    CONSTRAINT ck_environment_restarts_status CHECK (status IN ('pending', 'approved', 'expired', 'invalidated', 'issued', 'unknown', 'succeeded', 'not_started')),
    CONSTRAINT ck_environment_restarts_plan_digest CHECK (plan_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_environment_restarts_bounded_payload CHECK (jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 131072),
    CONSTRAINT fk_environment_restarts_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_environment_restarts_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_environment_restarts_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_environment_restarts_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_environment_restarts_binding_created ON cloudhelm.environment_restarts (binding_id, created_at DESC);
CREATE INDEX ix_environment_restarts_incident ON cloudhelm.environment_restarts (incident_id);

CREATE TABLE cloudhelm.environment_backups (
    backup_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    operation_id VARCHAR(160) NOT NULL,
    release_id VARCHAR(160),
    database_revision VARCHAR(128),
    status VARCHAR(24) NOT NULL,
    plan_digest VARCHAR(71),
    grant_id VARCHAR(160),
    preauthorization_revision BIGINT,
    size_bytes BIGINT,
    sha256_digest VARCHAR(71),
    manifest_json JSONB NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    created_by VARCHAR(160) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    completed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_environment_backups PRIMARY KEY (backup_id),
    CONSTRAINT uq_environment_backups_operation_id UNIQUE (operation_id),
    CONSTRAINT ck_environment_backups_status CHECK (status IN ('pending', 'approved', 'issued', 'running', 'succeeded', 'failed', 'unknown', 'not_started', 'expired', 'invalidated', 'deleted')),
    CONSTRAINT ck_environment_backups_plan_digest CHECK (plan_digest IS NULL OR plan_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_environment_backups_sha256_digest CHECK (sha256_digest IS NULL OR sha256_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT fk_environment_backups_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_environment_backups_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_environment_backups_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_environment_backups_created_by_users FOREIGN KEY(created_by) REFERENCES cloudhelm.users (user_id)
);
CREATE INDEX ix_environment_backups_binding_created ON cloudhelm.environment_backups (binding_id, created_at DESC);

CREATE TABLE cloudhelm.environment_restores (
    restore_id VARCHAR(160) NOT NULL,
    backup_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    binding_id VARCHAR(160) NOT NULL,
    operation_id VARCHAR(160) NOT NULL,
    status VARCHAR(24) NOT NULL,
    plan_digest VARCHAR(71),
    grant_id VARCHAR(160),
    plan_json JSONB NOT NULL,
    result_json JSONB,
    command_id VARCHAR(160) NOT NULL,
    approval_command_id VARCHAR(160),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_environment_restores PRIMARY KEY (restore_id),
    CONSTRAINT uq_environment_restores_operation_id UNIQUE (operation_id),
    CONSTRAINT ck_environment_restores_status CHECK (status IN ('pending', 'approved', 'issued', 'running', 'succeeded', 'failed', 'unknown', 'not_started', 'expired', 'invalidated')),
    CONSTRAINT ck_environment_restores_plan_digest CHECK (plan_digest IS NULL OR plan_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT fk_environment_restores_backup_id_environment_backups FOREIGN KEY(backup_id) REFERENCES cloudhelm.environment_backups (backup_id),
    CONSTRAINT fk_environment_restores_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_environment_restores_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT fk_environment_restores_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_environment_restores_binding_created ON cloudhelm.environment_restores (binding_id, created_at DESC);

CREATE TABLE cloudhelm.priority_grants (
    command_id VARCHAR(160) NOT NULL,
    task_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    permission_revision BIGINT NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    approved_at TIMESTAMP WITH TIME ZONE NOT NULL,
    value_json JSONB NOT NULL,
    CONSTRAINT pk_priority_grants PRIMARY KEY (command_id),
    CONSTRAINT fk_priority_grants_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_priority_grants_task_id_tasks FOREIGN KEY(task_id) REFERENCES cloudhelm.tasks (task_id),
    CONSTRAINT fk_priority_grants_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id)
);

CREATE INDEX ix_priority_grants_task ON cloudhelm.priority_grants (task_id, approved_at);

CREATE TABLE cloudhelm.emergency_budgets (
    budget_id VARCHAR(160) NOT NULL,
    incident_id VARCHAR(160) NOT NULL,
    task_id VARCHAR(160) NOT NULL,
    amount NUMERIC(24, 8) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    reason VARCHAR(512) NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    requested_by VARCHAR(160) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    status VARCHAR(16) NOT NULL,
    decision_command_id VARCHAR(160),
    decided_by VARCHAR(160),
    decided_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_emergency_budgets PRIMARY KEY (budget_id),
    CONSTRAINT ck_emergency_budgets_amount CHECK (amount > 0 AND currency IN ('USD', 'CNY')),
    CONSTRAINT ck_emergency_budgets_status CHECK (status IN ('pending', 'approved', 'rejected')),
    CONSTRAINT fk_emergency_budgets_incident_id_incidents FOREIGN KEY(incident_id) REFERENCES cloudhelm.incidents (incident_id),
    CONSTRAINT fk_emergency_budgets_task_id_incident_repairs FOREIGN KEY(task_id) REFERENCES cloudhelm.incident_repairs (task_id),
    CONSTRAINT fk_emergency_budgets_repair FOREIGN KEY(incident_id, task_id) REFERENCES cloudhelm.incident_repairs (incident_id, task_id),
    CONSTRAINT fk_emergency_budgets_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_emergency_budgets_decision_command_id_commands FOREIGN KEY(decision_command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE cloudhelm.priority_decisions (
    workflow_id VARCHAR(160) NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    waiting_workflow_id VARCHAR(160),
    decision VARCHAR(24) NOT NULL,
    decided_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_priority_decisions PRIMARY KEY (workflow_id),
    CONSTRAINT fk_priority_decisions_workflow_id_workflow_bindings FOREIGN KEY(workflow_id) REFERENCES cloudhelm.workflow_bindings (workflow_id),
    CONSTRAINT fk_priority_decisions_command_id_priority_grants FOREIGN KEY(command_id) REFERENCES cloudhelm.priority_grants (command_id)
);

CREATE INDEX ix_priority_waiting ON cloudhelm.priority_decisions (waiting_workflow_id);

CREATE TABLE cloudhelm.github_actions_operations (
    operation_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    command_id VARCHAR(160) NOT NULL,
    active_target VARCHAR(160),
    record_json JSONB NOT NULL,
    CONSTRAINT pk_github_actions_operations PRIMARY KEY (operation_id),
    CONSTRAINT uq_github_actions_operations_command_id UNIQUE (command_id),
    CONSTRAINT uq_github_actions_operations_active_target UNIQUE (active_target),
    CONSTRAINT ck_github_actions_operations_record CHECK (jsonb_typeof(record_json) = 'object' AND octet_length(record_json::text) <= 16384 AND (record_json ->> 'operation_id') IS NOT DISTINCT FROM operation_id AND (record_json ->> 'project_id') IS NOT DISTINCT FROM project_id),
    CONSTRAINT fk_github_actions_operations_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_github_actions_operations_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX ix_github_actions_project ON cloudhelm.github_actions_operations (project_id);

ALTER TABLE ONLY cloudhelm.agent_model_requests
    ADD CONSTRAINT fk_agent_model_requests_emergency_budget_id_emergency_budgets FOREIGN KEY (emergency_budget_id) REFERENCES cloudhelm.emergency_budgets (budget_id);

CREATE TABLE cloudhelm.autopilot_jobs (
    workflow_id VARCHAR(160) NOT NULL,
    dedupe_key VARCHAR(160) NOT NULL,
    action VARCHAR(64) NOT NULL,
    trigger_kind VARCHAR(64),
    related_object_kind VARCHAR(32),
    related_object_id VARCHAR(160),
    subject_kind VARCHAR(32) NOT NULL,
    subject_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    source_command_id VARCHAR(160) NOT NULL,
    expected_permission_revision BIGINT NOT NULL,
    expected_control_revision BIGINT,
    expected_input_validity_revision BIGINT,
    request_digest VARCHAR(71) NOT NULL,
    state VARCHAR(16) DEFAULT 'queued' NOT NULL,
    reason_code VARCHAR(64),
    attempts INTEGER DEFAULT 0 NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_autopilot_jobs PRIMARY KEY (workflow_id),
    CONSTRAINT uq_autopilot_jobs_dedupe_key UNIQUE (dedupe_key),
    CONSTRAINT ck_autopilot_jobs_autopilot_subject_kind CHECK (subject_kind IN ('task', 'release', 'incident', 'delivery')),
    CONSTRAINT ck_autopilot_jobs_autopilot_state CHECK (state IN ('queued', 'running', 'waiting_user', 'waiting_external', 'ready', 'failed', 'completed')),
    CONSTRAINT ck_autopilot_jobs_autopilot_permission_revision CHECK (expected_permission_revision BETWEEN 1 AND 9007199254740991),
    CONSTRAINT ck_autopilot_jobs_autopilot_control_revision CHECK (expected_control_revision IS NULL OR expected_control_revision BETWEEN 0 AND 9007199254740991),
    CONSTRAINT ck_autopilot_jobs_autopilot_input_revision CHECK (expected_input_validity_revision IS NULL OR expected_input_validity_revision BETWEEN 0 AND 9007199254740991),
    CONSTRAINT ck_autopilot_jobs_autopilot_attempts CHECK (attempts >= 0),
    CONSTRAINT ck_autopilot_jobs_autopilot_request_digest CHECK (request_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_autopilot_jobs_related_pair CHECK ((related_object_kind IS NULL) = (related_object_id IS NULL)),
    CONSTRAINT ck_autopilot_jobs_trigger_kind CHECK (trigger_kind IS NULL OR trigger_kind ~ '^[a-z][a-z0-9_]{0,63}$'),
    CONSTRAINT fk_autopilot_jobs_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_autopilot_jobs_source_command_id_commands FOREIGN KEY(source_command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX ix_autopilot_jobs_project_subject ON cloudhelm.autopilot_jobs (project_id, subject_id);
CREATE INDEX ix_autopilot_jobs_waiting ON cloudhelm.autopilot_jobs (project_id, action, state, subject_kind, subject_id)
    WHERE state IN ('waiting_external', 'waiting_user', 'queued', 'running');

CREATE TABLE cloudhelm.deployment_analyses (
    analysis_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    source_ref_json JSONB NOT NULL,
    app_directory TEXT NOT NULL,
    reason TEXT NOT NULL,
    binding_id VARCHAR(160),
    result_id VARCHAR(160),
    command_id VARCHAR(160) NOT NULL,
    budget_amount VARCHAR(25) NOT NULL,
    budget_currency VARCHAR(3) NOT NULL,
    created_by VARCHAR(160) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    handoff_json JSONB,
    evidence_json JSONB,
    output_ref_json JSONB,
    lock_revision INTEGER DEFAULT '0' NOT NULL,
    CONSTRAINT pk_deployment_analyses PRIMARY KEY (analysis_id),
    CONSTRAINT fk_deployment_analyses_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_deployment_analyses_binding_id_environment_bindings FOREIGN KEY(binding_id) REFERENCES cloudhelm.environment_bindings (binding_id),
    CONSTRAINT uq_deployment_analyses_command_id UNIQUE (command_id),
    CONSTRAINT fk_deployment_analyses_command_id_commands FOREIGN KEY(command_id) REFERENCES cloudhelm.commands (command_id)
);

ALTER TABLE ONLY cloudhelm.agent_sessions
    ADD CONSTRAINT fk_agent_sessions_task_id_work_items FOREIGN KEY (task_id, work_item_id) REFERENCES cloudhelm.work_items(task_id, work_item_id),
    ADD CONSTRAINT fk_agent_sessions_analysis_id_deployment_analyses FOREIGN KEY (analysis_id) REFERENCES cloudhelm.deployment_analyses(analysis_id),
    ADD CONSTRAINT fk_agent_sessions_incident_id_incident_investigations FOREIGN KEY (incident_id) REFERENCES cloudhelm.incident_investigations(incident_id);

CREATE INDEX ix_agent_sessions_incident_id ON cloudhelm.agent_sessions (incident_id);

CREATE TABLE cloudhelm.deployment_adoptions (
    adoption_id VARCHAR(160) NOT NULL,
    analysis_id VARCHAR(160) NOT NULL,
    project_id VARCHAR(160) NOT NULL,
    expected_source_ref_json JSONB NOT NULL,
    selected_paths_json JSONB NOT NULL,
    decision VARCHAR(24) NOT NULL,
    task_id VARCHAR(160),
    work_item_id VARCHAR(160),
    created_by VARCHAR(160) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_deployment_adoptions PRIMARY KEY (adoption_id),
    CONSTRAINT ck_deployment_adoptions_decision CHECK (
        (decision = 'record_source' AND task_id IS NULL AND work_item_id IS NULL) OR
        (decision = 'create_work_item' AND task_id IS NOT NULL AND work_item_id IS NOT NULL)
    ),
    CONSTRAINT uq_deployment_adoptions_analysis_id UNIQUE (analysis_id),
    CONSTRAINT fk_deployment_adoptions_analysis_id_deployment_analyses FOREIGN KEY(analysis_id) REFERENCES cloudhelm.deployment_analyses (analysis_id),
    CONSTRAINT fk_deployment_adoptions_project_id_projects FOREIGN KEY(project_id) REFERENCES cloudhelm.projects (project_id),
    CONSTRAINT fk_deployment_adoptions_task_id_tasks FOREIGN KEY(task_id) REFERENCES cloudhelm.tasks (task_id),
    CONSTRAINT fk_deployment_adoptions_work_item_id_work_items FOREIGN KEY(work_item_id) REFERENCES cloudhelm.work_items (work_item_id)
);

CREATE TABLE cloudhelm.environment_authorizations (
    binding_id varchar(160) NOT NULL REFERENCES cloudhelm.environment_bindings(binding_id),
    revision bigint NOT NULL,
    project_id varchar(160) NOT NULL REFERENCES cloudhelm.projects(project_id),
    command_id varchar(160) NOT NULL UNIQUE REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    scope jsonb,
    updated_by varchar(160) NOT NULL REFERENCES cloudhelm.users(user_id),
    updated_at timestamptz NOT NULL,
    PRIMARY KEY(binding_id, revision)
);

CREATE TABLE cloudhelm.artifact_contents (
    project_id character varying(160) NOT NULL,
    archive_digest character varying(71) NOT NULL,
    storage_id character varying(160) NOT NULL,
    platform character varying(32) NOT NULL,
    size_bytes bigint NOT NULL,
    manifest_digest character varying(71) NOT NULL,
    config_digest character varying(71) NOT NULL,
    image_id character varying(71) NOT NULL,
    layers_json jsonb NOT NULL,
    content_json jsonb NOT NULL,
    content_digest character varying(71) NOT NULL,
    source_kind character varying(32) NOT NULL,
    source_operation_id character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT pk_artifact_contents PRIMARY KEY (project_id, archive_digest),
    CONSTRAINT uq_artifact_contents_project_storage UNIQUE (project_id, storage_id),
    CONSTRAINT ck_artifact_contents_digests CHECK (
        archive_digest ~ '^sha256:[0-9a-f]{64}$'
        AND manifest_digest ~ '^sha256:[0-9a-f]{64}$'
        AND config_digest ~ '^sha256:[0-9a-f]{64}$'
        AND image_id ~ '^sha256:[0-9a-f]{64}$'
        AND content_digest ~ '^sha256:[0-9a-f]{64}$'
    ),
    CONSTRAINT ck_artifact_contents_storage_identity CHECK (storage_id = 'oci-' || substring(archive_digest FROM 8)),
    CONSTRAINT ck_artifact_contents_platform CHECK (platform IN ('linux/amd64', 'linux/arm64')),
    CONSTRAINT ck_artifact_contents_size_bytes CHECK (size_bytes BETWEEN 1024 AND 2147483648),
    CONSTRAINT ck_artifact_contents_source_kind CHECK (source_kind IN ('build', 'registry_download')),
    CONSTRAINT ck_artifact_contents_bounded_layers CHECK (
        jsonb_typeof(layers_json) = 'array' AND octet_length(layers_json::text) <= 524288
    ),
    CONSTRAINT ck_artifact_contents_bounded_content CHECK (
        jsonb_typeof(content_json) = 'object' AND octet_length(content_json::text) <= 1048576
    ),
    CONSTRAINT fk_artifact_contents_project_id_projects FOREIGN KEY (project_id)
        REFERENCES cloudhelm.projects (project_id)
);

CREATE TABLE cloudhelm.artifact_locations (
    location_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    archive_digest character varying(71) NOT NULL,
    storage_id character varying(160) NOT NULL,
    store_kind character varying(32) NOT NULL,
    archive_store_id character varying(160),
    runner_id character varying(160),
    physical_host_id character varying(160),
    status character varying(32) DEFAULT 'verified' NOT NULL,
    last_verified_at timestamp with time zone DEFAULT now() NOT NULL,
    last_error_code character varying(160),
    metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT pk_artifact_locations PRIMARY KEY (location_id),
    CONSTRAINT fk_artifact_locations_content FOREIGN KEY (project_id, archive_digest)
        REFERENCES cloudhelm.artifact_contents (project_id, archive_digest),
    CONSTRAINT fk_artifact_locations_archive_store_id_delivery_archive_stores FOREIGN KEY (archive_store_id)
        REFERENCES cloudhelm.delivery_archive_stores (archive_store_id),
    CONSTRAINT fk_artifact_locations_runner_id_resource_runners FOREIGN KEY (runner_id)
        REFERENCES cloudhelm.resource_runners (executor_instance_id),
    CONSTRAINT ck_artifact_locations_archive_digest CHECK (archive_digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_artifact_locations_storage_identity CHECK (storage_id = 'oci-' || substring(archive_digest FROM 8)),
    CONSTRAINT ck_artifact_locations_store_kind CHECK (store_kind IN ('hub', 'node_archive_store')),
    CONSTRAINT ck_artifact_locations_status CHECK (status IN ('verified', 'corrupted', 'disabled')),
    CONSTRAINT ck_artifact_locations_store_scope CHECK (
        (store_kind = 'hub' AND archive_store_id IS NULL AND runner_id IS NULL)
        OR (store_kind = 'node_archive_store' AND archive_store_id IS NOT NULL)
    ),
    CONSTRAINT ck_artifact_locations_bounded_metadata CHECK (
        jsonb_typeof(metadata_json) = 'object' AND octet_length(metadata_json::text) <= 16384
    )
);

CREATE INDEX ix_artifact_locations_lookup
    ON cloudhelm.artifact_locations (project_id, archive_digest, status);

CREATE UNIQUE INDEX uq_artifact_locations_hub
    ON cloudhelm.artifact_locations (project_id, archive_digest)
    WHERE store_kind = 'hub';

CREATE UNIQUE INDEX uq_artifact_locations_node_store
    ON cloudhelm.artifact_locations (project_id, archive_digest, archive_store_id)
    WHERE store_kind = 'node_archive_store';

CREATE TABLE cloudhelm.source_acceptances (
    acceptance_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    build_operation_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    status character varying(16) NOT NULL,
    required_checks_json jsonb NOT NULL,
    test_environment_json jsonb NOT NULL,
    result_json jsonb NOT NULL,
    digest character varying(71) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    revoked_at timestamp with time zone,
    revoked_reason character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT pk_source_acceptances PRIMARY KEY (acceptance_id),
    CONSTRAINT uq_source_acceptances_command_id UNIQUE (command_id),
    CONSTRAINT ck_source_acceptances_source_acceptance_status CHECK (status IN ('passed', 'failed', 'revoked')),
    CONSTRAINT ck_source_acceptances_source_acceptance_digest CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_source_acceptances_source_acceptance_bounded CHECK (
        jsonb_typeof(result_json) = 'object' AND octet_length(result_json::text) <= 131072
    ),
    CONSTRAINT fk_source_acceptances_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id),
    CONSTRAINT fk_source_acceptances_source_revision_id_source_revisions FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions(source_revision_id),
    CONSTRAINT fk_source_acceptances_build_operation_id_build_runs FOREIGN KEY (build_operation_id) REFERENCES cloudhelm.build_runs(operation_id),
    CONSTRAINT fk_source_acceptances_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_source_acceptances_authorization_decision_id_audit_records FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id)
);

CREATE INDEX ix_source_acceptances_project_build
    ON cloudhelm.source_acceptances (project_id, build_operation_id, created_at DESC);

CREATE TABLE cloudhelm.release_validations (
    operation_id character varying(160) NOT NULL,
    command_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    source_kind character varying(32) NOT NULL,
    source_revision_id character varying(160) NOT NULL,
    build_operation_id character varying(160) NOT NULL,
    task_id character varying(160),
    delivery_id character varying(160),
    acceptance_ref_json jsonb,
    human_test_ref_json jsonb,
    state character varying(16) DEFAULT 'queued' NOT NULL,
    stage character varying(16) DEFAULT 'queued' NOT NULL,
    reservation_id character varying(160),
    artifacts_digest character varying(71),
    verification_config_digest character varying(71),
    value_json jsonb NOT NULL,
    digest character varying(71) NOT NULL,
    authorization_decision_id character varying(160) NOT NULL,
    revoked_at timestamp with time zone,
    revoked_reason character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT pk_release_validations PRIMARY KEY (operation_id),
    CONSTRAINT uq_release_validations_command_id UNIQUE (command_id),
    CONSTRAINT ck_release_validations_release_validation_source_kind CHECK (source_kind IN ('source_revision', 'task_merge')),
    CONSTRAINT ck_release_validations_release_validation_source_task CHECK (
        (source_kind = 'source_revision' AND task_id IS NULL)
        OR (source_kind = 'task_merge' AND task_id IS NOT NULL)
    ),
    CONSTRAINT ck_release_validations_release_validation_state CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'revoked')),
    CONSTRAINT ck_release_validations_release_validation_stage CHECK (stage IN ('queued', 'running', 'cleanup', 'finished')),
    CONSTRAINT ck_release_validations_release_validation_digest CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
    CONSTRAINT ck_release_validations_release_validation_bounded CHECK (
        jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 262144
    ),
    CONSTRAINT fk_release_validations_command_id_commands FOREIGN KEY (command_id) REFERENCES cloudhelm.commands(command_id) DEFERRABLE INITIALLY DEFERRED,
    CONSTRAINT fk_release_validations_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id),
    CONSTRAINT fk_release_validations_source_revision_id_source_revisions FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions(source_revision_id),
    CONSTRAINT fk_release_validations_build_operation_id_build_runs FOREIGN KEY (build_operation_id) REFERENCES cloudhelm.build_runs(operation_id),
    CONSTRAINT fk_release_validations_task_id_tasks FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id),
    CONSTRAINT fk_release_validations_delivery_id_project_deliveries FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries(delivery_id),
    CONSTRAINT fk_release_validations_authorization_decision_id_audit_records FOREIGN KEY (authorization_decision_id) REFERENCES cloudhelm.audit_records(decision_id)
);

CREATE INDEX ix_release_validations_project_build
    ON cloudhelm.release_validations (project_id, build_operation_id, created_at DESC);

CREATE INDEX ix_release_validations_project_source
    ON cloudhelm.release_validations (project_id, source_revision_id, created_at DESC);

ALTER TABLE ONLY cloudhelm.releases
    ADD CONSTRAINT fk_releases_source_revision FOREIGN KEY (source_revision_id) REFERENCES cloudhelm.source_revisions(source_revision_id),
    ADD CONSTRAINT fk_releases_build_operation FOREIGN KEY (build_operation_id) REFERENCES cloudhelm.build_runs(operation_id),
    ADD CONSTRAINT fk_releases_validation_operation FOREIGN KEY (validation_operation_id) REFERENCES cloudhelm.release_validations(operation_id),
    ADD CONSTRAINT fk_releases_task FOREIGN KEY (task_id) REFERENCES cloudhelm.tasks(task_id),
    ADD CONSTRAINT fk_releases_delivery FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries(delivery_id);

CREATE INDEX ix_releases_project_created ON cloudhelm.releases (project_id, created_at DESC);
CREATE INDEX ix_releases_project_task ON cloudhelm.releases (project_id, task_id);
CREATE INDEX ix_releases_project_source ON cloudhelm.releases (project_id, source_revision_id);

CREATE TABLE cloudhelm.delivery_config_todos (
    todo_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    delivery_id character varying(160),
    binding_id character varying(160) NOT NULL,
    release_id character varying(160) NOT NULL,
    state character varying(16) DEFAULT 'open' NOT NULL,
    config_revision_id character varying(160),
    resolved_config_revision_id character varying(160),
    missing_json jsonb NOT NULL,
    source_command_id character varying(160),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    CONSTRAINT pk_delivery_config_todos PRIMARY KEY (todo_id),
    CONSTRAINT ck_delivery_config_todos_delivery_config_todo_state CHECK (state IN ('open', 'resolved', 'cancelled', 'superseded')),
    CONSTRAINT ck_delivery_config_todos_delivery_config_todo_bounded CHECK (
        jsonb_typeof(missing_json) = 'object' AND octet_length(missing_json::text) <= 131072
    ),
    CONSTRAINT fk_delivery_config_todos_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id),
    CONSTRAINT fk_delivery_config_todos_delivery_id_project_deliveries FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries(delivery_id),
    CONSTRAINT fk_delivery_config_todos_binding_id_environment_bindings FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id),
    CONSTRAINT fk_delivery_config_todos_release_id_releases FOREIGN KEY (release_id) REFERENCES cloudhelm.releases(release_id),
    CONSTRAINT fk_delivery_config_todos_config_revision_id_environment_configs FOREIGN KEY (config_revision_id) REFERENCES cloudhelm.environment_configs(config_revision_id),
    CONSTRAINT fk_delivery_config_todos_resolved_config_revision_id_env_cfg FOREIGN KEY (resolved_config_revision_id) REFERENCES cloudhelm.environment_configs(config_revision_id)
);

CREATE INDEX ix_delivery_config_todos_open
    ON cloudhelm.delivery_config_todos (project_id, state, binding_id);

CREATE TABLE cloudhelm.deployment_monitoring_observations (
    operation_id character varying(160) NOT NULL,
    project_id character varying(160) NOT NULL,
    binding_id character varying(160) NOT NULL,
    delivery_id character varying(160),
    plan_id character varying(160) NOT NULL,
    release_id character varying(160) NOT NULL,
    executor_instance character varying(160) NOT NULL,
    generation bigint NOT NULL,
    confirmed_at timestamp with time zone NOT NULL,
    status character varying(32) NOT NULL,
    reason_code character varying(160),
    value_json jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    passed_at timestamp with time zone,
    CONSTRAINT pk_deployment_monitoring_observations PRIMARY KEY (operation_id),
    CONSTRAINT ck_deployment_monitoring_observations_status CHECK (status IN ('pending_first_sample', 'passed', 'failed', 'gap')),
    CONSTRAINT ck_deployment_monitoring_observations_generation CHECK (generation BETWEEN 1 AND 9007199254740991),
    CONSTRAINT ck_deployment_monitoring_observations_bounded_payload CHECK (
        jsonb_typeof(value_json) = 'object' AND octet_length(value_json::text) <= 65536
    ),
    CONSTRAINT fk_deployment_monitoring_observations_project_id_projects FOREIGN KEY (project_id) REFERENCES cloudhelm.projects(project_id),
    CONSTRAINT fk_deployment_monitoring_observations_binding_id_env_bindings FOREIGN KEY (binding_id) REFERENCES cloudhelm.environment_bindings(binding_id),
    CONSTRAINT fk_deployment_monitoring_observations_delivery_id_deliveries FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries(delivery_id),
    CONSTRAINT fk_deployment_monitoring_observations_plan_id_deployment_plans FOREIGN KEY (plan_id) REFERENCES cloudhelm.deployment_plans(plan_id),
    CONSTRAINT fk_deployment_monitoring_observations_release_id_releases FOREIGN KEY (release_id) REFERENCES cloudhelm.releases(release_id)
);

CREATE INDEX ix_deployment_monitoring_observations_binding
    ON cloudhelm.deployment_monitoring_observations (binding_id, confirmed_at DESC);

CREATE INDEX ix_deployment_monitoring_observations_delivery
    ON cloudhelm.deployment_monitoring_observations (delivery_id);

ALTER TABLE ONLY cloudhelm.deployment_plans
    ADD CONSTRAINT fk_deployment_plans_delivery_id_project_deliveries FOREIGN KEY (delivery_id) REFERENCES cloudhelm.project_deliveries(delivery_id);

CREATE INDEX ix_deployment_plans_project_page
    ON cloudhelm.deployment_plans (project_id, created_at, plan_id);

CREATE INDEX ix_deployment_plans_binding_page
    ON cloudhelm.deployment_plans (project_id, binding_id, created_at, plan_id);

CREATE INDEX ix_deployment_plans_project_config_revision
    ON cloudhelm.deployment_plans (project_id, config_revision_id, created_at DESC);

CREATE INDEX ix_deployment_plans_project_release_binding
    ON cloudhelm.deployment_plans (project_id, release_id, binding_id, created_at DESC);

CREATE UNIQUE INDEX uq_deployment_approvals_operation_id
    ON cloudhelm.deployment_approvals (operation_id);

CREATE INDEX ix_deployment_approvals_delivery
    ON cloudhelm.deployment_approvals (project_id, delivery_id)
    WHERE delivery_id IS NOT NULL;

CREATE INDEX ix_environment_bindings_installation
    ON cloudhelm.environment_bindings (installation_id, project_id, target_id);

CREATE INDEX ix_event_log_project_aggregate_created
    ON cloudhelm.event_log (project_id, aggregate_kind, aggregate_id, created_at);

CREATE INDEX ix_event_log_project_type_created
    ON cloudhelm.event_log (project_id, event_type, created_at);

CREATE INDEX ix_event_log_project_correlation
    ON cloudhelm.event_log (project_id, correlation_id)
    WHERE correlation_id IS NOT NULL;

CREATE INDEX ix_outbox_dispatched_at
    ON cloudhelm.outbox (dispatched_at)
    WHERE dispatched_at IS NOT NULL;

CREATE INDEX ix_sync_dispatch_events_dispatched_at
    ON cloudhelm.sync_dispatch_events (dispatched_at);

CREATE INDEX ix_commands_project_resource_created
    ON cloudhelm.commands (project_id, resource_kind, resource_id, created_at);

CREATE INDEX ix_commands_project_release_schema
    ON cloudhelm.commands (project_id, release_id, request_schema_revision, created_at DESC)
    WHERE release_id IS NOT NULL;

CREATE INDEX ix_delivery_remote_samples_created_at
    ON cloudhelm.delivery_remote_samples (created_at);

CREATE INDEX ix_delivery_remote_results_operation_step
    ON cloudhelm.delivery_remote_results (operation_id, step_id);

CREATE INDEX ix_agent_run_stream_chunks_created_at
    ON cloudhelm.agent_run_stream_chunks (created_at);

CREATE INDEX ix_tasks_project_page
    ON cloudhelm.tasks (project_id, created_at, task_id)
    WHERE deleted_at IS NULL;

CREATE INDEX ix_releases_project_page
    ON cloudhelm.releases (project_id, created_at, release_id);

CREATE INDEX ix_incidents_project_page
    ON cloudhelm.incidents (project_id, updated_at, incident_id);

CREATE TABLE cloudhelm.interface_change_proposals (
    proposal_id VARCHAR(128) NOT NULL,
    task_id VARCHAR(160) NOT NULL,
    declaration_id VARCHAR(160) NOT NULL,
    proposer_work_item_id VARCHAR(160) NOT NULL,
    proposer_session_id VARCHAR(160) NOT NULL,
    proposer_run_id VARCHAR(160) NOT NULL,
    proposer_key VARCHAR(64) NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    base_plan_revision INTEGER NOT NULL,
    base_contract_revision INTEGER NOT NULL,
    control_revision INTEGER NOT NULL,
    input_validity_revision INTEGER NOT NULL,
    proposal_json JSONB NOT NULL,
    state VARCHAR(32) DEFAULT 'open' NOT NULL,
    coordinator_run_id VARCHAR(160),
    decision_json JSONB,
    applied_command_id VARCHAR(160),
    decided_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_interface_change_proposals PRIMARY KEY (proposal_id),
    CONSTRAINT uq_interface_change_proposals_idempotency UNIQUE (task_id, proposer_work_item_id, idempotency_key),
    CONSTRAINT ck_interface_change_proposals_proposal_bounded CHECK (octet_length(proposal_json::text) <= 32768),
    CONSTRAINT ck_interface_change_proposals_state CHECK (state IN ('open', 'reviewing', 'approved', 'rejected', 'escalated', 'superseded')),
    CONSTRAINT ck_interface_change_proposals_decision_bounded CHECK (decision_json IS NULL OR octet_length(decision_json::text) <= 32768),
    CONSTRAINT fk_interface_change_proposals_task_id_tasks FOREIGN KEY(task_id) REFERENCES cloudhelm.tasks (task_id),
    CONSTRAINT fk_interface_change_proposals_declaration_id_task_declarations FOREIGN KEY(declaration_id) REFERENCES cloudhelm.task_declarations (declaration_id),
    CONSTRAINT fk_interface_change_proposals_proposer_work_item_id_work_items FOREIGN KEY(proposer_work_item_id) REFERENCES cloudhelm.work_items (work_item_id),
    CONSTRAINT fk_interface_change_proposals_proposer_session FOREIGN KEY(proposer_session_id) REFERENCES cloudhelm.agent_sessions (session_id),
    CONSTRAINT fk_interface_change_proposals_proposer_run_id_agent_runs FOREIGN KEY(proposer_run_id) REFERENCES cloudhelm.agent_runs (run_id),
    CONSTRAINT fk_interface_change_proposals_coordinator_run_id_agent_runs FOREIGN KEY(coordinator_run_id) REFERENCES cloudhelm.agent_runs (run_id),
    CONSTRAINT fk_interface_change_proposals_applied_command_id_commands FOREIGN KEY(applied_command_id) REFERENCES cloudhelm.commands (command_id) DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX ix_interface_change_proposals_task_state
    ON cloudhelm.interface_change_proposals (task_id, state, created_at);

CREATE INDEX ix_interface_change_proposals_task_created
    ON cloudhelm.interface_change_proposals (task_id, created_at);

CREATE TABLE cloudhelm.interface_change_notices (
    notice_id VARCHAR(128) NOT NULL,
    proposal_id VARCHAR(128) NOT NULL,
    task_id VARCHAR(160) NOT NULL,
    recipient_work_item_id VARCHAR(160) NOT NULL,
    recipient_key VARCHAR(64) NOT NULL,
    effect VARCHAR(32) NOT NULL,
    summary_json JSONB NOT NULL,
    state VARCHAR(32) DEFAULT 'pending' NOT NULL,
    delivered_run_id VARCHAR(160),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_interface_change_notices PRIMARY KEY (notice_id),
    CONSTRAINT uq_interface_change_notices_proposal_recipient UNIQUE (proposal_id, recipient_work_item_id),
    CONSTRAINT ck_interface_change_notices_effect CHECK (effect IN ('modify', 'recheck', 'unchanged')),
    CONSTRAINT ck_interface_change_notices_summary_bounded CHECK (octet_length(summary_json::text) <= 8192),
    CONSTRAINT ck_interface_change_notices_state CHECK (state IN ('pending', 'delivered', 'acknowledged')),
    CONSTRAINT fk_interface_change_notices_proposal FOREIGN KEY(proposal_id) REFERENCES cloudhelm.interface_change_proposals (proposal_id),
    CONSTRAINT fk_interface_change_notices_task_id_tasks FOREIGN KEY(task_id) REFERENCES cloudhelm.tasks (task_id),
    CONSTRAINT fk_interface_change_notices_recipient_work_item_id_work_items FOREIGN KEY(recipient_work_item_id) REFERENCES cloudhelm.work_items (work_item_id),
    CONSTRAINT fk_interface_change_notices_delivered_run_id_agent_runs FOREIGN KEY(delivered_run_id) REFERENCES cloudhelm.agent_runs (run_id)
);

CREATE INDEX ix_interface_change_notices_recipient_state
    ON cloudhelm.interface_change_notices (task_id, recipient_work_item_id, state, created_at);
