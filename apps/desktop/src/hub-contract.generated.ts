// 由 apps/desktop/scripts/generate-hub-contract.mjs 根据 packages/contracts/openapi/hub.json 自动生成，请勿手工修改。

export const HUB_API_SCHEMA_REVISION = "hub-api-r44" as const;

export type AcceptVerificationRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "report_id": string;
};

export type AcceptWorkItemResultRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "work_item_id": string;
  "expected_work_item_revision": number;
  "expected_candidate_id": string;
  "report_id"?: string | null;
  "build_operation_id"?: string | null;
  "merge_attempt_id"?: string | null;
  "candidate_only"?: boolean;
  "input_set_ref": EngineeringRef;
};

export type ActionsCommandResult = {
  "operation_id": string;
  "project_id": string;
  "action": "link" | "dispatch";
  "target": ActionsTarget;
  "correlation_id": string | null;
  "run_id": number | null;
  "result": ActionsResult | null;
  "created_at": string;
  "updated_at": string;
  "revision": number;
  "api_version": string;
  "dispatch_limit": number;
  "dispatch_timeout_seconds": number;
  "lookup_timeout_seconds": number;
  "command_id": string;
};

export type ActionsOperation = {
  "operation_id": string;
  "project_id": string;
  "action": "link" | "dispatch";
  "target": ActionsTarget;
  "correlation_id": string | null;
  "run_id": number | null;
  "result": ActionsResult | null;
  "created_at": string;
  "updated_at": string;
  "revision": number;
  "api_version": string;
  "dispatch_limit": number;
  "dispatch_timeout_seconds": number;
  "lookup_timeout_seconds": number;
};

export type ActionsOverview = {
  "target": ActionsTarget | null;
  "reason": "ready" | "not_configured" | "invalid_configuration" | "source_mismatch";
  "can_dispatch": boolean;
  "operations": Array<ActionsOperation>;
};

export type ActionsRequest = Record<string, never>;

export type ActionsResult = {
  "state": "matched" | "unverified" | "rejected" | "manual_review";
  "reason": "matched" | "read_credential" | "dispatch_credential" | "tag_unavailable" | "tag_mismatch" | "ref_unavailable" | "ref_mismatch" | "dispatch_refused" | "lookup_failed" | "lookup_limit" | "multiple_runs" | "missing_run" | "run_unavailable" | "run_mismatch";
  "run_id": number | null;
  "status": "queued" | "in_progress" | "completed" | "waiting" | "requested" | "pending" | null;
  "conclusion": "action_required" | "cancelled" | "failure" | "neutral" | "skipped" | "stale" | "success" | "timed_out" | "startup_failure" | null;
};

export type ActionsTarget = {
  "repository": string;
  "workflow_id": number;
  "commit": string;
  "api_base_url": string;
  "ref": string | null;
  "correlation_input": string | null;
  "title_prefix": string | null;
  "inputs": Record<string, string>;
};

export type AdoptDeployment = {
  "expected_source_ref": EngineeringRef;
  "decision": "record_source" | "create_work_item";
  "selected_paths"?: Array<string>;
  "development"?: ProjectDevelopment | null;
};

export type AdvanceMergeRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "attempt_id": string;
  "action": "merge" | "retry" | "withdraw" | "reconcile";
  "verification_report_id"?: string | null;
  "build_operation_id"?: string | null;
};

export type AgentSessionCumulativeUsage = {
  "request_count": number;
  "known_usage_request_count": number;
  "unknown_usage_request_count": number;
  "input_tokens": number;
  "cached_input_tokens": number;
  "cache_write_tokens": number;
  "output_tokens": number;
  "total_tokens": number;
};

export type AgentSessionInputView = {
  "input_id": string;
  "session_id": string;
  "sender_kind": "human" | "agent" | "system";
  "sender_id": string;
  "mode": "steer" | "queue";
  "interrupt_streaming": boolean;
  "content": string;
  "model_override": SessionModelOverride | null;
  "state": "pending" | "injected" | "consumed" | "cancelled";
  "consumed_by_run_id": string | null;
  "created_at": string;
  "updated_at": string;
  "consumed_at": string | null;
};

export type AgentSessionMessageResult = {
  "command_id": string;
  "task_id": string;
  "session_id": string;
  "input_id": string | null;
  "code": string;
  "state": "queued" | "injected" | "updated" | "cancelled" | "started" | "rejected";
  "run_id": string | null;
  "input": AgentSessionInputView | null;
};

export type AgentSessionMetrics = {
  "live": boolean | null;
  "context_tokens": number | null;
  "context_window_tokens": number | null;
  "context_usage_ratio": number | null;
  "input_tokens": number | null;
  "cached_input_tokens": number | null;
  "cache_write_tokens": number | null;
  "output_tokens": number | null;
  "ttft_ms": number | null;
  "generation_ms": number | null;
  "output_tps": number | null;
  "session_usage": AgentSessionCumulativeUsage | null;
};

export type AgentSessionTimelinePage = {
  "session_id": string;
  "task_id": string;
  "items": Array<AgentSessionTurnItem>;
  "pending_inputs": Array<AgentSessionInputView>;
  "next_cursor": number | null;
  "has_more": boolean;
  "prev_cursor": number | null;
  "has_older": boolean;
  "latest_turn_seq": number;
  "stream_cursor": number;
};

export type AgentSessionTurnItem = {
  "session_id": string;
  "turn_seq": number;
  "run_id": string | null;
  "kind": "user_message" | "steer_message" | "thinking" | "assistant_text" | "tool_call" | "subagent_event" | "system_notice" | "status_card";
  "input_id": string | null;
  "tool_call_id": string | null;
  "child_session_id": string | null;
  "payload": Record<string, JsonValue>;
  "created_at": string;
};

export type AgentToolIoView = {
  "session_id": string;
  "run_id": string;
  "tool_call_id": string;
  "tool_name": string;
  "action": string;
  "display_kind": "diff" | "terminal" | "code" | "search" | "subagent" | "json";
  "arguments": Record<string, JsonValue>;
  "output": JsonValue | null;
  "ok": boolean | null;
  "duration_ms": number | null;
  "truncated": boolean;
  "created_at": string;
  "finished_at": string | null;
};

export type AllocationIdentity = {
  "reservation_id": string;
  "operation_id": string;
  "resource_group_id": string;
  "resource_group_digest": string;
  "host_resource_pool_id": string;
  "executor_instance_id": string;
  "hub_incarnation": string;
  "resource_generation": number;
  "cpu_period_us": number;
  "conflict_keys": Array<string>;
};

export type AnalysisDetail = {
  "analysis_id": string;
  "run_id": string;
  "binding_id": string | null;
  "result_id": string | null;
  "source_ref": EngineeringRef;
  "app_directory": string;
  "reason": string;
  "created_at": string;
  "state": string;
  "cancel_requested_at": string | null;
  "run": ReadonlyAgentRunDetail;
  "handoff": VerifiedDeploymentHandoff | null;
  "adoption": DeploymentAdoption | null;
  "budget": TaskBudget;
};

export type AnalysisList = {
  "items": Array<AnalysisSummary>;
  "sources": Array<EngineeringRef>;
};

export type AnalysisStarted = {
  "analysis_id": string;
  "run_id": string;
  "binding_id": string | null;
  "result_id": string | null;
};

export type AnalysisSummary = {
  "analysis_id": string;
  "run_id": string;
  "binding_id": string | null;
  "result_id": string | null;
  "source_ref": EngineeringRef;
  "app_directory": string;
  "reason": string;
  "created_at": string;
  "state": string;
  "cancel_requested_at": string | null;
};

export type AnalyzeDeployment = {
  "source_ref": EngineeringRef;
  "max_output_tokens"?: number | null;
  "binding_id"?: string | null;
  "result_id"?: string | null;
  "app_directory"?: string;
  "reason": string;
  "budget": TaskBudget;
  "model_config_id"?: string | null;
  "model_name"?: string | null;
};

export type ApiErrorResponse = {
  "code": string;
  "message"?: string | null;
  "hint"?: string | null;
  "blocking_object_ids"?: Array<string>;
};

export type ApproveBackupRequest = {
  "backup_id"?: string | null;
  "plan_digest"?: string | null;
};

export type ApproveDeploymentPlanRequest = {
  "plan_digest": string;
  "delivery_id"?: string | null;
  "expires_at"?: string | null;
};

export type ApproveEmergencyHandback = {
  "recovery_result_digest": string;
  "resource_scope": Array<string>;
  "recheck_id"?: string | null;
};

export type ApproveRestoreRequest = {
  "expected_sha256": string;
  "plan_digest"?: string | null;
};

export type ArtifactDeliveryRoute = {
  "role": string;
  "storage_id": string;
  "archive_digest": string;
  "platform": "linux/amd64" | "linux/arm64";
  "location_id": string;
  "mode": "node_local" | "hub_pull";
  "archive_store_id": string | null;
  "runner_id": string | null;
};

export type AttachDevelopmentPreviewRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "prepare_operation_id": string;
};

export type AvailableTester = {
  "user_id": string;
  "display_name": string;
};

export type BackupArtifactEntry = {
  "kind": "database_dump" | "volume_archive";
  "name": string;
  "size_bytes": number;
  "sha256": string;
};

export type BackupListView = {
  "items": Array<BackupOperationView>;
  "can_manage": boolean;
  "can_approve": boolean;
};

export type BackupOperationView = {
  "backup_id": string;
  "project_id": string;
  "binding_id": string;
  "environment_id": string;
  "operation_id": string;
  "release_id": string | null;
  "config_revision_id": string | null;
  "database_revision": string | null;
  "status": "pending" | "approved" | "issued" | "running" | "succeeded" | "failed" | "unknown" | "not_started" | "expired" | "invalidated" | "deleted";
  "plan_digest": string | null;
  "grant_id": string | null;
  "preauthorization_revision": number | null;
  "database_service": string | null;
  "volumes": Array<string>;
  "start_before": string | null;
  "note": string | null;
  "size_bytes": number | null;
  "sha256_digest": string | null;
  "encrypted": boolean;
  "entries": Array<BackupArtifactEntry>;
  "reason_code": string | null;
  "created_by": string;
  "approved_by": string | null;
  "created_at": string;
  "completed_at": string | null;
};

export type BuildArtifactRecord = {
  "role": string;
  "storage_id": string;
  "content_ref": EngineeringRef;
  "archive_digest": string;
  "archive_bytes": number;
  "platform": "linux/amd64" | "linux/arm64";
  "manifest_digest": string;
  "config_digest": string;
  "image_id": string;
};

export type BuildCommandResult = {
  "command_id": string;
  "project_id": string;
  "source_kind": "source_revision" | "candidate";
  "source_revision_id": string | null;
  "repository_id": string | null;
  "task_id": string | null;
  "version": number | null;
  "control_revision": number | null;
  "input_validity_revision": number | null;
  "outcome": "accepted" | "rejected";
  "code": string;
  "build_run_id": string | null;
  "operation_id": string | null;
  "request_digest": string | null;
  "build_input_digest": string | null;
  "variant_digest": string | null;
};

export type BuildContentRegistration = {
  "operation_id": string;
  "build_input_digest": string;
  "archive_store_id": string | null;
  "artifacts": Array<BuildArtifactRecord>;
  "observed_at": string;
  "applicable": boolean;
};

export type BuildDefinition = {
  "schema_revision": "build-definition-r6";
  "recipes": Array<BuildFileInput>;
  "locks": Array<BuildFileInput>;
  "toolchain_refs": Array<EngineeringRef>;
  "base_image_refs": Array<EngineeringRef>;
  "platform": "linux/amd64" | "linux/arm64";
  "network_mode": "online_cached" | "strict_offline";
  "build_args": Record<string, string>;
  "descriptor": BuildFileInput;
  "compose": BuildFileInput;
  "runtime_contract_ref": EngineeringRef;
  "config_schema": BuildFileInput | null;
  "migrations": Array<BuildFileInput>;
  "migration_config": ProjectMigrationConfig | null;
  "backup": ProjectBackupConfig | null;
  "context_files": Array<BuildFileInput>;
  "compose_source": string;
  "entry_service": string | null;
  "services": Record<string, ProjectServiceSpec>;
  "preview": ProjectPreviewConfig;
  "acceptance": ProjectAcceptanceConfig;
  "migration_chain": Array<MigrationRevision> | null;
  "acceptance_assets_ref": EngineeringRef | null;
  "parameter_set_ref": EngineeringRef | null;
  "output_roles": Array<string>;
};

export type BuildExecutionArtifact = {
  "role": string;
  "storage_id": string;
  "manifest_digest": string;
  "config_digest": string;
  "loaded_image_id": string;
  "docker_identity_kind": "oci_config" | "oci_manifest";
  "platform": "linux/amd64" | "linux/arm64";
};

export type BuildExecutionObservation = {
  "observation_id": string;
  "operation_id": string;
  "request_digest": string;
  "build_input_digest": string;
  "executor_instance_id": string;
  "executor_generation": number;
  "previous_observation_id": string | null;
  "closure": "closed_unstarted" | "ended_reconciled" | "safely_stopped" | "running" | "unknown";
  "exit_code": number | null;
  "artifacts": Array<BuildExecutionArtifact>;
  "method_ref": EngineeringRef;
  "observed_at": string;
};

export type BuildFileInput = {
  "origin": "candidate" | "source_revision" | "controlled_recipe";
  "path": string;
  "digest": string;
};

export type BuildFixedInputs = {
  "source_kind": "source_revision" | "candidate";
  "source": BuildSourceSpec;
  "definition": BuildDefinition;
  "build_args": Record<string, string>;
  "variant_digest": string;
  "task_context": BuildTaskContext | null;
};

export type BuildListView = {
  "items": Array<BuildView>;
};

export type BuildObservationRegistration = {
  "observation": BuildExecutionObservation;
  "applicable": boolean;
};

export type BuildRunRecord = {
  "build_run_id": string;
  "operation_id": string;
  "command_id": string;
  "project_id": string;
  "source_kind": "source_revision" | "candidate";
  "source": BuildSourceSpec;
  "variant_digest": string;
  "task_context": BuildTaskContext | null;
  "request_digest": string;
  "fixed_inputs": BuildFixedInputs;
  "build_input_digest": string;
  "accepted_at": string;
};

export type BuildSourceSpec = {
  "source_kind": "source_revision" | "candidate";
  "repository_id": string;
  "source_revision_id": string;
  "commit_sha": string;
  "subdirectory": string;
  "tree_id": string | null;
  "file_manifest_digest": string;
};

export type BuildTaskContext = {
  "task_id": string;
  "candidate": CandidateSnapshot;
  "expected_task_version": number;
  "accepted_task_version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "source_input_set_ref": EngineeringRef;
  "source_input_set": InputSet;
  "input_set": InputSet;
};

export type BuildView = {
  "record": BuildRunRecord;
  "state": "accepted" | "running" | "failed" | "succeeded" | "unknown";
  "content_verified": boolean;
  "content": BuildContentRegistration | null;
  "execution": BuildObservationRegistration | null;
};

export type CancelDeploymentRequest = {
  "plan_digest": string;
  "expected_control_revision": number;
};

export type CancellationIntent = {
  "command_id": string;
  "cancel_requested_at": string;
  "cancel_requested_by": Principal;
  "cancel_reason": string;
  "control_revision": number;
};

export type CancelTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "cancel_reason": string;
};

export type CandidateConfiguration = {
  "commit": string;
  "compose_path": string;
  "inputs": Array<ComposeRuntimeInput>;
  "config_manifest": Array<ServiceConfigRequirement>;
};

export type CandidateEvidenceLink = {
  "scope": "source_snapshot" | "build_execution" | "artifact_content";
  "evidence_ref": EngineeringRef;
  "subject_ref": EngineeringRef;
};

export type CandidateFreezeReceipt = {
  "schema_revision": "workspace-candidate-r1";
  "operation_id": string;
  "request_digest": string;
  "snapshot": CandidateSnapshot;
  "materialization_operation_id": string;
  "runtime_scope_id": string;
  "writer_scope_digest": string;
  "file_count": number;
  "total_bytes": number;
  "observed_at": string;
};

export type CandidateFreezeSpec = {
  "binding": WorkspaceBinding;
  "materialization_operation_id": string;
  "candidate_id": string;
  "expected_manifest_digest": string;
  "runtime_scope_id": string;
};

export type CandidateSnapshot = {
  "binding": WorkspaceBinding;
  "source_revision_id": string;
  "candidate_kind": "workspace_candidate" | "integration_candidate";
  "candidate_id": string;
  "candidate_commit": string;
  "parent_commit": string;
  "freeze_operation_id": string;
  "storage_id": string;
  "manifest_digest": string;
};

export type ChangePasswordRequest = {
  "current_password": string;
  "new_password": string;
};

export type ChangePasswordResult = {
  "user_id": string;
  "password_updated_at": string;
};

export type CheckDeploymentPlanRequest = {
  "plan_digest": string;
};

export type CheckStatus = {
  "run": ProductCheck | null;
};

export type CloseDeploymentRequest = {
  "plan_digest": string;
  "receipt_digest": string;
};

export type CommandEnvelope = {
  "protocol_revision": "decisions-r1";
  "digest_profile": "cloudhelm-jcs-sha256-r1";
  "request_schema_revision": string;
  "caller": Principal;
  "scope": ResourceScope;
  "target": ResourceScope;
  "action": "resource.read" | "project.manage" | "task.command" | "task.cancel" | "workspace.write" | "candidate.submit" | "review.submit" | "human_test.enter" | "human_test.pass" | "human_test.request_changes" | "human_test.skip" | "deployment.approve" | "operation.request" | "operation.query" | "operation.stop" | "operation.reconcile" | "fact.archive" | "step.execute" | "emergency.execute" | "emergency.handover" | "incident.respond" | "incident.request" | "incident.approve" | "maintenance.request" | "maintenance.approve" | "actions.dispatch";
  "expected_resource_revision": number;
  "references": Array<EngineeringRef>;
  "command_id": string;
  "idempotency_key": string;
  "request_digest": string;
};

export type CompleteTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type CompletionBasis = {
  "requirement_ref": EngineeringRef;
  "acceptance_assets_ref": EngineeringRef;
  "final_candidate_ref": EngineeringRef;
  "integrated_source_ref": EngineeringRef;
  "input_set_ref": EngineeringRef;
  "input_validity_revision": number;
  "required_check_ids": Array<string>;
  "required_evidence_refs": Array<EngineeringRef>;
  "human_test": HumanTestCompletionFact;
  "workflow_mode": "full" | "code_only";
  "completion_stage": "integrated" | "merged_code_only" | "candidate_only";
};

export type ComposeBuildSpec = {
  "service": string;
  "context": string;
  "dockerfile": string;
  "target": string | null;
  "args": Record<string, string>;
};

export type ComposeConfigMount = {
  "source": string;
  "target": string;
  "mode": "0400" | "0440" | "0444";
  "read_only": true;
};

export type ComposeConfigObject = {
  "content_digest": string;
  "size_bytes": number;
  "content_utf8": string;
};

export type ComposeDependsOn = {
  "condition": "service_started" | "service_healthy" | "service_completed_successfully";
};

export type ComposeDeploymentPlan = {
  "schema_revision": "compose-deployment-r1";
  "contract": "cloudhelm.compose-r3";
  "parser_revision": "compose-parser-r3";
  "plan_id": string;
  "plan_digest": string;
  "release_id": string;
  "release_digest": string;
  "config_revision_id": string;
  "config_digest": string;
  "services": Record<string, ComposeService>;
  "networks": Record<string, ComposeNetwork>;
  "volumes": Record<string, ComposeVolume>;
  "configs": Record<string, ComposeConfigObject> | null;
  "secret_file_mounts": Record<string, Array<ComposeSecretFileMount>>;
  "config_file_mounts": Record<string, Array<ComposeEnvConfigFileMount>>;
  "workloads": Record<string, ComposeWorkloadSpec>;
};

export type ComposeEnvConfigFileMount = {
  "slot": string;
  "file_version_id": string;
  "content_sha256": string;
  "target": string;
  "mode": "0400" | "0440" | "0444";
};

export type ComposeEnvConfigFileSlot = {
  "services": Array<string>;
  "target": string;
  "mode": "0400" | "0440" | "0444";
  "required": boolean;
  "source_name": string | null;
  "purpose": string | null;
  "declaration_location": string | null;
  "service_locations": Record<string, string> | null;
};

export type ComposeEnvironmentConfig = {
  "config_revision_id": string;
  "parameters": Record<string, string>;
  "secret_refs": Record<string, string>;
  "config_files": Record<string, EnvironmentConfigFileRef>;
};

export type ComposeHealthcheck = {
  "test": Array<string>;
  "interval": string | null;
  "timeout": string | null;
  "retries": number | null;
  "start_period": string | null;
  "disable": boolean;
};

export type ComposeLogging = {
  "driver": "json-file";
  "max_size": string;
  "max_file": number;
};

export type ComposeNetwork = {
  "driver": "bridge";
  "egress": "restricted" | "allowed";
  "internal": boolean;
};

export type ComposeParameterSlot = {
  "services": Array<string>;
  "target": string;
  "kind": "enum" | "string" | "integer" | "boolean" | "url";
  "allowed_values": Array<string> | null;
  "pattern": string | null;
  "min_length": number | null;
  "max_length": number | null;
  "min_value": number | null;
  "max_value": number | null;
  "allowed_schemes": Array<"http" | "https"> | null;
  "default": string | null;
  "default_source": "declared" | "compose_interpolation" | "none";
  "purpose": string | null;
  "declaration_location": string | null;
};

export type ComposePort = {
  "host_ip": "127.0.0.1";
  "published": number;
  "target": number;
  "protocol": "tcp";
};

export type ComposeReleaseSpec = {
  "schema_revision": "compose-release-r1";
  "contract": "cloudhelm.compose-r3";
  "parser_revision": "compose-parser-r3";
  "release_id": string;
  "release_digest": string;
  "project_name": string;
  "source_digest": string;
  "services": Record<string, ComposeService>;
  "networks": Record<string, ComposeNetwork>;
  "volumes": Record<string, ComposeVolume>;
  "configs": Record<string, ComposeConfigObject> | null;
  "parameter_contract": Record<string, ComposeParameterSlot>;
  "secret_reference_contract": Record<string, ComposeSecretSlot>;
  "config_file_contract": Record<string, ComposeEnvConfigFileSlot>;
  "workloads": Record<string, ComposeWorkloadSpec>;
  "build_targets": Array<ComposeBuildSpec>;
};

export type ComposeRuntimeInput = {
  "name": string;
  "services": Array<string>;
  "kind": "parameter" | "secret_env" | "secret_file" | "config_file";
  "target": string;
  "required": boolean;
  "parameter_type": "enum" | "string" | "integer" | "boolean" | "url" | null;
  "mode": string | null;
};

export type ComposeSecretFileMount = {
  "slot": string;
  "secret_ref": string;
  "target": string;
  "mode": "0400" | "0440";
};

export type ComposeSecretSlot = {
  "services": Array<string>;
  "kind": "env" | "file";
  "target": string;
  "mode": "0400" | "0440";
  "source_name": string | null;
  "purpose": string | null;
  "declaration_location": string | null;
  "service_locations": Record<string, string> | null;
};

export type ComposeService = {
  "image": string;
  "environment": Record<string, string>;
  "networks": Array<string>;
  "volumes": Array<ComposeVolumeMount>;
  "ports": Array<ComposePort>;
  "expose": Array<number> | null;
  "command": Array<string> | null;
  "restart": "no" | "always" | "on-failure" | "unless-stopped";
  "healthcheck": ComposeHealthcheck | null;
  "depends_on": Record<string, ComposeDependsOn> | null;
  "read_only": boolean | null;
  "tmpfs": Array<ComposeTmpfsMount> | null;
  "mem_limit_bytes": number | null;
  "cpus_millicores": number | null;
  "pids_limit": number | null;
  "shm_size_bytes": number | null;
  "user": string | null;
  "working_dir": string | null;
  "entrypoint": Array<string> | null;
  "dns_opt": Array<string> | null;
  "extra_hosts": Array<string> | null;
  "labels": Record<string, string> | null;
  "init": boolean | null;
  "ulimits": Record<string, ComposeUlimit> | null;
  "stop_grace_period": string | null;
  "stop_signal": "SIGTERM" | "SIGINT" | "SIGQUIT" | "SIGHUP" | "SIGUSR1" | "SIGUSR2" | null;
  "configs": Array<ComposeConfigMount> | null;
  "logging": ComposeLogging | null;
};

export type ComposeTmpfsMount = {
  "target": string;
  "size_bytes": number;
  "mode": string | null;
};

export type ComposeUlimit = {
  "soft": number;
  "hard": number;
};

export type ComposeVolume = {
  "driver": "local";
};

export type ComposeVolumeMount = {
  "type": "volume";
  "source": string;
  "target": string;
  "read_only": boolean;
};

export type ComposeWorkloadSpec = {
  "kind": "http" | "worker" | "queue" | "database" | "init";
  "readiness_command": Array<string> | null;
  "heartbeat_file": string | null;
  "heartbeat_max_age_seconds": number;
  "drain_command": Array<string> | null;
  "drain_timeout_seconds": number;
  "handover_mode": "stop_before_start";
  "fail_on_drain_timeout": boolean;
};

export type CompositionSource = {
  "key": string;
  "work_item_id": string;
  "workspace_id": string;
  "owner_session_id": string | null;
  "plan_revision": number;
  "contract_revision": number;
  "candidate_id": string;
  "candidate_commit": string;
  "writable_globs": Array<string>;
};

export type CompositionView = {
  "operation_id": string;
  "command_id": string;
  "project_id": string;
  "task_id": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "contract_revision": number;
  "base_commit": string;
  "work_item_id": string;
  "workspace_id": string;
  "sources": Array<CompositionSource>;
  "state": "queued" | "ready" | "blocked";
  "code": string;
  "candidate_id": string | null;
  "candidate_commit": string | null;
  "file_owners": Record<string, string>;
  "conflict_path": string | null;
  "conflict_owners": Array<string>;
};

export type ConfigHint = {
  "source": "env_file" | "env_template";
  "path": string;
  "services": Array<string>;
  "keys": Array<string>;
  "line_numbers": Record<string, number>;
  "message": string;
};

export type CreateBackupRequest = {
  "note"?: string | null;
  "include_volumes"?: boolean;
  "include_database"?: boolean;
};

export type CreateDeploymentPlanRequest = {
  "release_id": string;
  "delivery_id"?: string | null;
  "registry_sources"?: Array<RegistryImageSource>;
  "allow_database_restart"?: boolean;
  "recovery_of"?: string | null;
  "rollback_skip_migrations"?: boolean;
  "rollback_source_deployment_id"?: string | null;
  "rollback_risk_summary"?: string | null;
  "config_revision_id": string;
  "expected_environment_revision": number;
  "expected_state_digest": string;
  "start_before": string;
};

export type CreateDeploymentReworkRequest = {
  "reason"?: string | null;
};

export type CreateEnvironmentConfigFileRequest = {
  "slot_name": string;
  "content_utf8": string;
};

export type CreateEnvironmentConfigRequest = {
  "release_id": string;
  "expected_config_revision": number;
  "configuration": ComposeEnvironmentConfig;
  "resources": ResourceVector;
  "delivery_id"?: string | null;
  "clear_config_files"?: Array<string>;
};

export type CreateEnvironmentRequest = {
  "environment_id": string;
  "target_id": string;
  "installation_id": string;
};

export type CreateEnvironmentSecretRequest = {
  "name": string;
  "kind": "env" | "file";
  "value"?: string | null;
  "content_base64"?: string | null;
  "filename"?: string | null;
};

export type CreateGitCredentialRequest = {
  "kind": "https_basic" | "ssh_key";
  "label": string;
  "username"?: string | null;
  "token"?: string | null;
  "private_key_pem"?: string | null;
  "known_hosts"?: string | null;
};

export type CreateModelSecretRequest = {
  "config_id": string;
  "api_key": string;
};

export type CreateNotificationChannelRequest = {
  "name": string;
  "channel_type": "webhook" | "slack" | "feishu" | "dingtalk" | "wecom" | "email_smtp";
  "target_url"?: string | null;
  "allow_private_network"?: boolean;
  "auth_header_name"?: string | null;
  "signing_mode"?: "none" | "hmac_sha256" | "feishu_v2" | "dingtalk_v2";
  "smtp_host"?: string | null;
  "smtp_port"?: number | null;
  "smtp_username"?: string | null;
  "smtp_from"?: string | null;
  "smtp_to"?: Array<string>;
  "smtp_use_tls"?: boolean;
  "secret"?: string | null;
  "timeout_seconds"?: number;
  "max_retries"?: number;
  "enabled"?: boolean;
};

export type CreateProjectApiRequest = {
  "project_id": string;
  "name": string;
  "grant_owner_developer"?: boolean;
  "automation"?: ProjectAutomationSettings | null;
};

export type CreateProjectTask = {
  "title"?: string | null;
  "goal": string;
  "budget": TaskBudget;
  "resource_policy": "project-development";
  "human_test": "required" | "disabled";
  "skip_allowed"?: boolean;
  "workflow"?: TaskWorkflowPolicy;
  "expected_project_revision": number;
  "source_ref": EngineeringRef;
  "follow_latest"?: boolean;
  "writable_globs"?: Array<string>;
  "target_branch"?: string | null;
};

export type CreateRegistryCredentialRequest = {
  "name": string;
  "registry_host": string;
  "auth_kind"?: "basic" | "bearer";
  "username"?: string | null;
  "secret": string;
};

export type CreateReleaseRequest = {
  "validation_operation_id": string;
  "delivery_id"?: string | null;
};

export type CreateRestoreRequest = {
  "expected_sha256": string;
  "expected_environment_revision": number;
  "acknowledge_downtime"?: boolean;
  "note"?: string | null;
  "incident_id"?: string | null;
};

export type CreateRollbackPlanRequest = {
  "target_deployment_id"?: string | null;
  "target_release_id"?: string | null;
  "config_revision_id"?: string | null;
  "parameters"?: Record<string, JsonValue> | null;
  "secret_refs"?: Record<string, string> | null;
  "config_files"?: Record<string, string | EnvironmentConfigFileRef> | null;
  "clear_config_files"?: Array<string>;
  "resources"?: ResourceVector | null;
  "acknowledge_migration_risk"?: boolean;
  "reason"?: string | null;
  "start_before"?: string | null;
  "incident_id"?: string | null;
};

export type CreateTaskRequest = {
  "expected_project_revision": number;
  "declaration": TaskDeclaration;
};

export type CreateWorkspaceRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "kind"?: "create";
  "goal"?: string | null;
};

export type CurrentIdentity = {
  "schema_revision": "identity-r1";
  "user_id": string;
  "display_name": string;
  "username": string | null;
  "session_id": string;
  "expires_at": string;
  "access_expires_at": string;
};

export type CustomModelPricing = {
  "basis": "custom" | "official_snapshot" | "free" | "unpriced";
  "currency": "USD" | "CNY";
  "token_unit": number;
  "short": ModelRateTier | null;
  "long_context_threshold_tokens": number | null;
  "long": ModelRateTier | null;
  "missing_cache_policy": "strict" | "flat_input_rate";
  "service_tier_multipliers": Record<string, string>;
};

export type CustomModelSpec = {
  "model_id": string;
  "display_name": string | null;
  "context_window_tokens": number;
  "max_output_tokens": number;
  "response_model_match": "exact" | "prefix" | "any";
  "default_reasoning_effort": "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "default_service_tier": string | null;
  "pricing": CustomModelPricing;
};

export type DeleteAgentSessionRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "expected_session_version": number;
};

export type DeleteAgentSessionResult = {
  "command_id": string;
  "task_id": string;
  "session_id": string;
  "code": string;
  "state": "deleted" | "rejected";
};

export type DeleteBackupRequest = {
  "reason"?: string | null;
};

export type DeleteModelConfigRequest = {
  "expected_revision"?: number | null;
};

export type DeleteSessionMessageRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type DeleteTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type DeliveryActionHint = {
  "action": "pause_task" | "resume_task" | "cancel_task" | "cancel_deployment" | "approve_plan" | "fill_config" | "submit_human_test" | "open_handoff" | "inspect_operation" | "open_incident";
  "label": string;
  "target_id": string;
  "binding_id": string | null;
  "release_id": string | null;
  "allowed": boolean;
  "reason_code": string | null;
};

export type DeliveryCommandResult = {
  "command_id": string;
  "project_id": string;
  "outcome": "created" | "approved" | "closed" | "rejected";
  "code": string;
  "object_id": string | null;
  "digest": string | null;
  "operation_id": string | null;
};

export type DeliveryDeployment = {
  "binding_id": string;
  "environment_id": string | null;
  "todo_id": string | null;
  "plan_id": string | null;
  "operation_id": string | null;
  "state": "approval_pending" | "awaiting_remote_agent" | "execution_registered" | "needs_reconciliation" | "failed_known" | "partially_applied" | "succeeded" | "closeout_pending" | "closed_retained" | "cancel_requested" | "stopped" | "config_needed" | "rejected" | null;
  "last_completed_at": string | null;
  "reason_code": string | null;
  "resume_by": string | null;
  "monitoring_status": "disabled" | "pending_first_sample" | "passed" | "failed" | "gap" | null;
  "monitoring_reason": string | null;
  "required_probes": number;
  "passed_probes": number;
};

export type DeliveryObject = {
  "object_id": string;
  "digest": string;
  "value": ReleaseManifest | EnvironmentBinding | EnvironmentConfigRevision | DeploymentPlan | DeploymentApproval | DeploymentCloseout;
};

export type DeliveryPage = {
  "items": Array<DeliverySummaryItem>;
  "next_cursor": string | null;
  "total_count": number;
};

export type DeliveryPolicy = {
  "target_branch": string | null;
  "default_resources": ResourceVector | null;
  "acceptance": "project" | "required";
  "release": "manual" | "after_acceptance" | "after_push";
  "auto_deploy": boolean;
  "monitoring": "disabled" | "environment";
  "incident_actions": Array<"investigate" | "restart" | "rollback" | "repair">;
  "auto_close_resolved_incidents": boolean;
};

export type DeliveryProgress = {
  "project_id": string;
  "delivery_id": string;
  "origin": "requirement" | "adoption" | "deployment_rework" | "incident_repair" | "source_revision" | "release";
  "source_id": string;
  "source_revision_id": string | null;
  "source_commit": string;
  "target_branch": string;
  "project_revision": number;
  "policy": DeliveryPolicy;
  "workflow": TaskWorkflowPolicy | null;
  "workflow_stages": Array<"start" | "develop" | "verify" | "merge" | "release" | "deploy">;
  "binding_ids": Array<string>;
  "parent_delivery_id": string | null;
  "incident_id": string | null;
  "source_deployment_id": string | null;
  "human_test_session_id": string | null;
  "source_push_operation_id": string | null;
  "task_id": string | null;
  "task_state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled" | null;
  "completion_report_id": string | null;
  "merge_entry_id": string | null;
  "merge_state": "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn" | null;
  "build_operation_id": string | null;
  "build_step": DeliveryStep | null;
  "configuration": CandidateConfiguration | null;
  "final_check": DeliveryStep | null;
  "release_check": DeliveryStep | null;
  "release_id": string | null;
  "release_valid": boolean | null;
  "release_invalid_reasons": Array<string>;
  "deployments": Array<DeliveryDeployment>;
  "related": Array<DeliveryRelation>;
  "actions": Array<DeliveryActionHint>;
  "last_completed": DeliveryStep | null;
  "current": DeliveryStep | null;
  "final_result": DeliveryStep | null;
};

export type DeliveryRelation = {
  "binding_id": string;
  "release_id": string;
  "plan_id": string | null;
  "incident_id": string | null;
  "incident_state": string | null;
  "remediation_status": string | null;
  "restart_operation_id": string | null;
  "rollback_plan_id": string | null;
  "repair_task_id": string | null;
  "repair_delivery_id": string | null;
};

export type DeliveryStep = {
  "kind": "task" | "agent_run" | "autopilot" | "merge" | "git_push" | "build" | "final_check" | "release_check" | "release" | "deployment_plan" | "deployment" | "monitoring";
  "object_id": string;
  "state": string;
  "action": string | null;
  "reason_code": string | null;
  "resume_by": string | null;
};

export type DeliverySummaryItem = {
  "delivery_id": string;
  "project_id": string;
  "origin": "requirement" | "adoption" | "deployment_rework" | "incident_repair" | "source_revision" | "release";
  "source_revision_id": string | null;
  "source_commit": string;
  "target_branch": string;
  "task_id": string | null;
  "release_id": string | null;
  "incident_id": string | null;
  "parent_delivery_id": string | null;
  "binding_ids": Array<string>;
  "current_kind": string | null;
  "current_state": string | null;
  "reason_code": string | null;
  "workflow": TaskWorkflowPolicy | null;
  "workflow_stages": Array<"start" | "develop" | "verify" | "merge" | "release" | "deploy">;
  "created_at": string;
};

export type DependencyImpactRequest = {
  "producer_ref": EngineeringRef;
  "change_ref": EngineeringRef;
  "reason": string;
};

export type DependencyImpactResult = {
  "command_id": string;
  "report_ids": Array<string>;
  "task_ids": Array<string>;
  "total_reports": number;
  "total_tasks": number;
  "truncated": boolean;
  "producer_ref": EngineeringRef;
  "change_ref": EngineeringRef;
  "reason": string;
};

export type DeploymentAdoption = {
  "adoption_id": string;
  "analysis_id": string;
  "decision": "record_source" | "create_work_item";
  "selected_paths": Array<string>;
  "task_id": string | null;
  "work_item_id": string | null;
};

export type DeploymentApproval = {
  "approval_id": string;
  "delivery_id": string | null;
  "preauthorization_revision": number | null;
  "preauthorization_command_id": string | null;
  "preauthorization_summary": PreauthorizationSummary | null;
  "plan_id": string;
  "plan_digest": string;
  "binding_id": string;
  "config_revision_id": string;
  "approver_user_id": string;
  "authorization_revision": number;
  "policy_revision": number;
  "approved_at": string;
  "expires_at": string;
  "operation_id": string;
};

export type DeploymentApprovalView = {
  "approval_id": string;
  "delivery_id": string | null;
  "preauthorization_revision": number | null;
  "preauthorization_command_id": string | null;
  "preauthorization_summary": PreauthorizationSummary | null;
  "plan_id": string;
  "plan_digest": string;
  "binding_id": string;
  "config_revision_id": string;
  "approver_user_id": string;
  "authorization_revision": number;
  "policy_revision": number;
  "approved_at": string;
  "expires_at": string;
  "operation_id": string;
  "approver_display_name": string | null;
};

export type DeploymentCancellation = {
  "command_id": string;
  "operation_id": string;
  "plan_digest": string;
  "control_revision": number;
  "status": "cancel_requested" | "stopped";
  "code": string;
};

export type DeploymentCheck = {
  "kind": "https" | "archive" | "resources" | "configuration" | "callback" | "plan";
  "code": string;
  "passed": boolean;
  "detail": string;
  "role": string | null;
};

export type DeploymentCloseout = {
  "operation_id": string;
  "plan_id": string;
  "plan_digest": string;
  "binding_id": string;
  "target_id": string;
  "installation_id": string;
  "receipt_digest": string;
  "retained_resources": ResourceVector;
  "environment_revision": number;
  "closed_by_user_id": string;
  "closed_at": string;
  "status": "closed_retained";
};

export type DeploymentEvidence = {
  "path": string;
  "start_line": number;
  "end_line": number;
};

export type DeploymentFinding = {
  "description": string;
  "evidence": Array<DeploymentEvidence>;
};

export type DeploymentIssue = {
  "source": "project" | "compose" | "runner" | "remote";
  "path": string;
  "field": string;
  "code": string;
  "message": string;
};

export type DeploymentMonitoringObservationView = {
  "operation_id": string;
  "binding_id": string;
  "delivery_id": string | null;
  "plan_id": string;
  "release_id": string;
  "status": "pending_first_sample" | "passed" | "failed" | "gap";
  "reason_code": string | null;
  "required_probe_keys": Array<string>;
  "passed_probe_keys": Array<string>;
  "failed_probe_key": string | null;
  "confirmed_at": string;
  "passed_at": string | null;
};

export type DeploymentOption = {
  "choice": string;
  "impact": string;
};

export type DeploymentPlan = {
  "schema_revision": "deployment-plan-r1";
  "plan_id": string;
  "project_id": string;
  "release_id": string;
  "manifest_digest": string;
  "variant_digest": string;
  "binding": EnvironmentBinding;
  "executor_instance": string;
  "generation": number;
  "platform": "linux/amd64" | "linux/arm64";
  "docker_identity_kind": "oci_config" | "oci_manifest";
  "expected_state": EnvironmentState;
  "expected_state_digest": string;
  "configuration": EnvironmentConfigRevision;
  "normalized_spec": ComposeDeploymentPlan;
  "steps": Array<PlanStep>;
  "step_inputs": Record<string, Record<string, unknown>>;
  "registry_sources": Array<RegistryImageSource>;
  "artifact_routes": Array<ArtifactDeliveryRoute>;
  "allow_database_restart": boolean;
  "start_before": string;
  "max_runtime_seconds": number;
  "health_window_seconds": 30;
  "policy_revision": number;
  "authorization_revision": number;
  "required_approval_action": "deployment.approve";
  "new_steps_require_online_permit": true;
  "on_disconnect": "wait_and_reconcile";
  "compensation": "stop_and_reconcile" | "approved_compensation";
  "recovery_of": string | null;
  "rollback_skip_migrations": boolean;
  "rollback_source_deployment_id": string | null;
  "rollback_risk_summary": string | null;
};

export type DeploymentPlanPage = {
  "items": Array<DeploymentPlanSummary>;
  "next_cursor": string | null;
  "total_count": number;
};

export type DeploymentPlanSummary = {
  "plan_id": string;
  "object_id": string;
  "digest": string;
  "binding_id": string;
  "environment_id": string | null;
  "target_id": string | null;
  "release_id": string;
  "delivery_id": string | null;
  "config_revision_id": string;
  "operation_id": string | null;
  "status": "approval_pending" | "awaiting_remote_agent" | "execution_registered" | "needs_reconciliation" | "failed_known" | "partially_applied" | "succeeded" | "closeout_pending" | "closed_retained";
  "cancellation_status": "cancel_requested" | "stopped" | null;
  "approved": boolean;
  "approval_source": "manual" | "preauthorization" | null;
  "preauthorization_revision": number | null;
  "reason_code": string | null;
  "task_title": string | null;
  "created_at": string;
};

export type DeploymentPreflight = {
  "plan_id": string;
  "operation_id": string;
  "plan_digest": string;
  "checked_at": string;
  "status": "ready_for_remote_handoff";
  "grants_start_permission": false;
};

export type DeploymentQuestion = {
  "question": string;
  "options": Array<DeploymentOption>;
};

export type DeploymentReadiness = {
  "plan_id": string;
  "plan_digest": string;
  "checked_at": string;
  "ready": boolean;
  "checks": Array<DeploymentCheck>;
};

export type DeploymentRequiredInput = {
  "name": string;
  "purpose": string;
  "provider": string;
  "sensitive": boolean;
  "impact": string;
};

export type DeploymentRequirements = {
  "application_dirs": Array<string>;
  "deployment_files": Array<string>;
  "dependency_files": Array<string>;
  "descriptor_status": "missing" | "invalid" | "restricted" | "valid";
  "compose_path": string | null;
  "selection": "descriptor" | "candidate" | "manual" | "draft" | "none";
  "preview": ProjectPreviewConfig | null;
  "acceptance": ProjectAcceptanceConfig | null;
  "suggested_descriptor": Record<string, unknown> | null;
  "issues": Array<DeploymentIssue>;
  "project_id": string;
  "operation_id": string;
  "commit": string;
  "registered_commits": Array<string>;
  "manifest_digest": string;
  "source_revision_id": string | null;
  "compose_digest": string | null;
  "services": Array<DeploymentService>;
  "config_manifest": Array<ServiceConfigRequirement>;
  "build_args": Array<ServiceConfigRequirement>;
  "config_hints": Array<ConfigHint>;
};

export type DeploymentRequirementsRequest = {
  "commit"?: string | null;
  "compose_path"?: string | null;
  "compose_draft"?: string | null;
};

export type DeploymentReworkResult = {
  "command_id": string;
  "plan_id": string;
  "binding_id": string;
  "release_id": string;
  "category": "environment_config" | "node_or_capacity" | "repository_code";
  "task_id": string | null;
  "todo_id": string | null;
  "approval_operation_id": string | null;
  "failed_step": string | null;
  "recommended_action": string;
  "already_exists": boolean;
  "trigger": "manual" | "auto";
  "reason_codes": Array<string>;
  "summary": string;
};

export type DeploymentService = {
  "name": string;
  "image_source": "build" | "image" | "missing";
  "depends_on": Array<string>;
  "ports": Array<string>;
};

export type DeploymentStepProgress = {
  "step_id": string;
  "status": "not_started" | "permit_issued" | "running" | "succeeded" | "failed_known" | "unknown";
  "observed_at": string | null;
  "reason_code": string | null;
};

export type DeploymentView = {
  "plan": DeliveryObject;
  "delivery_id": string | null;
  "node_runner_id": string | null;
  "archive_store_id": string | null;
  "observed_state": EnvironmentState | null;
  "observed_at": string | null;
  "observed_state_digest": string | null;
  "recovery_release_ids": Array<string>;
  "approval": DeploymentApprovalView | null;
  "operation_id": string | null;
  "status": "approval_pending" | "awaiting_remote_agent" | "execution_registered" | "needs_reconciliation" | "failed_known" | "partially_applied" | "succeeded" | "closeout_pending" | "closed_retained";
  "control_revision": number | null;
  "cancellation_status": "cancel_requested" | "stopped" | null;
  "environment_revision": number;
  "execution_revision": number | null;
  "observed_environment_revision": number | null;
  "observation_status": "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
  "step_progress": Array<DeploymentStepProgress>;
  "closeout_receipt": RemoteCloseoutReceipt | null;
  "closeout_receipt_digest": string | null;
  "latest_readiness": DeploymentReadiness | null;
};

export type DevelopmentStorageRef = {
  "schema_revision": "development-storage-ref-r1";
  "storage_id": string;
  "instance_revision": string;
  "purpose": "git" | "workspace" | "candidate" | "cache" | "archive" | "fixture";
};

export type DiagnosisReport = {
  "generated_at": string;
  "release_id": string | null;
  "evidence": Array<string>;
  "inferences": Array<string>;
  "unknowns": Array<string>;
  "suggestions": Array<string>;
  "recommendation": "inspect_entry" | "request_restart" | "request_rollback" | "request_repair" | "inspect";
};

export type DisposeWorkspaceDevelopmentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_environment_revision": number;
  "action"?: "dispose";
};

export type DriftDifference = {
  "service": string;
  "field": string;
  "expected": string | null;
  "actual": string | null;
};

export type DriftRecord = {
  "drift_id": string;
  "binding_id": string;
  "observation_id": string;
  "observed_at": string;
  "kind": "planned" | "partial" | "unexpected" | "matched";
  "differences": Array<DriftDifference>;
};

export type EffectiveModelSelection = {
  "config_id": string;
  "revision": number;
  "scope_kind": "global" | "project";
  "project_id": string | null;
  "model_name": string;
  "reason": "project_explicit_default" | "project_latest_enabled" | "global_explicit_default" | "global_latest_enabled";
};

export type EmergencyBudget = {
  "amount": string;
  "currency": "USD" | "CNY";
  "task_id": string;
  "expires_at": string;
  "reason": string;
  "budget_id": string;
  "incident_id": string;
  "command_id": string;
  "requested_by": string;
  "created_at": string;
  "status": "pending" | "approved" | "rejected" | "expired";
  "decision_command_id": string | null;
  "decided_by": string | null;
  "decided_at": string | null;
  "effective_budget_cost": string;
  "remaining_budget": string;
  "unknown_request_count": number;
  "unknown_reserved_cost": string;
  "known_calculated_cost": string | null;
  "known_billed_cost": string | null;
};

export type EmergencyBudgetDecision = {
  "decision": "approved" | "rejected";
};

export type EmergencyBudgetList = {
  "items": Array<EmergencyBudget>;
  "can_request": boolean;
  "can_approve": boolean;
};

export type EmergencyBudgetRequest = {
  "amount": string;
  "currency": "USD" | "CNY";
  "task_id": string;
  "expires_at": string;
  "reason": string;
};

export type EmergencyDecision = {
  "maintenance_id": string;
  "recovery_result_digest": string;
  "resource_scope": Array<string>;
  "expected_generation": number;
  "current_hub_incarnation": string;
  "hub_confirmation_ref": EngineeringRef;
  "reconciliation_ref": EngineeringRef;
  "unknown_conflicts": number;
  "environment_revision": number;
};

export type EmergencyMaintenanceList = {
  "items": Array<EmergencyMaintenanceView>;
};

export type EmergencyMaintenanceView = {
  "maintenance_id": string;
  "recheck_id": string | null;
  "status": "needs_reconciliation" | "awaiting_hub" | "awaiting_local" | "handed_back";
  "recovery_result_digest": string;
  "report": EmergencyReport;
  "decision": EmergencyDecision | null;
  "receipt": EmergencyReceipt | null;
};

export type EmergencyPriority = {
  "task_id": string;
  "reason": string;
  "minutes": number;
  "incident_id": string;
  "command_id": string;
  "approved_by": string;
  "approved_at": string;
  "expires_at": string;
  "permission_revision": number;
};

export type EmergencyReceipt = {
  "handback": MaintenanceHandback;
  "environment_revision": number;
  "unlocked_at": string;
};

export type EmergencyReport = {
  "gate": MaintenanceGate;
  "target_id": string;
  "generation": number;
  "original_plan_digest": string;
  "original_status": "stopped" | "succeeded";
  "closed_grant_ids": Array<string>;
  "plan": RecoveryPlan;
  "plan_digest": string;
  "outcome": "succeeded" | "failed_known" | "unknown";
  "state": EnvironmentState;
  "observed_at": string;
};

export type EngineeringRef = {
  "kind": "task" | "session" | "run" | "operation" | "operation_result" | "wait_condition" | "context" | "input_set" | "history" | "messages" | "deferred_results" | "tool_request" | "delivery" | "requirement" | "contract" | "source" | "build" | "artifact" | "environment" | "environment_config" | "parameter_set" | "resource_binding" | "secret_version" | "evidence" | "acceptance_assets" | "method" | "candidate" | "release" | "deployment_plan" | "deployment_spec" | "policy" | "descriptor" | "compose" | "runtime" | "config_schema" | "migration" | "approval" | "variant";
  "object_id": string;
  "revision": string;
  "authority": string | null;
  "digest": string | null;
  "digest_algorithm": "sha256" | null;
};

export type EnqueueMergeRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "candidate_id": string;
};

export type EnvironmentAuthorization = {
  "project_id": string;
  "binding_id": string;
  "revision": number;
  "command_id": string | null;
  "scope": EnvironmentScope | null;
  "updated_by": string | null;
  "updated_at": string | null;
};

export type EnvironmentBinding = {
  "binding_id": string;
  "project_id": string;
  "environment_id": string;
  "target_id": string;
  "installation_id": string;
  "namespace": string;
};

export type EnvironmentConfigFileListView = {
  "items": Array<EnvironmentConfigFileView>;
};

export type EnvironmentConfigFileRef = {
  "file_version_id": string;
  "content_sha256": string;
};

export type EnvironmentConfigFileView = {
  "file_version_id": string;
  "project_id": string;
  "binding_id": string;
  "slot_name": string;
  "version": number;
  "content_sha256": string;
  "size_bytes": number;
  "content_utf8": string;
  "created_by": string;
  "created_at": string;
  "adopted_services": Array<string>;
  "live_services": Array<string>;
};

export type EnvironmentConfigPreview = {
  "project_id": string;
  "binding_id": string;
  "environment_id": string;
  "release_id": string;
  "delivery_id": string | null;
  "live_release_id": string | null;
  "live_config_revision_id": string | null;
  "adopted_config_revision_id": string | null;
  "expected_config_revision": number;
  "compatible": boolean;
  "missing_resources": boolean;
  "items": Array<ServiceConfigPreviewItem>;
  "missing_parameters": Array<MissingParameterSlot>;
  "missing_secret_slots": Array<MissingSecretSlot>;
  "missing_config_files": Array<MissingConfigFileSlot>;
  "resources": ResourceVector | null;
  "available_capacity": ResourceVector | null;
  "recommended_resources": ResourceVector | null;
  "minimum_resources": ResourceVector | null;
  "todo_id": string | null;
};

export type EnvironmentConfigRevision = {
  "schema_revision": "environment-config-r1";
  "binding_id": string;
  "revision": number;
  "configuration": ComposeEnvironmentConfig;
  "secret_digests": Record<string, string>;
  "parameter_contract_digest": string;
  "resources": ResourceVector;
};

export type EnvironmentListView = {
  "items": Array<EnvironmentView>;
};

export type EnvironmentRuntimeState = {
  "version_status": "uninitialized" | "confirmed" | "mixed" | "unknown";
  "effective_plan_id": string | null;
  "effective_operation_id": string | null;
  "effective_release_id": string | null;
  "effective_config_revision_id": string | null;
  "confirmed_plan_id": string | null;
  "confirmed_operation_id": string | null;
  "confirmed_release_id": string | null;
  "confirmed_config_revision_id": string | null;
  "confirmed_delivery_id": string | null;
  "confirmed_at": string | null;
  "confirmed_state_source": "none" | "deployment" | "emergency_handback";
  "adopted_config_revision": number;
  "adopted_config_revision_id": string | null;
  "active_operation_id": string | null;
  "active_delivery_id": string | null;
  "target_plan_id": string | null;
  "target_release_id": string | null;
  "target_config_revision_id": string | null;
  "observation_id": string | null;
  "observed_at": string | null;
  "executor_instance": string | null;
  "generation": number | null;
  "observation_status": "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
  "observation_issues": Array<string>;
  "previous_executor_observation": PreviousExecutorObservation | null;
  "can_mutate_from_live_source": boolean;
  "database_revision": string | null;
  "services": Record<string, ServiceRuntimeOrigin>;
};

export type EnvironmentScope = {
  "source_id": string;
  "target_branch": string;
  "actions": Array<"deploy" | "restart" | "rollback" | "repair" | "backup">;
  "configuration_plan_id": string | null;
  "resources": ResourceVector;
  "migration": "none" | "alembic";
  "expires_at": string;
};

export type EnvironmentSecretListView = {
  "items": Array<EnvironmentSecretView>;
};

export type EnvironmentSecretView = {
  "secret_version_id": string;
  "project_id": string;
  "binding_id": string;
  "name": string;
  "version": number;
  "secret_ref": string;
  "kind": "env" | "file";
  "content_sha256": string;
  "size_bytes": number;
  "filename": string | null;
  "created_by": string;
  "created_at": string;
  "revoked_at": string | null;
  "adopted_services": Array<string>;
  "live_services": Array<string>;
};

export type EnvironmentState = {
  "environment_revision": number;
  "release_id": string | null;
  "config_revision_id": string | null;
  "services": Record<string, ObservedService>;
  "database_revision": string | null;
  "unregistered_resources": Array<string>;
};

export type EnvironmentView = {
  "object_id": string;
  "digest": string;
  "value": EnvironmentBinding;
  "resources": ResourceVector | null;
  "available_capacity": ResourceVector | null;
  "environment_revision": number;
  "config_revision": number;
  "active_operation_id": string | null;
  "active_delivery_id": string | null;
  "confirmed_delivery_id": string | null;
  "observation": TargetObservation | null;
  "observation_state_digest": string | null;
  "observation_status": "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
  "reported_recently": boolean;
  "probe_coverage": ProbeCoverage;
  "runtime": EnvironmentRuntimeState | null;
  "monitoring_observation": DeploymentMonitoringObservationView | null;
};

export type EvidenceApplicability = {
  "evidence_ref": EngineeringRef;
  "consumer_ref": EngineeringRef;
  "input_set_ref": EngineeringRef;
  "input_validity_revision": number;
  "status": "valid" | "needs_review" | "superseded";
  "rule_id": string;
  "rule_version": string;
  "reason_code": string;
};

export type EvidenceEvent = {
  "at": string;
  "event_id": string;
  "event_type": string;
};

export type EvidenceLine = {
  "at": string;
  "stream": "stdout" | "stderr" | "tty";
  "level": "DEBUG" | "INFO" | "WARN" | "ERROR" | "FATAL" | "OTHER";
  "message": string;
};

export type EvidenceMetric = {
  "at": string;
  "period_seconds": 60 | 300;
  "source": string;
  "samples": number;
  "state": "running" | "stopped" | "completed" | null;
  "cpu_millicores": number | null;
  "memory_bytes": number | null;
  "duration_ms": number | null;
  "failures": number;
  "gap": boolean;
};

export type EvidenceRecord = {
  "evidence_id": string;
  "subject_ref": EngineeringRef;
  "input_set_ref": EngineeringRef;
  "method_ref": EngineeringRef;
  "environment_ref": EngineeringRef;
  "result": "passed" | "failed" | "unknown" | "not_run";
  "observed_at": string;
  "support_scope": Array<string>;
};

export type EvidenceWindow = {
  "binding_id": string;
  "service": string;
  "since": string;
  "until": string;
  "truncated": boolean;
  "log_gap": boolean;
  "logs": Array<EvidenceLine>;
  "events": Array<EvidenceEvent>;
  "metrics": Array<EvidenceMetric>;
};

export type FetchGitSourceRequest = {
  "expected_project_revision": number;
  "git_ref"?: string;
  "target_branch"?: string | null;
  "repository_url"?: string | null;
  "credential_id"?: string | null;
};

export type FileContentView = {
  "path": string;
  "size_bytes": number;
  "sha256": string | null;
  "mime_type": string;
  "preview_kind": "text" | "markdown" | "image" | "binary" | "sensitive" | "too_large";
  "content_utf8": string | null;
  "truncated": boolean;
  "line_count": number | null;
  "is_editable": boolean;
  "ref": string;
  "commit": string | null;
  "workspace_revision": number | null;
  "write_generation": number | null;
};

export type FileTreeEntry = {
  "name": string;
  "path": string;
  "kind": "file" | "directory" | "symlink";
  "size_bytes": number | null;
  "mode": string | null;
  "is_sensitive": boolean;
  "change_status": "added" | "modified" | "deleted" | "unmodified" | null;
};

export type FileTreeView = {
  "root_path": string;
  "ref": string;
  "commit": string | null;
  "entries": Array<FileTreeEntry>;
  "truncated": boolean;
};

export type FileUploadResult = {
  "uploaded_paths": Array<string>;
  "skipped_paths": Array<string>;
  "total_bytes": number;
  "commit": string | null;
  "source_revision_id": string | null;
  "source_id": string | null;
  "workspace_revision": number | null;
};

export type FinalCheckRequest = {
  "expected_version": number;
  "entry_id": string;
  "attempt_id": string;
};

export type FixCandidateCommandResult = {
  "command_id": string;
  "project_id": string;
  "task_id": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "outcome": "fixed" | "rejected";
  "code": string;
  "candidate_id": string | null;
};

export type FixCandidateRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "build_operation_id": string;
  "environment_ref": EngineeringRef;
};

export type FixedCandidateRecord = {
  "schema_revision": "fixed-candidate-r1";
  "candidate_id": string;
  "command_id": string;
  "project_id": string;
  "task_id": string;
  "task_version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "source_input_set_ref": EngineeringRef;
  "build_operation_id": string;
  "input_set": InputSet;
  "environment_ref": EngineeringRef;
  "evidence": Array<CandidateEvidenceLink>;
  "created_at": string;
};

export type FixedCandidateView = {
  "record": FixedCandidateRecord;
  "applicability": Array<EvidenceApplicability>;
};

export type GitCredentialListView = {
  "items": Array<GitCredentialView>;
};

export type GitCredentialView = {
  "credential_id": string;
  "project_id": string;
  "kind": "https_basic" | "ssh_key";
  "label": string;
  "key_hint": string;
  "status": "active" | "revoked";
  "created_by": string;
  "created_at": string;
  "revoked_at": string | null;
};

export type GitPushConfigView = {
  "command_id": string | null;
  "project_id": string;
  "repository_id": string;
  "project_revision": number;
  "auto_push_on_merge": boolean;
  "repository_url": string | null;
  "remote_branch": string | null;
  "credential_id": string | null;
  "updated_at": string | null;
};

export type GitSourceRecord = {
  "schema_revision": "workspace-records-r1";
  "source": RegisteredGitSource;
  "source_digest": string;
  "registered_by_command_id": string;
  "authorization_decision_id": string;
  "registered_at": string;
};

export type GrantProjectRoleRequest = {
  "expected_project_revision": number;
  "expected_permission_revision": number;
  "user_id": string;
  "role": "developer" | "reviewer" | "tester" | "deployment_approver";
  "actions": Array<"resource.read" | "task.command" | "task.cancel" | "operation.query" | "operation.stop" | "operation.reconcile" | "fact.archive" | "workspace.write" | "candidate.submit" | "operation.request" | "deployment.approve" | "incident.respond" | "incident.request" | "incident.approve" | "maintenance.request" | "maintenance.approve" | "actions.dispatch" | "review.submit" | "human_test.enter" | "human_test.pass" | "human_test.request_changes" | "human_test.skip">;
};

export type HeavyOccupant = {
  "pool_id": string;
  "task_id": string | null;
  "operation_id": string | null;
  "state": string;
  "expires_at": string;
  "option": "request_stop" | "wait" | "reconcile";
};

export type HumanConclusionMetadata = {
  "record_kind": "human_conclusion";
  "session_id": string;
  "policy_ref": EngineeringRef;
  "input_set_ref": EngineeringRef;
  "conclusion": "passed" | "changes_requested" | "skipped";
  "concluded_by": Principal;
  "concluded_at_utc": string;
  "evidence_ref": EngineeringRef;
  "authorization_decision_id": string;
  "skip_reason": string | null;
};

export type HumanPolicyMetadata = {
  "record_kind": "human_policy";
  "is_completion_gate": boolean;
  "skip_allowed": boolean;
};

export type HumanTestCommandResult = {
  "command_id": string;
  "session": HumanTestSession;
};

export type HumanTestCompletionFact = {
  "policy_ref": EngineeringRef;
  "is_completion_gate": boolean;
  "policy_current": boolean;
  "skip_allowed": boolean;
  "session_id": string | null;
  "conclusion": "passed" | "changes_requested" | "skipped" | null;
  "concluded_by": Principal | null;
  "concluded_at_utc": string | null;
  "conclusion_evidence_ref": EngineeringRef | null;
  "authorized_human_conclusion": boolean;
  "applicable_to_final_input": boolean;
  "skip_reason": string | null;
};

export type HumanTestConclusionRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "expected_session_revision": number;
  "conclusion": "passed" | "changes_requested" | "skipped";
  "feedback"?: HumanTestFeedback | null;
  "skip_reason"?: string | null;
};

export type HumanTestFeedback = {
  "summary": string;
  "steps": string | null;
  "expected": string | null;
  "actual": string | null;
  "attachment_refs": Array<EngineeringRef>;
};

export type HumanTestOption = {
  "candidate_id": string;
  "label": string;
  "test_config_ref": EngineeringRef;
  "dataset_ref": EngineeringRef;
  "verification_mode": "live_preview" | "artifact_review";
  "preview_mode": "web_http" | "api_http" | "none";
  "entry_service": string | null;
  "health_path": string;
  "docs_path": string | null;
  "entries": Array<ProjectPreviewEntry>;
  "verification_report_ref": EngineeringRef | null;
  "build_operation_id": string | null;
  "artifact_refs": Array<EngineeringRef>;
};

export type HumanTestOptions = {
  "candidates": Array<HumanTestOption>;
  "tester_id": string | null;
  "available_testers": Array<AvailableTester>;
  "unavailable_reason": string | null;
  "skip_allowed": boolean;
};

export type HumanTestSession = {
  "schema_revision": "human-test-r1";
  "session_id": string;
  "command_id": string;
  "project_id": string;
  "task_id": string;
  "round_id": string;
  "revision": number;
  "task_version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "candidate_id": string;
  "candidate_ref": EngineeringRef;
  "verification_report_id": string | null;
  "verification_report_ref": EngineeringRef | null;
  "build_operation_id": string | null;
  "build_evidence_ref": EngineeringRef | null;
  "verification_mode": "live_preview" | "artifact_review";
  "passed_check_ids": Array<string>;
  "source_input_set_ref": EngineeringRef;
  "final_input_set_ref": EngineeringRef;
  "input_set": InputSet;
  "artifact_refs": Array<EngineeringRef>;
  "requirement_ref": EngineeringRef;
  "acceptance_assets_ref": EngineeringRef;
  "policy_ref": EngineeringRef;
  "policy": HumanPolicyMetadata;
  "test_config_ref": EngineeringRef;
  "dataset_ref": EngineeringRef;
  "tester": Principal;
  "tester_display_name": string | null;
  "environment_id": string | null;
  "environment_ref": EngineeringRef | null;
  "state": "preparing" | "awaiting_human" | "testing" | "completed" | "expired" | "cancelled";
  "preparation_reason": string | null;
  "wait_condition_id": string | null;
  "entry_authorization_decision_id": string;
  "access_authorization_decision_id": string | null;
  "created_at": string;
  "ready_at": string | null;
  "expires_at": string | null;
  "last_human_activity_at": string | null;
  "idle_warning_at": string | null;
  "renewed_at": string | null;
  "ended_at": string | null;
  "feedback": HumanTestFeedback | null;
  "conclusion": HumanConclusionMetadata | null;
  "concluded_by_display_name": string | null;
  "conclusion_ref": EngineeringRef | null;
};

export type HumanTestSessionGuard = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "expected_session_revision": number;
};

export type ImportGitSourceRequest = {
  "expected_project_revision": number;
  "source_kind"?: "git_url" | "empty_repo";
  "repository_url"?: string | null;
  "git_ref"?: string;
  "target_branch"?: string;
  "source_prefix"?: string;
  "credential_id"?: string | null;
};

export type InboxConfigNeeded = {
  "todo_id": string | null;
  "delivery_id": string | null;
  "binding_id": string;
  "environment_id": string;
  "target_id": string;
  "release_id": string;
  "source_revision_id": string | null;
  "task_id": string | null;
  "task_title": string | null;
  "missing_resources": boolean;
  "missing_parameters": Array<MissingParameterSlot>;
  "missing_secret_slots": Array<MissingSecretSlot>;
  "missing_config_files": Array<MissingConfigFileSlot>;
  "summary": string;
  "can_manage": boolean;
};

export type InboxHumanTest = {
  "task_id": string;
  "delivery_id": string | null;
  "title": string;
  "session_id": string | null;
  "session_state": "preparing" | "awaiting_human" | "testing" | null;
  "summary": string;
  "next_action": string;
  "can_conclude": boolean;
};

export type InboxIncidentAction = {
  "incident_id": string;
  "delivery_id": string | null;
  "binding_id": string;
  "environment_id": string;
  "severity": "critical" | "warning";
  "status": "investigating" | "observing" | "resolved";
  "impact": string;
  "opened_at": string;
  "owner_id": string | null;
  "release_id": string | null;
  "services": Array<string>;
  "affected_services": Array<string>;
  "diagnosis_recommendation": "inspect_entry" | "request_restart" | "request_rollback" | "request_repair" | "inspect" | null;
  "diagnosis_summary": string;
  "investigation_state": "queued" | "running" | "succeeded" | "failed" | "interrupted" | null;
  "agent_summary": string | null;
  "suggested_action": "request_restart" | "request_rollback" | "request_repair" | "close" | "inspect";
  "can_quick_restart": boolean;
  "can_quick_repair": boolean;
};

export type InboxPendingApproval = {
  "plan_id": string;
  "plan_digest": string;
  "binding_id": string;
  "environment_id": string;
  "target_id": string;
  "release_id": string;
  "current_release_id": string | null;
  "delivery_id": string | null;
  "source_revision_id": string | null;
  "task_id": string | null;
  "task_title": string | null;
  "task_goal_summary": string | null;
  "change_summary": string;
  "change_highlights": Array<string>;
  "changed_paths": Array<string>;
  "source_commit": string;
  "services": Array<string>;
  "has_database_migration": boolean;
  "from_database_revision": string | null;
  "target_database_revision": string | null;
  "start_before": string;
  "created_at": string;
  "readiness": DeploymentReadiness | null;
  "readiness_ready": boolean;
  "can_approve": boolean;
};

export type InboxPipelineItem = {
  "task_id": string;
  "delivery_id": string | null;
  "title": string;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "stage": "starting" | "planning" | "developing" | "awaiting_reply" | "composing" | "verifying" | "merging" | "completing" | "preparing_release" | "needs_attention" | "done";
  "step_index": number;
  "step_total": number;
  "workflow": TaskWorkflowPolicy;
  "workflow_stages": Array<"start" | "develop" | "verify" | "merge" | "release" | "deploy">;
  "progress_summary": string;
  "work_item_total": number;
  "work_item_done": number;
};

export type InboxTaskAttention = {
  "task_id": string;
  "delivery_id": string | null;
  "title": string;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_status": "valid" | "needs_review" | "superseded";
  "attention": TaskAttention;
};

export type InboxTruncation = {
  "tasks": boolean;
  "pending_approvals": boolean;
  "config_needed": boolean;
  "incident_actions": boolean;
  "human_tests": boolean;
};

export type Incident = {
  "incident_id": string;
  "project_id": string;
  "binding_id": string;
  "environment_id": string;
  "delivery_id": string | null;
  "group_key": string;
  "source": "internal_http" | "external_http" | "internal_tcp" | "external_tcp" | "drift" | "container";
  "reason": string;
  "severity": "critical" | "warning";
  "impact": string;
  "policy_id": string | null;
  "command_id": string | null;
  "affected_services": Array<string>;
  "status": "investigating" | "observing" | "resolved" | "closed";
  "opened_at": string;
  "updated_at": string;
  "first_failed_at": string;
  "last_observed_at": string | null;
  "trigger_sample": TriggerSampleRef | null;
  "live_source": IncidentLiveSource | null;
  "owner_id": string | null;
  "owner_display_name": string | null;
  "acknowledged_at": string | null;
  "acknowledged_by": string | null;
  "acknowledged_by_display_name": string | null;
  "has_business_probes": boolean;
  "required_probe_keys": Array<string>;
  "previous_id": string | null;
  "revision": number;
  "resolved_at": string | null;
  "closed_at": string | null;
  "drift_id": string | null;
  "confirmed_plan_id": string | null;
  "confirmed_operation_id": string | null;
  "confirmed_release_id": string | null;
  "confirmed_services": Array<string>;
};

export type IncidentAction = {
  "action": "claim" | "close" | "acknowledge" | "reconcile_notification";
  "notification_id"?: string | null;
  "resolution"?: "confirmed_delivered" | "mark_failed" | "retry_query" | null;
  "note"?: string | null;
};

export type IncidentActionResult = {
  "command_id": string;
  "incident_id": string;
  "action": "claim" | "close" | "acknowledge" | "reconcile_notification";
};

export type IncidentDetail = {
  "incident": Incident;
  "delivery_id": string | null;
  "repair_delivery_ids": Array<string>;
  "services": Array<string>;
  "probes": Array<ProbeEntry>;
  "policy": ProbePolicyRevision | null;
  "samples": Array<ObservedState>;
  "drift": DriftRecord | null;
  "recovery": Array<string>;
  "notifications": Array<NotificationView>;
  "deployment_id": string | null;
  "active_operation_id": string | null;
  "confirmed_plan_id": string | null;
  "confirmed_operation_id": string | null;
  "confirmed_release_id": string | null;
  "confirmed_services": Array<string>;
  "incident_live_source": IncidentLiveSource | null;
  "current_runtime": IncidentLiveSource | null;
  "has_business_probes": boolean;
  "recovery_note": string | null;
  "responses": Array<IncidentResponseItem>;
  "remediation": IncidentRemediationStateView | null;
};

export type IncidentLiveSource = {
  "version_status": "confirmed" | "mixed" | "unverified" | "not_deployed";
  "observation_id": string | null;
  "observed_at": string | null;
  "environment_revision": number | null;
  "confirmed_plan_id": string | null;
  "confirmed_operation_id": string | null;
  "confirmed_release_id": string | null;
  "confirmed_config_revision_id": string | null;
  "active_operation_id": string | null;
  "services": Array<IncidentServiceOrigin>;
  "unverified_services": Array<string>;
};

export type IncidentPage = {
  "items": Array<Incident>;
  "next_cursor": string | null;
  "total_count": number;
  "can_manage": boolean;
  "can_respond": boolean;
  "can_request": boolean;
  "can_approve": boolean;
  "channels_configured": boolean;
};

export type IncidentRemediationStateView = {
  "incident_id": string;
  "status": "active" | "waiting_action" | "waiting_observation" | "waiting_human" | "stopped" | "recovered";
  "investigate_count": number;
  "restart_count": number;
  "rollback_count": number;
  "repair_count": number;
  "rework_attempts_used": number;
  "rework_attempts_limit": number;
  "repair_budget_amount": string | null;
  "repair_budget_currency": "USD" | "CNY" | null;
  "repair_budget_spent": string;
  "stop_reason": string | null;
  "pending_todo_kind": string | null;
  "pending_target_id": string | null;
  "last_action_kind": "investigation" | "restart" | "rollback" | "restore" | "repair" | "backmerge" | null;
  "last_response_id": string | null;
  "updated_at": string;
};

export type IncidentRepair = {
  "command_id": string;
  "incident_id": string;
  "project_id": string;
  "task_id": string;
  "source": RepairSource;
  "maintenance_branch": string;
  "acceptance_criteria": string;
  "created_at": string;
  "response_id": string | null;
  "origin": "manual" | "automatic";
  "delivery_id": string | null;
  "created_by": string | null;
};

export type IncidentRepairList = {
  "incident_id": string;
  "items": Array<IncidentRepair>;
};

export type IncidentRepairProgress = {
  "incident_id": string;
  "status": "investigating" | "observing" | "resolved" | "closed";
  "resolved_at": string | null;
  "repair_task_id": string | null;
  "repair_state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled" | null;
  "maintenance_branch": string | null;
  "integrated_commit": string | null;
  "deployed_release_id": string | null;
  "deployment_id": string | null;
  "deployed_at": string | null;
  "backmerge_task_id": string | null;
  "backmerge_state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled" | null;
  "backmerge_queue_state": "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn" | null;
  "items": Array<RepairProgressItem>;
};

export type IncidentResponseItem = {
  "response_id": string;
  "incident_id": string;
  "project_id": string;
  "binding_id": string;
  "kind": "investigation" | "restart" | "rollback" | "restore" | "repair" | "backmerge";
  "origin": "manual" | "automatic";
  "target_kind": "agent_run" | "restart_operation" | "deployment_plan" | "restore_operation" | "task";
  "target_id": string;
  "observation_id": string | null;
  "observed_at": string | null;
  "environment_revision": number | null;
  "release_id": string | null;
  "target_services": Array<string>;
  "delivery_id": string | null;
  "created_by": string | null;
  "created_by_display_name": string | null;
  "command_id": string | null;
  "created_at": string;
  "live_status": string;
  "live_detail": string | null;
  "summary": string | null;
  "finished_at": string | null;
};

export type IncidentResponseList = {
  "incident_id": string;
  "items": Array<IncidentResponseItem>;
};

export type IncidentServiceOrigin = {
  "service": string;
  "status": "confirmed" | "drifted" | "unverified" | "missing";
  "origin_release_id": string | null;
  "origin_config_revision_id": string | null;
  "origin_plan_id": string | null;
  "origin_operation_id": string | null;
  "running_state": string | null;
};

export type InputSet = {
  "protocol_revision": "decisions-r1";
  "input_set_id": string;
  "canonicalization": "rfc8785-reference-set-r1";
  "references": Array<EngineeringRef>;
  "set_digest": string;
};

export type IntegrationAttempt = {
  "attempt_id": string;
  "entry_id": string;
  "project_id": string;
  "task_id": string;
  "base_commit": string;
  "candidate_commit": string;
  "state": "prepared" | "conflict";
  "snapshot": CandidateSnapshot | null;
  "changed_paths": Array<string>;
  "conflict_paths": Array<string>;
  "conflict_paths_truncated": boolean;
  "reason_code": string | null;
};

export type IntegrationReview = {
  "review_id": string;
  "entry_id": string;
  "attempt_id": string;
  "integrated_commit": string;
  "input_set_ref": EngineeringRef;
  "verification_report_id": string | null;
  "build_operation_id": string | null;
  "conclusion": "approved" | "changes_requested";
  "reason": string;
  "reviewed_by": Principal;
  "authorization_decision_id": string;
  "reviewed_at": string;
};

export type InvestigationRequest = {
  "budget": TaskBudget;
  "model_config_id"?: string | null;
  "model_name"?: string | null;
  "max_output_tokens"?: number | null;
};

export type InvestigationRunItem = {
  "response_id": string;
  "command_id": string;
  "origin": "manual" | "automatic";
  "run_id": string;
  "session_id": string | null;
  "release_id": string | null;
  "observation_id": string | null;
  "budget": TaskBudget;
  "created_by": string | null;
  "created_at": string;
  "run": ReadonlyAgentRunDetail | null;
  "run_state": "queued" | "running" | "succeeded" | "failed" | "interrupted" | null;
  "reason_code": string | null;
  "agent_summary": string | null;
  "agent_requested_action": "request_restart" | "request_rollback" | "request_repair" | null;
};

export type InvestigationStarted = {
  "incident_id": string;
  "run_id": string;
  "response_id": string | null;
};

export type InvestigationView = {
  "incident_id": string;
  "report": DiagnosisReport;
  "can_start": boolean;
  "budget": TaskBudget | null;
  "run": ReadonlyAgentRunDetail | null;
  "run_id": string | null;
  "run_state": "queued" | "running" | "succeeded" | "failed" | "interrupted" | null;
  "reason_code": string | null;
  "agent_summary": string | null;
  "agent_requested_action": "request_restart" | "request_rollback" | "request_repair" | null;
  "latest_response_id": string | null;
  "items": Array<InvestigationRunItem>;
};

export type IssuePairingCodeRequest = {
  "lifetime_seconds"?: number;
  "code_ttl_seconds"?: number;
};

export type JsonValue = unknown;

export type LinkActionsRun = {
  "run_id": number;
};

export type Liveness = {
  "status": "alive";
};

export type LoginResult = {
  "access_token": string;
  "access_expires_at": string;
  "refresh_token": string;
  "refresh_expires_at": string;
  "identity": CurrentIdentity;
};

export type LogoutResult = {
  "session_id": string;
  "revoked_at": string;
};

export type MaintenanceGate = {
  "maintenance_id": string;
  "installation_id": string;
  "executor_instance": string;
  "profile_id": string;
  "profile_revision": number;
  "local_admin_identity": string;
  "resource_scope": Array<string>;
  "original_operation_id": string;
  "recovery_operation_id": string | null;
  "normal_admission_closed": true;
};

export type MaintenanceHandback = {
  "maintenance_id": string;
  "recovery_result_digest": string;
  "resource_scope": Array<string>;
  "expected_generation": number;
  "current_hub_incarnation": string;
  "local_admin_confirmation_ref": EngineeringRef;
  "hub_confirmation_ref": EngineeringRef;
  "reconciliation_ref": EngineeringRef;
  "unknown_conflicts": number;
};

export type MaterializeWorkspaceRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "expected_workspace_revision": number;
  "expected_write_generation": number;
  "kind"?: "materialize";
};

export type MergeQueueEntry = {
  "entry_id": string;
  "command_id": string;
  "project_id": string;
  "task_id": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "source_input_set_ref": EngineeringRef;
  "source": RegisteredGitSource;
  "candidate": CandidateSnapshot;
  "state": "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn";
  "attempt_id": string;
  "acceptance_mode": "none" | "commands" | "http_checks";
  "review_id": string | null;
  "verification_report_id": string | null;
  "build_operation_id": string | null;
  "apply_command_id": string | null;
  "created_at": string;
};

export type MergeQueuePage = {
  "items": Array<MergeQueueEntry>;
  "next_cursor": number | null;
  "has_more": boolean;
  "total": number;
};

export type MergeQueueView = {
  "entry": MergeQueueEntry;
  "composition": CompositionView | null;
  "attempt": IntegrationAttempt | null;
  "review": IntegrationReview | null;
  "acceptance_mode": "none" | "commands" | "http_checks";
  "eligible_report_ids": Array<string>;
  "eligible_build_operation_ids": Array<string>;
  "queue_rank": number | null;
  "is_head": boolean;
};

export type MigrationRevision = {
  "path": string;
  "digest": string;
  "revision": string;
  "down_revision": string | null;
};

export type MissingConfigFileSlot = {
  "name": string;
  "services": Array<string>;
  "target": string;
  "mode": "0400" | "0440" | "0444";
  "available_file_version_ids": Array<string>;
  "reason": string;
};

export type MissingParameterSlot = {
  "name": string;
  "services": Array<string>;
  "kind": "enum" | "string" | "integer" | "boolean" | "url";
  "allowed_values": Array<string> | null;
  "pattern": string | null;
  "min_length": number | null;
  "max_length": number | null;
  "min_value": number | null;
  "max_value": number | null;
  "allowed_schemes": Array<"http" | "https"> | null;
  "reason": string;
};

export type MissingSecretSlot = {
  "name": string;
  "services": Array<string>;
  "kind": "env" | "file";
  "target": string;
  "available_secret_refs": Array<string>;
  "reason": string;
};

export type ModelConfigCatalogView = {
  "schema_revision": "model-config-r2";
  "project_id": string | null;
  "can_manage_global": boolean;
  "can_manage_project": boolean;
  "secret_store_ready": boolean;
  "project_configs": Array<ModelConfigView>;
  "global_configs": Array<ModelConfigView>;
  "effective_default": EffectiveModelSelection | null;
  "official_presets": Array<CustomModelSpec>;
};

export type ModelConfigCommandResult = {
  "command_id": string;
  "scope_kind": "global" | "project";
  "project_id": string | null;
  "code": string;
  "state": "committed" | "rejected";
  "config": ModelConfigView | null;
  "default_config_id": string | null;
};

export type ModelConfigTestResult = {
  "ok": boolean;
  "code": string;
  "http_status": number | null;
  "latency_ms": number;
  "api_protocol": "openai_responses" | "openai_chat_completions" | "anthropic_messages";
  "model_found": boolean | null;
  "discovered_model_count": number | null;
  "resolved_model": string | null;
  "observed_service_tier": string | null;
  "message": string;
};

export type ModelConfigView = {
  "config_id": string;
  "revision": number;
  "scope_kind": "global" | "project";
  "project_id": string | null;
  "display_name": string;
  "api_protocol": "openai_responses" | "openai_chat_completions" | "anthropic_messages";
  "base_url": string;
  "auth_mode": "secret_store" | "none";
  "has_secret": boolean;
  "secret_version_id": string | null;
  "key_hint": string | null;
  "request_options": ModelRequestOptions;
  "models": Array<CustomModelSpec>;
  "default_model_name": string;
  "price_revision": string;
  "enabled": boolean;
  "is_scope_default": boolean;
  "is_effective_default": boolean;
  "created_at": string;
};

export type ModelRateTier = {
  "input_rate": string;
  "output_rate": string;
  "cached_input_rate": string | null;
  "cache_write_rate": string | null;
};

export type ModelRequestOptions = {
  "send_openai_store": boolean | null;
  "service_tier": string | null;
  "reasoning_effort": "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "temperature": number | null;
  "extra_headers": Record<string, string>;
};

export type ModelSecretReceipt = {
  "secret_version_id": string;
  "scope_kind": "global" | "project";
  "project_id": string | null;
  "config_id": string;
  "key_hint": string;
  "status": "active" | "revoked";
  "created_at": string;
};

export type MutateWorkspaceFileRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "expected_workspace_revision": number;
  "expected_write_generation": number;
  "kind"?: "mutate";
  "action": "write" | "delete";
  "path": string;
  "expected_manifest_digest": string;
  "expected_file": WorkspaceFile | null;
  "replacement": WorkspaceFile | null;
  "create_parents"?: boolean;
};

export type NotificationAttemptView = {
  "attempt_id": string;
  "attempt_no": number;
  "kind": "send" | "query" | "manual_resolve";
  "started_at": string;
  "finished_at": string | null;
  "outcome": "in_progress" | "delivered" | "retryable_failed" | "failed" | "unknown" | "suppressed" | "manual_confirmed" | "manual_failed";
  "status_code": number | null;
  "detail": string | null;
  "external_ref": string | null;
  "actor_id": string | null;
};

export type NotificationChannelListView = {
  "items": Array<NotificationChannelView>;
};

export type NotificationChannelView = {
  "channel_id": string;
  "project_id": string;
  "binding_id": string | null;
  "name": string;
  "channel_type": "webhook" | "slack" | "feishu" | "dingtalk" | "wecom" | "email_smtp";
  "target_url_display": string | null;
  "allow_private_network": boolean;
  "auth_header_name": string | null;
  "signing_mode": "none" | "hmac_sha256" | "feishu_v2" | "dingtalk_v2";
  "smtp_host": string | null;
  "smtp_port": number | null;
  "smtp_from": string | null;
  "smtp_to": Array<string>;
  "smtp_use_tls": boolean;
  "has_secret": boolean;
  "secret_sha256": string | null;
  "timeout_seconds": number;
  "max_retries": number;
  "enabled": boolean;
  "created_by": string;
  "created_at": string;
  "updated_at": string;
};

export type NotificationOverview = {
  "policy": NotificationPolicyRevision | null;
  "channels": Array<NotificationChannelView>;
  "channels_configured": boolean;
  "can_manage": boolean;
};

export type NotificationPolicyRevision = {
  "policy_id": string;
  "command_id": string;
  "settings": NotificationSettings;
  "revision": number;
  "created_at": string;
};

export type NotificationSettings = {
  "recipient_id": string;
  "backup_id": string;
  "delivery_seconds": number;
  "ack_seconds": number;
  "retry_seconds": number;
  "cooldown_seconds": number;
  "silence_until": string | null;
  "channel_ids": Array<string>;
};

export type NotificationTestResult = {
  "channel_id": string;
  "channel_type": "webhook" | "slack" | "feishu" | "dingtalk" | "wecom" | "email_smtp";
  "delivered": boolean;
  "status_code": number | null;
  "detail": string;
  "tested_at": string;
};

export type NotificationView = {
  "notification_id": string;
  "channel_id": string;
  "policy_id": string | null;
  "policy_revision": number;
  "channel_name": string | null;
  "recipient_id": string;
  "recipient_display_name": string | null;
  "change": "opened" | "escalated" | "resolved" | "closed" | "remediation_stopped";
  "status": "pending" | "unknown" | "delivered" | "failed" | "suppressed";
  "suppression_reason": "silenced" | "cooldown" | "incident_recovered" | "incident_acknowledged" | "channel_disabled" | null;
  "silence_until": string | null;
  "created_at": string;
  "delivered_at": string | null;
  "acknowledged_at": string | null;
  "acknowledged_by": string | null;
  "acknowledged_by_display_name": string | null;
  "attempts": number;
  "next_attempt_at": string | null;
  "last_attempt_at": string | null;
  "last_status_code": number | null;
  "last_detail": string | null;
  "message_detail": string | null;
  "escalated_from_id": string | null;
  "escalation_reason": "delivery_failed" | "ack_timeout" | "manual_failed" | null;
  "reconciliation_status": "none" | "query_pending" | "manual_required" | "manual_confirmed" | "manual_failed";
  "manual_resolved_by": string | null;
  "manual_resolved_at": string | null;
  "manual_resolution_note": string | null;
  "attempts_log": Array<NotificationAttemptView>;
};

export type ObservedService = {
  "manifest_digest": string | null;
  "config_digest": string | null;
  "loaded_image_id": string;
  "docker_identity_kind": "oci_config" | "oci_manifest";
  "state": "running" | "stopped" | "completed";
  "release_id": string | null;
  "config_revision_id": string | null;
  "operation_id": string | null;
  "service_config_digest": string | null;
};

export type ObservedState = {
  "policy_id": string;
  "sequence": number;
  "executor_instance": string | null;
  "generation": number | null;
  "observed_at": string;
  "received_at": string;
  "result": ProbeResult;
  "scheduled_at": string | null;
  "gap_before": boolean;
  "gap_reason": "missed_window" | "node_unreachable" | "sampler_error" | "worker_restart" | "executor_changed" | "policy_disabled" | "expired" | null;
  "sampler_error": string | null;
};

export type PairingCodeResult = {
  "pairing_id": string;
  "pairing_code": string;
  "user_id": string;
  "lifetime_seconds": number;
  "expires_at": string;
};

export type PairingExchangeRequest = {
  "pairing_code": string;
};

export type PasswordLoginRequest = {
  "username": string;
  "password": string;
  "lifetime_seconds"?: number;
};

export type PauseTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type PhysicalCandidateRecord = {
  "schema_revision": "workspace-records-r1";
  "snapshot": CandidateSnapshot;
  "snapshot_digest": string;
  "created_by_command_id": string;
  "authorization_decision_id": string;
  "created_at": string;
};

export type PlanStep = {
  "protocol_revision": "decisions-r1";
  "step_id": string;
  "kind": "artifact_prepare" | "runtime_input_check" | "database_prepare" | "database_migrate" | "service_update" | "health_verify" | "approved_compensation";
  "type_revision": "1";
  "input_ref": string;
  "input_digest": string;
  "preconditions_digest": string;
  "postconditions_digest": string;
  "max_runtime_seconds": number;
  "stop_mode": "cancel_transfer_then_reconcile" | "stop_read_only" | "database_transaction_boundary" | "reconcile_service_transition";
  "result_query_ref": string;
  "on_failure": "stop_and_reconcile" | "approved_compensation";
  "compensation_step_id": string | null;
};

export type PreauthorizationSummary = {
  "revision": number;
  "command_id": string;
  "granted_by": string;
  "source_id": string;
  "target_branch": string;
  "actions": Array<"deploy" | "restart" | "rollback" | "repair" | "backup">;
  "configuration_plan_id": string | null;
  "migration": "none" | "alembic";
  "resources": ResourceVector;
  "expires_at": string;
};

export type PrepareDeploymentRequest = {
  "release_id": string;
  "config_revision_id"?: string | null;
  "delivery_id"?: string | null;
  "parameters"?: Record<string, string>;
  "secret_refs"?: Record<string, string>;
  "config_files"?: Record<string, EnvironmentConfigFileRef>;
  "clear_config_files"?: Array<string>;
  "resources"?: ResourceVector | null;
  "start_before"?: string | null;
  "registry_sources"?: Array<RegistryImageSource>;
  "allow_database_restart"?: boolean;
  "recovery_of"?: string | null;
};

export type PrepareDeploymentResult = {
  "command_id": string;
  "project_id": string;
  "binding_id": string;
  "release_id": string;
  "delivery_id": string | null;
  "todo_id": string | null;
  "outcome": "planned" | "config_needed" | "rejected";
  "code": string;
  "config_revision_id": string | null;
  "plan_id": string | null;
  "plan_digest": string | null;
  "readiness": DeploymentReadiness | null;
  "resources": ResourceVector | null;
  "available_capacity": ResourceVector | null;
  "recommended_resources": ResourceVector | null;
  "minimum_resources": ResourceVector | null;
  "missing_resources": boolean;
  "missing_parameters": Array<MissingParameterSlot>;
  "missing_secret_slots": Array<MissingSecretSlot>;
  "missing_config_files": Array<MissingConfigFileSlot>;
};

export type PrepareWorkspaceDevelopmentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "action"?: "prepare";
  "preview"?: boolean;
};

export type PreviewAccessRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "expected_environment_revision": number;
  "expires_at": string;
};

export type PreviewAuthorizationRecord = {
  "command_id": string;
  "environment_id": string;
  "environment_revision": number;
  "binding": PreviewBinding;
  "control_revision": number;
  "input_validity_revision": number;
  "issued_at": string;
  "expires_at": string;
  "ticket_expires_at": string;
  "required_proxies": Array<PreviewProxyIdentity>;
  "ticket_state": "unused" | "consumed";
  "redemption_id": string | null;
  "session_id": string | null;
  "state": "active" | "revoking" | "revoked";
  "revocation": PreviewRevocation | null;
  "local_closures": Array<PreviewLocalClosure>;
  "revocation_started_boottime_ns": number | null;
};

export type PreviewBinding = {
  "authorization_id": string;
  "authorization_revision": number;
  "subject_id": string;
  "project_id": string;
  "environment_ref": EngineeringRef;
  "policy_ref": EngineeringRef;
  "purpose": "development" | "candidate" | "human_test";
  "permission": "preview.access";
  "scope": "one_environment_instance";
  "workspace_id": string | null;
  "candidate_ref": EngineeringRef | null;
  "input_set_ref": EngineeringRef | null;
  "artifact_ref": EngineeringRef | null;
  "human_test_session_id": string | null;
  "test_round": number | null;
};

export type PreviewEntryEndpoint = {
  "name": string;
  "service": string;
  "port": number;
  "mode": "web_http" | "api_http";
  "entry_origin": string;
  "health_path": string;
  "docs_path": string | null;
};

export type PreviewEnvironmentControlRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "expected_environment_revision": number;
};

export type PreviewEnvironmentResult = {
  "command_id": string;
  "environment": PreviewEnvironmentView;
};

export type PreviewEnvironmentView = {
  "environment_id": string;
  "purpose": string;
  "state": string;
  "actual_revision": string | null;
  "resource_reservation_id": string | null;
  "expires_at": string;
  "reason": string | null;
  "revocation_status": string | null;
  "my_authorization_id": string | null;
  "my_access": "pending_redemption" | "redeemed" | "expired" | "revoking" | null;
  "management_start_url": string | null;
  "entry_origin": string | null;
  "entries": Array<PreviewEntryEndpoint>;
  "client_route": "browser_windows_edge" | "browser_linux_chromium" | "external_windows_edge" | "external_linux_chromium" | "tauri_windows_webview2" | "tauri_linux_webkitgtk" | "local_dev_browser" | null;
  "preview_mode": "web_http" | "api_http";
  "entry_service": string;
  "health_path": string;
  "docs_path": string | null;
};

export type PreviewLocalClosure = {
  "proxy": PreviewProxyIdentity;
  "denied_at": string;
  "closed_at": string;
  "client_connections": number;
  "upstream_connections": number;
  "transport_receipt_digest": string | null;
};

export type PreviewProxyClosure = {
  "proxy": PreviewProxyIdentity;
  "binding": PreviewBinding;
  "revoke_revision": number;
  "hub_clock_epoch": string;
  "received_elapsed_upper_ms": number;
  "new_access_denied": boolean;
  "all_routes_closed": boolean;
  "sessions_disabled": boolean;
  "remaining_client_connections": number;
  "remaining_upstream_connections": number;
  "denied_at": string | null;
  "connections_closed_at": string | null;
};

export type PreviewProxyIdentity = {
  "proxy_id": string;
  "boot_id": string;
};

export type PreviewRevocation = {
  "binding": PreviewBinding;
  "revoke_revision": number;
  "requested_at": string;
  "deadline_at": string;
  "hub_clock_epoch": string;
  "observed_hub_clock_epoch": string;
  "elapsed_upper_ms": number;
  "timing_evidence_current": boolean;
  "required_proxies": Array<PreviewProxyIdentity>;
  "additional_possible_proxies": Array<PreviewProxyIdentity>;
  "closures": Array<PreviewProxyClosure>;
};

export type PreviewRevocationResult = {
  "command_id": string;
  "authorization_id": string;
  "state": "revoking" | "revoked";
};

export type PreviousExecutorObservation = {
  "observation_id": string;
  "executor_instance": string;
  "generation": number;
  "observed_at": string;
  "release_id": string | null;
  "config_revision_id": string | null;
};

export type Principal = {
  "kind": "human" | "agent" | "executor";
  "subject_id": string;
  "delegator_id": string | null;
};

export type PriorityApproval = {
  "task_id": string;
  "reason": string;
  "minutes": number;
};

export type PriorityOverview = {
  "approval": EmergencyPriority | null;
  "active": boolean;
  "queue_head_task_id": string | null;
  "queue_head_state": string | null;
  "waiting_for_review": boolean;
  "occupants": Array<HeavyOccupant>;
  "last_decision": "emergency" | "normal_after_limit" | null;
};

export type ProbeCoverage = {
  "containers": "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
  "internal_http": "missing" | "current" | "stale";
  "external_http": "missing" | "current" | "stale";
};

export type ProbeEntry = {
  "probe_key": string;
  "source": "internal_http" | "external_http" | "internal_tcp" | "external_tcp";
  "available": boolean;
  "policy": ProbePolicyRevision | null;
  "trial": ProbeTrial | null;
  "latest": ObservedState | null;
  "last_success_at": string | null;
  "coverage": "current" | "stale" | "missing";
  "next_scheduled_at": string | null;
  "gap_reason": "missed_window" | "node_unreachable" | "sampler_error" | "worker_restart" | "executor_changed" | "policy_disabled" | "expired" | null;
  "last_gap_at": string | null;
  "consecutive_gaps": number;
  "last_sampler_error": string | null;
};

export type ProbeOverview = {
  "can_manage": boolean;
  "entries": Array<ProbeEntry>;
  "drift": DriftRecord | null;
};

export type ProbePolicyRevision = {
  "command_id": string;
  "policy_id": string;
  "probe_key": string;
  "revision": number;
  "settings": ProbeSettings;
  "created_at": string;
};

export type ProbeResult = {
  "status_code": number | null;
  "duration_ms": number;
  "passed": boolean;
  "reason": "ok" | "http_status" | "assertion_failed" | "timeout" | "unreachable" | "too_large" | "invalid_response" | "tcp_refused";
};

export type ProbeSettings = {
  "probe_key": string;
  "source": "internal_http" | "external_http" | "internal_tcp" | "external_tcp";
  "kind": "http" | "tcp";
  "service": string;
  "port": number;
  "path": string | null;
  "method": "GET" | "HEAD";
  "headers": Record<string, string>;
  "expected_statuses": Array<number>;
  "body_contains": string | null;
  "json_assertions": Record<string, string | number | boolean | null> | null;
  "external_url": string | null;
  "interval_seconds": number;
  "timeout_seconds": number;
  "failure_threshold": number;
  "recovery_seconds": number;
  "enabled": boolean;
};

export type ProbeTrial = {
  "command_id": string;
  "trial_id": string;
  "probe_key": string;
  "settings": ProbeSettings;
  "created_at": string;
  "result": ProbeResult | null;
  "expired": boolean;
};

export type ProductCheck = {
  "command_id": string;
  "operation_id": string;
  "project_id": string;
  "task_id": string;
  "subject_id": string;
  "request": FinalCheckRequest;
  "sequence": number;
  "state": "queued" | "running" | "succeeded" | "failed" | "unknown";
  "stage": string;
  "build_operation_id": string | null;
  "configuration": CandidateConfiguration | null;
  "reservation_id": string | null;
  "report_id": string | null;
  "reason_code": string | null;
  "passed_count": number | null;
  "failed_count": number | null;
};

export type ProjectAcceptanceConfig = {
  "mode": "none" | "commands" | "http_checks";
  "commands": Array<ProjectCommandSpec>;
  "http_checks": Array<ProjectHttpCheck>;
  "protected_paths": Array<string>;
};

export type ProjectAutomationSettings = {
  "default_budget_amount": string;
  "default_budget_currency": "USD" | "CNY";
  "max_auto_continue_rounds": number;
  "max_auto_rework_attempts": number;
  "incident_investigation_budget_amount": string;
  "default_deployment_binding_ids": Array<string>;
  "delivery_policy": DeliveryPolicy;
  "web_access_enabled": boolean;
  "web_allowed_domains": Array<string>;
  "default_human_test": "disabled" | "required";
  "default_human_test_skip_allowed": boolean;
};

export type ProjectAutomationSettingsView = {
  "project_id": string;
  "project_revision": number;
  "automation": ProjectAutomationSettings;
};

export type ProjectBackupConfig = {
  "service": string | null;
  "dump_command": Array<string>;
  "restore_command": Array<string>;
  "volumes": Array<string>;
  "retention_count": number;
};

export type ProjectCommandResult = {
  "command_id": string;
  "project_id": string;
  "outcome": "created" | "renamed" | "automation_updated" | "role_granted" | "role_revoked" | "unchanged" | "rejected";
  "code": string;
  "project": ProjectView;
  "role_binding": RoleBindingView | null;
};

export type ProjectCommandSpec = {
  "id": string;
  "command": Array<string>;
  "working_dir": string;
  "service": string | null;
  "paths": Array<string>;
  "timeout_seconds": number;
};

export type ProjectDeliveryCommandResult = {
  "command_id": string;
  "project_id": string;
  "delivery_id": string;
  "origin": "source_revision" | "release";
  "source_revision_id": string | null;
  "release_id": string | null;
  "binding_ids": Array<string>;
  "stop_after": "deploy" | "release";
  "auto_run_acceptance": boolean;
  "reused_build_operation_id": string | null;
  "build_operation_id": string | null;
  "source_verification_id": string | null;
  "validation_operation_id": string | null;
  "status": "accepted" | "completed" | "waiting_user" | "waiting_external";
};

export type ProjectDevelopment = {
  "title"?: string | null;
  "goal": string;
  "budget": TaskBudget;
  "resource_policy": "project-development";
  "human_test": "required" | "disabled";
  "skip_allowed"?: boolean;
  "workflow"?: TaskWorkflowPolicy;
};

export type ProjectEnvironmentRef = {
  "binding_id": string;
  "environment_id": string;
  "target_id": string | null;
  "revision": number;
  "digest": string;
  "live_release_id": string | null;
  "active_operation_id": string | null;
  "active_delivery_id": string | null;
  "confirmed_delivery_id": string | null;
  "version_status": "uninitialized" | "confirmed" | "mixed" | "unknown";
  "observation_status": "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
};

export type ProjectHttpCheck = {
  "id": string;
  "service": string | null;
  "url": string | null;
  "path": string;
  "method": "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD";
  "headers": Record<string, string>;
  "expected_statuses": Array<number>;
  "body_contains": string | null;
  "json_path": string | null;
  "json_equals": string | number | boolean | null;
};

export type ProjectInbox = {
  "schema_revision": "inbox-r1";
  "project_id": string;
  "captured_at": string;
  "action_required_count": number;
  "truncated": boolean;
  "truncated_sections": InboxTruncation;
  "running_pipelines": Array<InboxPipelineItem>;
  "pending_approvals": Array<InboxPendingApproval>;
  "config_needed": Array<InboxConfigNeeded>;
  "incident_actions": Array<InboxIncidentAction>;
  "task_attentions": Array<InboxTaskAttention>;
  "human_tests": Array<InboxHumanTest>;
};

export type ProjectMigrationConfig = {
  "service": string;
  "command": Array<string>;
  "version_command": Array<string> | null;
  "database_service": string | null;
};

export type ProjectOperationDetailView = {
  "summary": ProjectOperationSummary;
  "detail": Record<string, unknown>;
};

export type ProjectOperationListView = {
  "items": Array<ProjectOperationSummary>;
  "next_cursor": string | null;
};

export type ProjectOperationSummary = {
  "operation_id": string;
  "kind": "build" | "workspace" | "development" | "source" | "deployment" | "source_push" | "github_actions" | "restart" | "backup" | "restore" | "final_check" | "release_check" | "merge" | "preview" | "preview_stop" | "storage" | "runner_warmup";
  "owner_kind": "task" | "human_test" | "environment" | "incident" | "project";
  "owner_id": string;
  "command_id": string;
  "record_id": string;
  "authorization_action": string;
  "input_version": string;
  "control_revision": number | null;
  "owner_name": string | null;
  "object_id": string | null;
  "object_name": string | null;
  "task_id": string | null;
  "delivery_id": string | null;
  "action": string | null;
  "state": string;
  "code": string | null;
  "summary": string | null;
  "created_at": string;
  "updated_at": string | null;
};

export type ProjectOverview = {
  "schema_revision": "overview-r1";
  "stream_id": string;
  "cursor": number;
  "permission_revision": number;
  "captured_at": string;
  "project": ProjectView;
  "available_actions": Array<"resource.read" | "project.manage" | "task.command" | "task.cancel" | "workspace.write" | "candidate.submit" | "review.submit" | "human_test.enter" | "human_test.pass" | "human_test.request_changes" | "human_test.skip" | "deployment.approve" | "operation.request" | "operation.query" | "operation.stop" | "operation.reconcile" | "fact.archive" | "step.execute" | "emergency.execute" | "emergency.handover" | "incident.respond" | "incident.request" | "incident.approve" | "maintenance.request" | "maintenance.approve" | "actions.dispatch">;
  "counts": ProjectOverviewCounts;
  "environments": Array<ProjectEnvironmentRef>;
};

export type ProjectOverviewCounts = {
  "tasks_total": number;
  "tasks_active": number;
  "environments_total": number;
  "releases_total": number;
  "plans_total": number;
  "plans_pending_approval": number;
  "incidents_open": number;
  "config_todos_open": number;
  "human_tests_pending": number;
};

export type ProjectPage = {
  "items": Array<ProjectView>;
  "next_cursor": string | null;
};

export type ProjectPreviewConfig = {
  "mode": "web_http" | "api_http" | "none";
  "entry_service": string | null;
  "container_port": number | null;
  "health_path": string;
  "docs_path": string | null;
  "entries": Array<ProjectPreviewEntry>;
  "resources": Record<string, ProjectPreviewResourceLimit>;
  "default_resources": ProjectPreviewResourceLimit | null;
  "env_binding_id": string | null;
  "parameters": Record<string, string>;
  "seed_command": ProjectCommandSpec | null;
};

export type ProjectPreviewEntry = {
  "name": string;
  "service": string;
  "container_port": number;
  "mode": "web_http" | "api_http";
  "health_path": string;
  "docs_path": string | null;
};

export type ProjectPreviewResourceLimit = {
  "memory_mib": number;
  "cpu_millicores": number;
  "pids_limit": number;
};

export type ProjectServiceBuild = {
  "context": string;
  "dockerfile": string;
  "target": string | null;
  "args": Record<string, string>;
};

export type ProjectServiceHealthcheck = {
  "kind": "http" | "tcp" | "exec" | "none";
  "path": string | null;
  "port": number | null;
  "status_min": number;
  "status_max": number;
  "command": Array<string>;
  "interval_seconds": number;
  "timeout_seconds": number;
};

export type ProjectServiceSpec = {
  "build": ProjectServiceBuild | null;
  "image": string | null;
  "ports": Array<number>;
  "healthcheck": ProjectServiceHealthcheck;
  "depends_on": Array<string>;
  "volumes": Array<string>;
};

export type ProjectTaskResult = {
  "task": TaskCommandResult;
  "input_set_ref": EngineeringRef;
  "delivery_id": string | null;
};

export type ProjectView = {
  "schema_revision": "identity-r1";
  "project_id": string;
  "name": string;
  "owner_user_id": string;
  "revision": number;
  "permission_revision": number;
  "policy_revision": number;
  "automation": ProjectAutomationSettings;
};

export type PushGitSourceRequest = {
  "expected_project_revision": number;
  "delivery_id"?: string | null;
  "source_branch"?: string | null;
  "remote_branch"?: string | null;
  "repository_url"?: string | null;
  "credential_id"?: string | null;
  "force_with_lease"?: boolean;
};

export type QuickApproveRestartRequest = {
  "expected_environment_revision": number;
  "services": Array<string>;
  "incident_id"?: string | null;
  "reason"?: string | null;
};

export type QuickRepairRequest = {
  "observation_id"?: string | null;
  "acceptance_criteria"?: string | null;
  "target_services"?: Array<string>;
  "budget"?: TaskBudget | null;
};

export type ReadonlyAgentRunDetail = {
  "run_id": string;
  "state": "queued" | "running" | "succeeded" | "failed" | "interrupted";
  "request_count": number;
  "reserved_cost": string;
  "created_at": string;
  "started_at": string | null;
  "deadline_at": string | null;
  "tool_protocol_revision": "named-r7" | "named-subagent-write-r1" | "named-subagent-readonly-r1" | "named-review-r1" | "named-verify-r1" | "operations-tools-r2" | "deployment-tools-r2";
  "reason_code": string | null;
  "handoff_summary": string | null;
  "session_id": string;
  "outcome": "tool_requests" | "waiting_condition" | "submitted" | "continue_required" | null;
  "tool_timeline": Array<TaskAgentToolEvent>;
  "requests": Array<TaskAgentRequestSummary>;
  "evidence_refs": Array<EngineeringRef>;
  "handoff": TaskAgentHandoffSummary | null;
  "truncated": boolean;
  "analysis_id": string | null;
  "incident_id": string | null;
  "budget": TaskAgentBudgetSummary;
};

export type ReceiveReworkRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "source_run_id"?: string | null;
  "verification_report_id"?: string | null;
};

export type ReconcileTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "purpose": "completion" | "cancellation";
};

export type ReconnectTunnelRequest = {
  "expected_installation_id": string;
  "operation_id": string;
};

export type RecordSourceAcceptanceRequest = {
  "source_revision_id": string;
  "build_operation_id": string;
  "status": "passed" | "failed";
  "required_checks": Array<string>;
  "passed_checks"?: Array<string>;
  "failed_checks"?: Array<string>;
  "test_environment"?: Record<string, string>;
  "summary"?: string;
};

export type RecoveryPlan = {
  "action": "controlled_restart" | "restore_compatible_artifact";
  "service": string;
  "source_operation_id": string | null;
  "maintenance_id": string;
  "binding_id": string;
  "original_operation_id": string;
  "original_plan_digest": string;
  "recovery_operation_id": string;
  "source_plan_digest": string | null;
  "before": EnvironmentState;
  "expires_at": string;
};

export type RefreshSessionRequest = {
  "refresh_token": string;
};

export type RegisteredGitSource = {
  "schema_revision": "workspace-git-r1";
  "project_id": string;
  "source_id": string;
  "source_revision": number;
  "kind": "managed_bare" | "external";
  "target_branch": string;
  "source_prefix": string;
  "object_format": "sha1" | "sha256";
  "access_mode": "read_only" | "read_write";
};

export type RegisterVerificationEnvironmentRequest = {
  "environment_id": string;
  "revision"?: string;
  "description": string;
  "support_scope"?: Array<string>;
};

export type RegistryCredentialListView = {
  "items": Array<RegistryCredentialView>;
};

export type RegistryCredentialView = {
  "credential_id": string;
  "project_id": string;
  "name": string;
  "registry_host": string;
  "auth_kind": "basic" | "bearer";
  "username": string | null;
  "secret_sha256": string;
  "status": "active" | "revoked";
  "created_by": string;
  "created_at": string;
  "revoked_at": string | null;
};

export type RegistryImageSource = {
  "role": string;
  "registry_host": string;
  "repository": string;
  "manifest_digest": string;
  "config_digest": string;
  "platform": "linux/amd64" | "linux/arm64";
  "credential_id": string | null;
  "max_bytes": number;
  "archive_layout": string | null;
};

export type ReleaseManifest = {
  "schema_revision": "release-manifest-r2";
  "release_id": string;
  "project_id": string;
  "source_kind": "source_revision" | "task_merge";
  "repository_id": string;
  "source_revision_id": string;
  "task_id": string | null;
  "delivery_id": string | null;
  "build_run_id": string;
  "build_operation_id": string;
  "validation_operation_id": string;
  "build_input_digest": string;
  "source_commit": string;
  "input_set": InputSet | null;
  "definition": BuildDefinition;
  "build_args": Record<string, string>;
  "variant": "compose-archive-linux-amd64-r1" | "compose-archive-linux-arm64-r1";
  "variant_digest": string;
  "artifacts": Array<BuildArtifactRecord>;
  "runtime": ComposeReleaseSpec;
  "config_manifest": Array<ServiceConfigRequirement>;
  "config_manifest_digest": string | null;
  "build_observation_id": string;
  "build_method_ref": EngineeringRef;
  "verification_refs": Array<EngineeringRef>;
  "verification_configuration": ComposeEnvironmentConfig;
};

export type ReleasePage = {
  "items": Array<ReleaseSummaryItem>;
  "next_cursor": string | null;
  "total_count": number;
};

export type ReleaseSummaryItem = {
  "release_id": string;
  "object_id": string;
  "digest": string;
  "created_at": string;
  "sequence_number": number;
  "source_kind": "source_revision" | "task_merge";
  "source_revision_id": string | null;
  "task_id": string | null;
  "task_title": string | null;
  "change_summary": string | null;
  "delivery_id": string | null;
  "latest_delivery_id": string | null;
  "commit_sha": string | null;
  "target_branch": string | null;
  "service_names": Array<string>;
  "validation_operation_id": string | null;
  "build_operation_id": string | null;
  "valid": boolean;
  "invalid_reasons": Array<string>;
  "revoked_at": string | null;
  "revoked_reason": string | null;
};

export type ReleaseValidationListView = {
  "items": Array<ReleaseValidationRecord>;
};

export type ReleaseValidationRecord = {
  "operation_id": string;
  "command_id": string;
  "project_id": string;
  "source_kind": "source_revision" | "task_merge";
  "source_revision_id": string;
  "build_operation_id": string;
  "task_id": string | null;
  "delivery_id": string | null;
  "state": "queued" | "running" | "succeeded" | "failed" | "revoked";
  "stage": "queued" | "running" | "cleanup" | "finished";
  "reservation_id": string | null;
  "acceptance_ref": EngineeringRef | null;
  "human_test_ref": EngineeringRef | null;
  "variant_digest": string | null;
  "artifacts": Array<BuildArtifactRecord>;
  "artifacts_digest": string | null;
  "verification_config_digest": string | null;
  "verification_configuration": ComposeEnvironmentConfig | null;
  "verification_refs": Array<EngineeringRef>;
  "reason_code": string | null;
  "revoked_at": string | null;
  "revoked_reason": string | null;
  "created_at": string;
  "updated_at": string;
  "finished_at": string | null;
};

export type ReleaseValidityView = {
  "release_id": string;
  "project_id": string;
  "valid": boolean;
  "reasons": Array<string>;
  "source_kind": "source_revision" | "task_merge";
  "source_revision_id": string;
  "build_operation_id": string;
  "validation_operation_id": string;
  "manifest_digest": string;
  "revoked_at": string | null;
  "revoked_reason": string | null;
};

export type ReleaseView = {
  "object_id": string;
  "digest": string;
  "value": ReleaseManifest;
  "created_at": string;
  "sequence_number": number;
  "source_kind": "source_revision" | "task_merge";
  "source_revision_id": string | null;
  "delivery_id": string | null;
  "latest_delivery_id": string | null;
  "valid": boolean;
  "invalid_reasons": Array<string>;
  "revoked_at": string | null;
  "revoked_reason": string | null;
  "task_title": string | null;
  "change_summary": string | null;
};

export type RemoteBootstrapRequest = {
  "connection_mode"?: "direct_https" | "ssh_reverse_tunnel";
  "hub_remote_url"?: string | null;
  "hub_ca_pem"?: string | null;
  "reverse_tunnel_remote_port"?: number;
  "reverse_tunnel_local_port"?: number;
  "storage_mode"?: "loopback_ext4" | "existing_mount";
  "existing_mount_root"?: string | null;
  "resources": ResourceVector;
  "host": string;
  "port"?: number;
  "username": string;
  "auth_mode"?: "private_key" | "password";
  "private_key"?: string | null;
  "passphrase"?: string | null;
  "password"?: string | null;
  "sudo_password"?: string | null;
  "target_id": string;
  "expected_host_key_sha256": string;
  "credential_lifetime_days"?: number;
};

export type RemoteBootstrapResult = {
  "target_id": string;
  "installation_id": string;
  "executor_instance": string;
  "generation": number;
  "connection_mode": "direct_https" | "ssh_reverse_tunnel";
  "hub_url_configured": string;
  "service_unit": string;
  "docker_unit": string;
  "slice_unit": string;
  "tunnel_pid": number | null;
  "steps": Array<RemoteBootstrapStepStatus>;
  "registration": TargetRegistration;
};

export type RemoteBootstrapStepStatus = {
  "step": string;
  "status": "ok" | "skipped" | "failed";
  "detail": string;
};

export type RemoteCloseoutReceipt = {
  "schema_revision": "archive-closeout-r2";
  "scope": "first_install_before_runtime" | "upgrade_before_runtime";
  "operation_id": string;
  "plan_digest": string;
  "binding_id": string;
  "target_id": string;
  "installation_id": string;
  "executor_instance": string;
  "generation": number;
  "environment_revision": number;
  "fence_digest": string;
  "ledger_facts_digest": string;
  "physical_evidence_digest": string;
  "retained_state_digest": string | null;
  "stopped_before_migration": boolean;
  "closed_grant_ids": Array<string>;
  "started_step_ids": Array<string>;
  "retained_resources": ResourceVector;
  "old_start_paths_closed": true;
  "processes_stopped": boolean;
  "runtime_objects_absent": boolean;
  "observed_at": string;
};

export type RemoteReconcileExecutorRequest = {
  "host": string;
  "port"?: number;
  "username": string;
  "auth_mode"?: "private_key" | "password";
  "private_key"?: string | null;
  "passphrase"?: string | null;
  "password"?: string | null;
  "sudo_password"?: string | null;
  "expected_installation_id": string;
  "expected_generation": number;
  "expected_host_key_sha256": string;
  "restart_service_if_stopped"?: boolean;
};

export type RemoteReconcileExecutorResult = {
  "target_id": string;
  "installation_id": string;
  "previous_executor_instance": string;
  "executor_instance": string;
  "generation": number;
  "reconciled_at": string;
};

export type RemoteTunnelView = {
  "target_id": string;
  "installation_id": string;
  "status": "connected" | "disconnected" | "unconfigured";
  "reason": string | null;
  "checked_at": string;
  "operation_id": string | null;
};

export type RenameProjectRequest = {
  "expected_project_revision": number;
  "name": string;
};

export type RepairProgressItem = {
  "response_id": string;
  "origin": "manual" | "automatic";
  "repair_task_id": string;
  "repair_state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled" | null;
  "maintenance_branch": string | null;
  "delivery_id": string | null;
  "integrated_commit": string | null;
  "deployed_release_id": string | null;
  "deployment_id": string | null;
  "deployed_at": string | null;
  "backmerge_task_id": string | null;
  "backmerge_state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled" | null;
  "backmerge_queue_state": "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn" | null;
  "created_at": string | null;
};

export type RepairSource = {
  "binding_id": string;
  "environment_id": string;
  "observation_id": string;
  "observed_at": string;
  "environment_revision": number;
  "release_id": string;
  "config_revision_id": string;
  "database_revision": string | null;
  "services": Record<string, ObservedService>;
  "target_services": Array<string>;
  "source_revision_id": string | null;
  "build_operation_id": string;
  "repository_id": string;
  "source_commit": string;
};

export type RepoFileChangeRequest = {
  "branch"?: string | null;
  "expected_commit"?: string | null;
  "action": "write" | "mkdir" | "rename" | "delete";
  "path": string;
  "new_path"?: string | null;
  "content_utf8"?: string | null;
  "commit_message"?: string | null;
};

export type RepoFileChangeResult = {
  "source_id": string;
  "branch": string;
  "previous_commit": string;
  "commit": string;
  "source_revision_id": string;
  "changed_paths": Array<string>;
};

export type RepositoryListView = {
  "items": Array<RepositoryView>;
};

export type RepositoryView = {
  "repository_id": string;
  "project_id": string;
  "source_revision": number;
  "kind": "managed_bare" | "external";
  "repository_url": string | null;
  "credential_id": string | null;
  "target_branch": string;
  "subdirectory": string;
  "latest_source_revision_id": string | null;
  "latest_commit": string | null;
  "source": RegisteredGitSource;
  "latest_commit_summary": SourceCommitSummary | null;
  "registered_at": string;
  "updated_at": string;
};

export type RequestBuildRequest = {
  "source_kind"?: "source_revision" | "candidate";
  "source_revision_id"?: string | null;
  "task_id"?: string | null;
  "candidate_id"?: string | null;
  "expected_version"?: number | null;
  "expected_control_revision"?: number | null;
  "expected_input_validity_revision"?: number | null;
  "input_set_ref"?: EngineeringRef | null;
  "definition": BuildDefinition;
  "build_args"?: Record<string, string>;
};

export type RequestRepair = {
  "observation_id": string;
  "acceptance_criteria": string;
  "target_services"?: Array<string>;
};

export type ReservationResult = {
  "command_id": string;
  "operation_id": string;
  "allocation": ResourceAllocation;
};

export type ReserveResourcesRequest = {
  "protocol_revision"?: "resources-r1" | "resources-r2";
  "operation_request_digest": string;
  "expires_at_utc": string;
  "resources": ResourceRequest;
  "backend"?: "linux-systemd-docker-scratch-r1" | "linux-systemd-docker-development-r1" | "linux-development-storage-r1";
};

export type ResetWorkspaceDevelopmentDataRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_environment_revision": number;
  "action"?: "reset_data";
  "target_data_revision": string;
};

export type ResolveReworkRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "issue_id": string;
  "verification_report_id"?: string | null;
  "build_operation_id"?: string | null;
  "review_run_id"?: string | null;
  "human_test_session_id"?: string | null;
};

export type ResourceAllocation = {
  "accounted_vector": ResourceVector;
  "hard_limits": ResourceVector;
  "identity": AllocationIdentity;
  "creation_request_digest": string;
  "allocation_revision": number;
  "state": "reserved" | "active" | "releasing" | "orphaned" | "released";
  "pending_resource_adjustment_id": string | null;
};

export type ResourceRequest = {
  "accounted_vector": ResourceVector;
  "hard_limits": ResourceVector;
  "protocol_revision"?: "decisions-r1";
  "identity": AllocationIdentity;
  "request_digest": string;
  "request_vector": ResourceVector;
};

export type ResourceReservationView = {
  "reserved_at": string;
  "backend": "linux-systemd-docker-scratch-r1" | "linux-systemd-docker-development-r1" | "linux-development-storage-r1";
  "allocation": ResourceAllocation;
  "receipt_sequence": number;
  "receipt_state": "accepted" | "launching" | "running" | "unknown" | "closed_unstarted" | "stopped" | null;
  "disk_reclaimed": boolean | null;
  "disk_remaining_bytes": number | null;
};

export type ResourceScope = {
  "project_id": string;
  "resource_kind": string;
  "resource_id": string;
};

export type ResourceVector = {
  "memory_mib": number;
  "cpu_millicores": number;
  "disk_bytes": number;
  "pids": number;
  "heavy_slots": number;
  "preview_slots": number;
};

export type RestartApproval = {
  "plan_digest": string;
};

export type RestartList = {
  "items": Array<RestartOperation>;
  "can_request": boolean;
  "can_approve": boolean;
};

export type RestartOperation = {
  "operation_id": string;
  "plan_digest": string;
  "plan": RestartPlan;
  "grant_id": string | null;
  "incident_id": string | null;
  "command_id": string;
  "requested_by": string;
  "created_at": string;
  "approval_command_id": string | null;
  "approved_by": string | null;
  "approved_at": string | null;
  "preauthorization_revision": number | null;
  "status": "pending" | "approved" | "expired" | "invalidated" | "issued" | "unknown" | "succeeded" | "not_started";
  "result": RestartResult | null;
  "revision": number;
  "reason": string | null;
};

export type RestartPlan = {
  "binding": EnvironmentBinding;
  "deployment_id": string | null;
  "environment_revision": number;
  "release_id": string | null;
  "config_revision_id": string | null;
  "database_revision": string | null;
  "services": Array<string>;
  "service_sources": Record<string, RestartServiceSource>;
  "loaded_image_ids": Record<string, string>;
  "service_states": Record<string, "running" | "stopped" | "completed">;
  "observation_id": string;
  "state_digest": string;
  "executor_instance": string;
  "generation": number;
  "policy_revision": number;
  "authorization_revision": number;
  "expires_at": string;
  "impact": string;
};

export type RestartRequest = {
  "expected_environment_revision": number;
  "services": Array<string>;
  "incident_id"?: string | null;
  "reason"?: string | null;
};

export type RestartResult = {
  "operation_id": string;
  "plan_digest": string;
  "grant_id": string | null;
  "executor_instance": string;
  "generation": number;
  "status": "succeeded" | "unknown" | "not_started";
  "observed_at": string;
  "container_digest": string | null;
  "before_digest": string | null;
  "after_digest": string | null;
  "loaded_image_ids": Record<string, string>;
};

export type RestartServiceSource = {
  "service": string;
  "operation_id": string;
  "release_id": string | null;
  "config_revision_id": string | null;
  "loaded_image_id": string | null;
};

export type RestoreListView = {
  "items": Array<RestoreOperationView>;
};

export type RestoreOperationView = {
  "restore_id": string;
  "backup_id": string;
  "project_id": string;
  "binding_id": string;
  "environment_id": string;
  "operation_id": string;
  "expected_sha256": string;
  "expected_environment_revision": number;
  "target_release_id": string | null;
  "target_database_revision": string | null;
  "status": "pending" | "approved" | "issued" | "running" | "succeeded" | "failed" | "unknown" | "not_started" | "expired" | "invalidated";
  "plan_digest": string | null;
  "grant_id": string | null;
  "overwrite_summary": string | null;
  "overwrite_volumes": Array<string>;
  "overwrite_database_service": string | null;
  "downtime_services": Array<string>;
  "partial_overwrite": boolean;
  "touched_volumes": Array<string>;
  "database_touched": boolean;
  "post_database_revision": string | null;
  "start_before": string | null;
  "reason_code": string | null;
  "created_by": string;
  "approved_by": string | null;
  "created_at": string;
  "finished_at": string | null;
};

export type ResumeTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type ResumeWorkspaceDevelopmentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_environment_revision": number;
  "action"?: "resume";
};

export type ReviewMergeRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "attempt_id": string;
  "verification_report_id"?: string | null;
  "build_operation_id"?: string | null;
  "conclusion": "approved" | "changes_requested";
  "reason": string;
};

export type RevokeEvidenceRequest = {
  "reason"?: string;
};

export type RevokeProjectRoleRequest = {
  "expected_project_revision": number;
  "expected_permission_revision": number;
  "binding_id": string;
};

export type RevokeRefreshTokenRequest = {
  "refresh_token": string;
};

export type RevokeRefreshTokenResult = {
  "session_id": string;
  "revoked_at": string;
};

export type ReworkIssueView = {
  "schema_revision": "rework-r1";
  "issue_id": string;
  "task_id": string;
  "work_item_id": string;
  "owner_session_id": string | null;
  "source_kind": "review" | "verification" | "human_test" | "integration";
  "source_id": string;
  "candidate_id": string;
  "candidate_commit": string;
  "source_input_set_ref": EngineeringRef;
  "evidence_refs": Array<EngineeringRef>;
  "fingerprint": string;
  "title": string;
  "reason": string;
  "severity": "blocking" | "advisory";
  "path": string | null;
  "line": number | null;
  "check_ids": Array<string>;
  "previous_issue_ids": Array<string>;
  "control_revision": number;
  "input_validity_revision": number;
  "state": "open" | "needs_review" | "resolved";
  "resolution": Record<string, JsonValue> | null;
};

export type ReworkReceipt = {
  "command_id": string;
  "task_id": string;
  "version": number;
  "source_id": string;
  "issue_ids": Array<string>;
  "work_item_id": string;
  "owner_session_id": string | null;
};

export type ReworkResolutionReceipt = {
  "command_id": string;
  "task_id": string;
  "version": number;
  "issue_id": string;
  "resolution": Record<string, JsonValue>;
};

export type RoleBindingPage = {
  "items": Array<RoleBindingView>;
  "next_cursor": string | null;
};

export type RoleBindingView = {
  "binding_id": string;
  "project_id": string;
  "user_id": string;
  "display_name": string | null;
  "role": "developer" | "reviewer" | "tester" | "deployment_approver";
  "actions": Array<"resource.read" | "project.manage" | "task.command" | "task.cancel" | "workspace.write" | "candidate.submit" | "review.submit" | "human_test.enter" | "human_test.pass" | "human_test.request_changes" | "human_test.skip" | "deployment.approve" | "operation.request" | "operation.query" | "operation.stop" | "operation.reconcile" | "fact.archive" | "step.execute" | "emergency.execute" | "emergency.handover" | "incident.respond" | "incident.request" | "incident.approve" | "maintenance.request" | "maintenance.approve" | "actions.dispatch">;
  "revision": number;
  "revoked": boolean;
};

export type RollbackPlanResult = {
  "command_id": string;
  "project_id": string;
  "binding_id": string;
  "outcome": "planned" | "migration_risk_confirmation_required" | "config_needed" | "rejected";
  "code": string;
  "target_release_id": string | null;
  "source_deployment_id": string | null;
  "config_revision_id": string | null;
  "suggested_config_revision_id": string | null;
  "suggested_parameters": Record<string, string>;
  "plan_id": string | null;
  "plan_digest": string | null;
  "readiness": DeploymentReadiness | null;
  "resources": ResourceVector | null;
  "available_capacity": ResourceVector | null;
  "missing_resources": boolean;
  "missing_parameters": Array<MissingParameterSlot>;
  "missing_secret_slots": Array<MissingSecretSlot>;
  "missing_config_files": Array<MissingConfigFileSlot>;
  "current_database_revision": string | null;
  "target_database_revision": string | null;
  "risk_summary": string | null;
  "todo_id": string | null;
};

export type SendSessionMessageRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "content": string;
  "mode"?: "steer" | "queue";
  "interrupt_streaming"?: boolean;
  "model_override"?: SessionModelOverride | null;
};

export type ServiceConfigPreviewItem = {
  "service": string;
  "scope": "runtime_parameter" | "runtime_secret_env" | "runtime_secret_file" | "runtime_config_file";
  "name": string;
  "source_name": string;
  "target": string | null;
  "purpose": string;
  "required": boolean;
  "status": "reused" | "defaulted" | "missing" | "invalid" | "confirmation_required" | "unmounted";
  "value_source": "live_binding" | "adopted_config" | "declared_default" | "compose_interpolation" | "none";
  "current_value": string | null;
  "next_value": string | null;
  "reason": string | null;
  "available_refs": Array<string>;
};

export type ServiceConfigRequirement = {
  "service": string;
  "scope": "build_arg" | "runtime_parameter" | "runtime_secret_env" | "runtime_secret_file" | "runtime_config_file";
  "usage_stage": "build" | "validation_or_runtime" | "runtime";
  "name": string;
  "source_name": string;
  "target": string | null;
  "purpose": string;
  "parameter_type": "enum" | "string" | "integer" | "boolean" | "url" | null;
  "constraints": Record<string, unknown>;
  "required": boolean;
  "default_value": string | null;
  "default_source": "declared" | "compose_interpolation" | "none";
  "mode": string | null;
  "declaration_location": string;
};

export type ServiceLogTailResponse = {
  "binding_id": string;
  "service": string;
  "lines": Array<EvidenceLine>;
  "truncated": boolean;
  "log_gap": boolean;
  "source": "live_node" | "stored_evidence";
};

export type ServiceRuntimeOrigin = {
  "service": string;
  "state": "running" | "stopped" | "completed" | "missing";
  "status": "matched" | "retained" | "transitioning" | "partial_interrupted" | "drifted" | "unverified";
  "loaded_image_id": string | null;
  "manifest_digest": string | null;
  "config_digest": string | null;
  "service_config_digest": string | null;
  "origin_operation_id": string | null;
  "origin_plan_id": string | null;
  "origin_release_id": string | null;
  "origin_config_revision_id": string | null;
  "secret_refs": Record<string, string>;
  "config_files": Record<string, string>;
  "issue_codes": Array<string>;
};

export type SessionModelOverride = {
  "model_config_id": string | null;
  "model_name": string | null;
  "reasoning_effort": "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "service_tier": string | null;
  "max_output_tokens": number | null;
};

export type SetDefaultModelConfigRequest = {
  "config_id"?: string | null;
};

export type SetEnvironmentAuthorization = {
  "expected_revision": number;
  "scope": EnvironmentScope | null;
};

export type SourceAcceptanceListView = {
  "items": Array<SourceAcceptanceRecord>;
};

export type SourceAcceptanceRecord = {
  "acceptance_id": string;
  "project_id": string;
  "source_revision_id": string;
  "build_operation_id": string;
  "command_id": string;
  "status": "passed" | "failed" | "revoked";
  "required_checks": Array<string>;
  "passed_checks": Array<string>;
  "failed_checks": Array<string>;
  "test_environment": Record<string, string>;
  "summary": string;
  "digest": string;
  "revoked_at": string | null;
  "revoked_reason": string | null;
  "created_at": string;
};

export type SourceCommitSummary = {
  "sha": string;
  "subject": string;
  "authored_at": string;
};

export type SourceImportCommandResult = {
  "command_id": string;
  "project_id": string;
  "project_revision": number;
  "outcome": "accepted" | "rejected";
  "code": string;
  "operation_id": string | null;
  "repository_id": string | null;
  "source": RegisteredGitSource | null;
  "request_digest": string | null;
};

export type SourceImportRegistration = {
  "schema_revision": "source-registration-r2";
  "operation_id": string;
  "receipt_digest": string;
  "source_revision_id": string;
  "source_record": GitSourceRecord;
  "source_ref": EngineeringRef;
};

export type SourceImportView = {
  "source_kind": "git_url" | "empty_repo" | "git_fetch";
  "operation_id": string;
  "command_id": string;
  "repository_id": string;
  "source_revision_id": string | null;
  "state": "accepted" | "registered" | "failed";
  "code": "source_import_awaiting_executor" | "source_import_registered" | "git_import_fetch_failed" | "source_import_verification_failed";
  "source": RegisteredGitSource;
  "repository_url": string | null;
  "git_ref": string | null;
  "credential_id": string | null;
  "request_digest": string;
  "accepted_project_revision": number;
  "accepted_at": string;
  "registration": SourceImportRegistration | null;
  "latest_commit": SourceCommitSummary | null;
  "registered_source_refs": Array<EngineeringRef>;
};

export type SourcePushCommandResult = {
  "command_id": string;
  "project_id": string;
  "project_revision": number;
  "outcome": "accepted" | "rejected";
  "code": string;
  "repository_id": string | null;
  "operation_id": string | null;
  "source_branch": string | null;
  "remote_branch": string | null;
  "repository_url": string | null;
  "credential_id": string | null;
};

export type SourcePushListView = {
  "items": Array<SourcePushView>;
};

export type SourcePushView = {
  "operation_id": string;
  "command_id": string;
  "project_id": string;
  "repository_id": string;
  "source_id": string;
  "trigger": "manual" | "auto_merge";
  "source_branch": string;
  "remote_branch": string;
  "repository_url": string;
  "credential_id": string | null;
  "force_with_lease": boolean;
  "state": "accepted" | "pushed" | "failed";
  "code": string;
  "pushed_commit": string | null;
  "detail": string | null;
  "accepted_at": string;
  "finished_at": string | null;
};

export type SourceRevisionListView = {
  "items": Array<SourceRevisionView>;
};

export type SourceRevisionView = {
  "source_revision_id": string;
  "project_id": string;
  "repository_id": string;
  "branch": string;
  "commit_sha": string;
  "subdirectory": string;
  "tree_id": string;
  "file_manifest_digest": string;
  "git_ref": string;
  "origin_kind": "git_url" | "empty_repo" | "git_fetch" | "merge";
  "origin_operation_id": string | null;
  "digest": string;
  "created_at": string;
  "source_ref": EngineeringRef | null;
  "commit_summary": SourceCommitSummary | null;
};

export type SourceVerificationListView = {
  "items": Array<SourceVerificationView>;
};

export type SourceVerificationView = {
  "verification_id": string;
  "project_id": string;
  "source_id": string;
  "source_revision_id": string;
  "mode": "acceptance" | "commands" | "ai_review";
  "status": "queued" | "running" | "succeeded" | "failed" | "cancelled";
  "commands": Array<string>;
  "prompt": string | null;
  "build_operation_id": string | null;
  "acceptance_id": string | null;
  "delivery_id": string | null;
  "summary": Record<string, JsonValue>;
  "output_markdown": string | null;
  "error_code": string | null;
  "command_id": string;
  "created_at": string;
  "updated_at": string;
  "finished_at": string | null;
};

export type SshInstallCheck = {
  "key": string;
  "passed": boolean;
  "detail": string;
};

export type SshProbeRequest = {
  "connection_mode"?: "direct_https" | "ssh_reverse_tunnel";
  "hub_remote_url"?: string | null;
  "hub_ca_pem"?: string | null;
  "reverse_tunnel_remote_port"?: number;
  "reverse_tunnel_local_port"?: number;
  "storage_mode"?: "loopback_ext4" | "existing_mount";
  "existing_mount_root"?: string | null;
  "resources"?: ResourceVector | null;
  "host": string;
  "port"?: number;
  "username"?: string | null;
  "auth_mode"?: "private_key" | "password";
  "private_key"?: string | null;
  "passphrase"?: string | null;
  "password"?: string | null;
  "sudo_password"?: string | null;
  "expected_host_key_sha256"?: string | null;
};

export type SshProbeResult = {
  "host": string;
  "port": number;
  "host_key_type": string;
  "host_key_sha256": string;
  "fingerprint_verified": boolean;
  "system_probe": SshSystemProbe | null;
};

export type SshSystemProbe = {
  "os_pretty_name": string;
  "arch": string;
  "cgroup_v2": boolean;
  "systemd_active": boolean;
  "dockerd_present": boolean;
  "iptables_present": boolean;
  "python3_present": boolean;
  "uv_present": boolean;
  "privilege_mode": "root" | "sudo_nopasswd" | "sudo_password" | "unprivileged";
  "free_disk_bytes": number;
  "checks": Array<SshInstallCheck>;
};

export type StackDatabaseHealth = {
  "ready": boolean;
  "installation_id": string | null;
  "business_revision": string | null;
  "application_version": string | null;
};

export type StackHealthView = {
  "status": "healthy" | "degraded";
  "checked_at": string;
  "database": StackDatabaseHealth;
  "worker": StackWorkerHealth;
  "resource_host": StackResourceHostHealth;
  "remote_channel": StackRemoteChannelHealth;
  "engineering_registered": boolean;
  "hub_monitor_configured": boolean;
  "warnings": Array<string>;
};

export type StackRemoteChannelHealth = {
  "target_count": number;
  "online_target_count": number;
  "stale_target_count": number;
};

export type StackResourceHostHealth = {
  "configured": boolean;
  "reachable": boolean;
};

export type StackWorkerHealth = {
  "online": boolean;
  "detail": "lock_active" | "lock_not_held" | "lock_unavailable" | "unsupported_platform";
};

export type StartCandidatePreviewRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "candidate_id": string;
  "binding_id"?: string | null;
  "parameters"?: Record<string, string>;
  "memory_mib"?: number | null;
};

export type StartHumanTestRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "candidate_id": string;
  "tester_id": string;
  "test_config_ref": EngineeringRef;
  "dataset_ref": EngineeringRef;
};

export type StartProjectDeliveryRequest = {
  "source_revision_id"?: string | null;
  "release_id"?: string | null;
  "binding_ids"?: Array<string>;
  "build_args"?: Record<string, string>;
  "source_acceptance_id"?: string | null;
  "stop_after"?: "deploy" | "release";
  "auto_run_acceptance"?: boolean;
};

export type StartReleaseValidationRequest = {
  "build_operation_id": string;
  "source_kind"?: "source_revision" | "task_merge";
  "report_id"?: string | null;
  "source_acceptance_id"?: string | null;
  "expected_project_revision": number;
  "delivery_id"?: string | null;
};

export type StartReviewAgentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "work_item_id": string;
  "candidate_id": string;
  "verification_report_id"?: string | null;
  "session_id"?: string | null;
  "expected_session_version"?: number;
  "model_config_id"?: string | null;
  "model_name"?: string | null;
  "reasoning_effort"?: "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "service_tier"?: string | null;
  "max_output_tokens"?: number | null;
  "human_message"?: string | null;
};

export type StartSourceVerificationRequest = {
  "source_revision_id": string;
  "mode"?: "acceptance" | "commands" | "ai_review";
  "commands"?: Array<string>;
  "prompt"?: string | null;
  "model_config_id"?: string | null;
  "build_args"?: Record<string, string>;
};

export type StartTaskRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
};

export type StartVerificationAgentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "work_item_id": string;
  "candidate_id": string;
  "round_id": string;
  "setup"?: VerificationSetup | null;
  "session_id"?: string | null;
  "expected_session_version"?: number;
  "model_config_id"?: string | null;
  "model_name"?: string | null;
  "reasoning_effort"?: "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "service_tier"?: string | null;
  "max_output_tokens"?: number | null;
  "human_message"?: string | null;
};

export type StopAgentSessionRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "reason"?: string | null;
};

export type StopAgentSessionResult = {
  "command_id": string;
  "task_id": string;
  "session_id": string;
  "code": string;
  "state": "stopped" | "stop_requested" | "already_idle" | "rejected";
  "run_id": string | null;
};

export type SubmitWorkspaceCandidateRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "expected_workspace_revision": number;
  "expected_write_generation": number;
  "kind"?: "candidate";
  "expected_manifest_digest": string;
};

export type SuspendWorkspaceDevelopmentRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_environment_revision": number;
  "action"?: "suspend";
};

export type TargetListItemView = {
  "target_id": string;
  "installation_id": string;
  "physical_host_id": string;
  "executor_instance": string;
  "generation": number;
  "platform": "linux/amd64" | "linux/arm64";
  "docker_identity_kind": "oci_config" | "oci_manifest";
  "supported_steps": Array<string>;
  "capacity": ResourceVector;
  "allocated_capacity": ResourceVector | null;
  "available_capacity": ResourceVector | null;
  "display_host": string | null;
  "ssh_port": number | null;
  "binding_count": number;
  "active_operation_count": number;
  "heartbeat_status": "online" | "stale" | "never_observed";
  "last_observed_at": string | null;
};

export type TargetListView = {
  "items": Array<TargetListItemView>;
};

export type TargetObservation = {
  "observation_id": string;
  "binding_id": string;
  "target_id": string;
  "installation_id": string;
  "executor_instance": string;
  "generation": number;
  "reconciled": boolean;
  "state": EnvironmentState;
  "conflicting_loopback_ports": Array<number>;
  "active_loopback_ports": Array<number>;
  "observed_at": string;
};

export type TargetRegistration = {
  "target_id": string;
  "installation_id": string;
  "physical_host_id": string;
  "executor_instance": string;
  "generation": number;
  "platform": "linux/amd64" | "linux/arm64";
  "docker_identity_kind": "oci_config" | "oci_manifest";
  "supported_steps": Array<string>;
  "capacity": ResourceVector;
  "hard_limits": ResourceVector | null;
  "emergency_enabled": boolean;
};

export type TaskAgentBudgetSummary = {
  "currency": "USD" | "CNY";
  "budget_limit": string | null;
  "known_calculated_cost": string | null;
  "known_billed_cost": string | null;
  "effective_budget_cost": string;
  "remaining_budget": string;
  "unknown_request_count": number;
  "unknown_reserved_cost": string;
};

export type TaskAgentCommandResult = {
  "command_id": string;
  "task_id": string;
  "code": string;
  "state": "queued" | "rejected";
  "session_id": string | null;
  "run_id": string | null;
  "workflow_id": string | null;
};

export type TaskAgentDiff = {
  "workspace_id": string | null;
  "work_item_id": string;
  "files": Array<Record<string, JsonValue>>;
  "truncated": boolean;
};

export type TaskAgentFeeSummary = {
  "scope": "listed_runs";
  "currency": "USD" | "CNY";
  "known_calculated_cost": string | null;
  "known_billed_cost": string | null;
  "unknown_request_count": number;
  "unknown_reserved_cost": string;
  "effective_budget_cost": string;
};

export type TaskAgentHandoffFinding = {
  "severity": "blocking" | "advisory";
  "path": string;
  "line": number;
  "title": string;
  "reason": string;
};

export type TaskAgentHandoffSummary = {
  "reason": string;
  "summary": string;
  "next_action": string;
  "candidate_operation_id": string | null;
  "report_id": string | null;
  "tool_calls": number | null;
  "repeated_feedback_calls": number | null;
  "max_no_progress_calls": number | null;
  "findings": Array<TaskAgentHandoffFinding>;
  "uncovered": Array<string>;
};

export type TaskAgentPolicySummary = {
  "role": "developer" | "subagent_write" | "subagent_readonly" | "verifier" | "reviewer" | "operator" | "deployment_planner";
  "model_config_id": string;
  "model_config_revision": string;
  "model_name": string;
  "api_protocol": "openai_responses" | "openai_chat_completions" | "anthropic_messages";
  "pricing_basis": "custom" | "official_snapshot" | "free" | "unpriced";
  "pricing_currency": "USD" | "CNY" | null;
  "reasoning_effort": "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max" | null;
  "service_tier": string | null;
  "max_output_tokens": number;
};

export type TaskAgentRequestSummary = {
  "request_record_id": string;
  "state": "observed" | "unknown";
  "service_tier": string | null;
  "reserved_cost": string;
  "calculated_cost": string | null;
  "billed_amount": string | null;
  "billed_currency": string | null;
  "observation_revision": number | null;
  "reconciliation_evidence_ref": string | null;
  "model_name": string | null;
  "input_tokens": number | null;
  "cached_input_tokens": number | null;
  "output_tokens": number | null;
  "latency_ms": number | null;
  "created_at": string | null;
};

export type TaskAgentRunDetail = {
  "run_id": string;
  "state": "queued" | "running" | "succeeded" | "failed" | "interrupted";
  "request_count": number;
  "reserved_cost": string;
  "created_at": string;
  "started_at": string | null;
  "deadline_at": string | null;
  "tool_protocol_revision": "named-r7" | "named-subagent-write-r1" | "named-subagent-readonly-r1" | "named-review-r1" | "named-verify-r1" | "operations-tools-r2" | "deployment-tools-r2";
  "reason_code": string | null;
  "handoff_summary": string | null;
  "work_item_id": string;
  "work_item_revision": number;
  "session_id": string;
  "outcome": "tool_requests" | "waiting_condition" | "submitted" | "continue_required" | null;
  "tool_timeline": Array<TaskAgentToolEvent>;
  "requests": Array<TaskAgentRequestSummary>;
  "evidence_refs": Array<EngineeringRef>;
  "handoff": TaskAgentHandoffSummary | null;
  "truncated": boolean;
  "task_id": string;
  "workspace_id": string | null;
  "input_set_ref": EngineeringRef;
  "waits": Array<TaskAgentWait>;
  "operation_ids": Array<string>;
  "verification_report_id": string | null;
};

export type TaskAgentRunSummary = {
  "run_id": string;
  "state": "queued" | "running" | "succeeded" | "failed" | "interrupted";
  "request_count": number;
  "reserved_cost": string;
  "created_at": string;
  "started_at": string | null;
  "deadline_at": string | null;
  "tool_protocol_revision": "named-r7" | "named-subagent-write-r1" | "named-subagent-readonly-r1" | "named-review-r1" | "named-verify-r1" | "operations-tools-r2" | "deployment-tools-r2";
  "reason_code": string | null;
  "handoff_summary": string | null;
  "work_item_id": string;
  "work_item_revision": number;
};

export type TaskAgentSessionSummary = {
  "session_id": string;
  "version": number;
  "state": "idle" | "queued" | "running" | "waiting_input" | "waiting_external" | "paused" | "failed" | "completed";
  "parent_session_id": string | null;
  "session_kind": "primary" | "subagent_write" | "subagent_readonly" | "specialist";
  "title": string | null;
  "work_item_id": string | null;
  "policy": TaskAgentPolicySummary | null;
  "last_activity_at": string | null;
  "last_context_tokens": number | null;
  "last_context_window_tokens": number | null;
  "last_output_tps": number | null;
  "last_metrics": AgentSessionMetrics | null;
  "cumulative_usage": AgentSessionCumulativeUsage | null;
  "runs": Array<TaskAgentRunSummary>;
};

export type TaskAgentSummary = {
  "task_id": string;
  "project_id": string;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_status": "valid" | "needs_review" | "superseded";
  "ordinary_progress_closed": boolean;
  "work_items": Array<TaskAgentWorkItemSummary>;
  "sessions": Array<TaskAgentSessionSummary>;
  "waits": Array<TaskAgentWait>;
  "budget": TaskAgentBudgetSummary;
  "fees": TaskAgentFeeSummary;
  "truncated": boolean;
};

export type TaskAgentToolEvent = {
  "kind": "call" | "return" | "retry";
  "tool_call_id": string;
  "tool_name": string;
  "call_run_id": string;
  "operation_id": string | null;
  "summary": string | null;
  "arguments_summary": string | null;
  "output_summary": string | null;
  "duration_ms": number | null;
  "ok": boolean | null;
};

export type TaskAgentWait = {
  "wait_condition_id": string;
  "from_run_id": string;
  "tool_call_id": string;
  "operation_id": string;
  "state": "waiting" | "satisfied" | "closed";
  "continuation_run_id": string | null;
  "resume_blocked_reason": string | null;
  "required_for_completion": boolean;
  "reply_deadline": string | null;
  "timed_out_at": string | null;
};

export type TaskAgentWorkItemSummary = {
  "work_item_id": string;
  "revision": number;
  "state": "pending" | "ready" | "running" | "blocked" | "submitted" | "accepted" | "failed" | "cancelled";
  "required": boolean;
  "goal": string;
  "owner_session_id": string | null;
  "blocked_reason": string | null;
  "workspace_id": string | null;
  "handoff_id": string | null;
  "handoff_state": "handoff_pending" | "human_owned" | "return_pending" | "agent_owned" | null;
  "materialization_operation_id": string | null;
  "capabilities": WorkItemCapabilities;
  "budget": TaskAgentBudgetSummary;
};

export type TaskAttention = {
  "kind": "paused" | "cancelling" | "failed" | "human_decision" | "human_handoff" | "human_test" | "budget_exhausted" | "rework_limit" | "merge_conflict" | "input_review" | "operation_unknown" | "blocked";
  "code": string;
  "summary": string;
  "next_action": string;
};

export type TaskBlocker = {
  "code": string;
  "object_kind": string;
  "object_id": string | null;
  "environment_id": string | null;
};

export type TaskBudget = {
  "amount": string;
  "currency": "USD" | "CNY";
};

export type TaskCommandResult = {
  "command_id": string;
  "task_id": string;
  "outcome": "created" | "started" | "paused" | "resumed" | "updated" | "completed" | "cancellation_requested" | "cancelled" | "deleted" | "already_completed" | "already_cancelled" | "reconciled" | "rejected" | "blocked" | "input_invalidated" | "impact_archived" | "write_intent_registered" | "reconciliation_requested" | "input_bound" | "work_item_accepted" | "planned" | "ready";
  "code": string;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "completion_report_id": string | null;
  "original_command_id": string | null;
  "workflow_id": string | null;
  "control_purpose": "completion" | "cancellation" | "pause" | null;
  "operation_id": string | null;
  "blockers": Array<TaskBlocker>;
};

export type TaskCompletionReport = {
  "report_id": string;
  "task_id": string;
  "completion_command": TaskControlCommand;
  "committed_version": number;
  "committed_control_revision": number;
  "committed_at_utc": string;
  "basis": CompletionBasis;
};

export type TaskControlCommand = {
  "envelope": CommandEnvelope;
  "request": TaskControlRequest;
};

export type TaskControlRequest = {
  "action": "complete_task" | "cancel_task";
  "expected_control_revision": number;
  "expected_input_validity_revision": number | null;
  "cancel_reason": string | null;
};

export type TaskCreateRejection = {
  "command_id": string;
  "project_id": string;
  "outcome"?: "rejected";
  "code": string;
  "blockers"?: Array<TaskBlocker>;
};

export type TaskDeclaration = {
  "title": string;
  "goal": string;
  "requirement_ref": EngineeringRef;
  "acceptance_assets_ref": EngineeringRef;
  "source_ref": EngineeringRef;
  "source_prefix": string | null;
  "target_branch": string | null;
  "budget": TaskBudget;
  "resource_scope_ref": EngineeringRef;
  "human_test_policy_ref": EngineeringRef;
  "workflow": TaskWorkflowPolicy;
};

export type TaskMergeQueueView = {
  "entries": Array<MergeQueueEntry>;
  "candidates": Array<CandidateSnapshot>;
  "selected_report_id": string | null;
  "selected_build_operation_id": string | null;
  "has_more_entries": boolean;
  "has_more_candidates": boolean;
};

export type TaskPage = {
  "items": Array<TaskSummaryItem>;
  "next_cursor": string | null;
  "total_count": number;
};

export type TaskReworkView = {
  "task_id": string;
  "issues": Array<ReworkIssueView>;
};

export type TaskSummaryItem = {
  "task_id": string;
  "project_id": string;
  "title": string;
  "pinned": boolean;
  "pinned_at": string | null;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_status": "valid" | "needs_review" | "superseded";
  "ordinary_progress_closed": boolean;
  "delivery_id": string | null;
  "source_id": string | null;
  "source_branch": string | null;
  "target_branch": string | null;
  "stage": "starting" | "planning" | "developing" | "awaiting_reply" | "composing" | "verifying" | "merging" | "completing" | "preparing_release" | "needs_attention" | "done" | null;
  "attention": TaskAttention | null;
  "workflow": TaskWorkflowPolicy;
  "workflow_stages": Array<"start" | "develop" | "verify" | "merge" | "release" | "deploy">;
  "cancellation": CancellationIntent | null;
  "work_item_count": number;
  "subagent_count": number;
  "active_subagent_count": number;
  "changed_files_count": number;
  "lines_added": number;
  "lines_removed": number;
  "created_at": string;
  "updated_at": string;
};

export type TaskView = {
  "task_id": string;
  "project_id": string;
  "delivery_id": string | null;
  "title": string;
  "pinned": boolean;
  "pinned_at": string | null;
  "state": "draft" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "declaration": TaskDeclaration;
  "latest_composition": CompositionView | null;
  "cancellation": CancellationIntent | null;
  "completion_report_id": string | null;
  "input_status": "valid" | "needs_review" | "superseded";
  "ordinary_progress_closed": boolean;
  "stage": "starting" | "planning" | "developing" | "awaiting_reply" | "composing" | "verifying" | "merging" | "completing" | "preparing_release" | "needs_attention" | "done";
  "attention": TaskAttention | null;
  "work_items": Array<WorkItemView>;
  "blockers": Array<TaskBlocker>;
};

export type TaskWorkflowPolicy = {
  "mode": "full" | "code_only";
  "after_code": "merge" | "keep_candidate";
  "run_build": boolean;
  "run_acceptance": boolean;
  "release_mode": "inherit" | "manual" | "pack_only" | "deploy";
  "deployment_binding_ids": Array<string> | null;
};

export type TestModelConfigRequest = {
  "api_protocol"?: "openai_responses" | "openai_chat_completions" | "anthropic_messages";
  "base_url": string;
  "auth_mode"?: "secret_store" | "none";
  "api_key"?: string | null;
  "config_id"?: string | null;
  "secret_version_id"?: string | null;
  "model_name"?: string | null;
  "request_options"?: ModelRequestOptions;
  "verify_inference"?: boolean;
  "timeout_seconds"?: number;
};

export type TriggerSampleRef = {
  "kind": "probe" | "container" | "drift";
  "policy_id": string | null;
  "probe_key": string | null;
  "sequence": number | null;
  "scheduled_at": string | null;
  "observed_at": string;
  "observation_id": string | null;
  "drift_id": string | null;
};

export type UpdateGitPushConfigRequest = {
  "expected_project_revision": number;
  "auto_push_on_merge"?: boolean;
  "repository_url"?: string | null;
  "remote_branch"?: string | null;
  "credential_id"?: string | null;
};

export type UpdateProjectAutomationRequest = {
  "expected_project_revision": number;
  "automation": ProjectAutomationSettings;
};

export type UpdateSessionMessageRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "content"?: string | null;
  "mode"?: "steer" | "queue" | null;
  "interrupt_streaming"?: boolean | null;
  "model_override"?: SessionModelOverride | null;
};

export type UpdateTaskMetadataRequest = {
  "expected_version": number;
  "title"?: string | null;
  "pinned"?: boolean | null;
};

export type UpsertModelConfigRequest = {
  "config_id": string;
  "expected_revision"?: number | null;
  "display_name": string;
  "api_protocol"?: "openai_responses" | "openai_chat_completions" | "anthropic_messages";
  "base_url": string;
  "auth_mode"?: "secret_store" | "none";
  "secret_version_id"?: string | null;
  "request_options"?: ModelRequestOptions;
  "models": Array<CustomModelSpec>;
  "default_model_name": string;
  "enabled"?: boolean;
  "set_as_default"?: boolean;
};

export type VerificationCheckResult = {
  "check_id": string;
  "kind": "command" | "http" | "custom";
  "status": "passed" | "failed" | "skipped" | "error";
  "summary": string;
  "exit_code": number | null;
  "http_status": number | null;
  "duration_ms": number | null;
  "stdout_tail": string | null;
  "stderr_tail": string | null;
};

export type VerificationEnvironmentListView = {
  "items": Array<VerificationEnvironmentView>;
};

export type VerificationEnvironmentView = {
  "reference": EngineeringRef;
  "description": string;
  "support_scope": Array<string>;
  "source_id": string;
  "observed_at_utc": string;
};

export type VerificationListView = {
  "items": Array<VerificationSummaryItem>;
};

export type VerificationPhase = {
  "phase_id": string;
  "project_id": string;
  "task_id": string;
  "candidate_id": string;
  "round_id": string;
  "phase": string;
  "setup_evidence_ref": EngineeringRef;
  "asset_bundle_digest": string;
  "passed_check_ids": Array<string>;
  "failed_check_ids": Array<string>;
  "checks": Array<VerificationCheckResult>;
  "failure_detail": string | null;
  "integrity_errors": Array<string>;
  "exit_code": number | null;
  "output_digest": string | null;
  "stdout_tail": string | null;
  "stderr_tail": string | null;
  "observed_at": string;
};

export type VerificationReport = {
  "schema_revision": "verification-r2";
  "report_id": string;
  "project_id": string;
  "task_id": string;
  "candidate_id": string;
  "build_operation_id": string;
  "round_id": string;
  "source_input_set_ref": EngineeringRef;
  "source_ref": EngineeringRef;
  "input_set": InputSet;
  "control_revision": number;
  "input_validity_revision": number;
  "acceptance_assets_ref": EngineeringRef;
  "asset_bundle_digest": string;
  "expected_check_ids": Array<string>;
  "passed_check_ids": Array<string>;
  "failed_check_ids": Array<string>;
  "missing_check_ids": Array<string>;
  "integrity_errors": Array<string>;
  "phases": Array<VerificationPhase>;
  "evidence": EvidenceRecord;
};

export type VerificationSelection = {
  "command_id": string;
  "task_id": string;
  "version": number;
  "report_id": string;
};

export type VerificationSetup = {
  "phase": string;
  "base_url": string;
  "setup_evidence_ref": EngineeringRef;
};

export type VerificationSummaryItem = {
  "report_id": string;
  "candidate_id": string;
  "round_id": string;
  "result": "passed" | "failed" | "unknown" | "not_run";
  "applicability": "valid" | "needs_review";
  "usable": boolean;
  "reason_code": string;
  "evidence_ref": EngineeringRef;
  "passed_count": number;
  "failed_count": number;
  "observed_at": string;
};

export type VerificationView = {
  "report": VerificationReport;
  "evidence_ref": EngineeringRef;
  "applicability": "valid" | "needs_review";
  "usable": boolean;
  "reason_code": string;
};

export type VerifiedDeploymentChange = {
  "path": string;
  "reason": string;
  "content": string;
  "base_digest": string | null;
  "diff": string;
};

export type VerifiedDeploymentHandoff = {
  "summary": string;
  "findings": Array<DeploymentFinding>;
  "proposed_changes": Array<VerifiedDeploymentChange>;
  "required_inputs": Array<DeploymentRequiredInput>;
  "questions": Array<DeploymentQuestion>;
  "unsupported": Array<DeploymentFinding>;
  "checks_to_repeat": Array<string>;
  "missing_files": Array<string>;
  "observed_refs": Array<string>;
};

export type WorkItemCapabilities = {
  "task_id": string;
  "work_item_id": string;
  "work_item_revision": number;
  "authorization_revision": number;
  "prerequisites": Array<WorkItemPrerequisite>;
  "managed_source": WorkItemCapability;
  "build": WorkItemCapability;
  "build_candidate_mutable_paths": Array<string>;
  "project_descriptor_kind": string | null;
  "declared_test_suites": Array<string>;
  "declared_lint_targets": Array<string>;
  "formal_preview": WorkItemCapability;
  "human_test": WorkItemCapability;
  "human_test_skip_allowed": boolean | null;
};

export type WorkItemCapability = {
  "available": boolean;
  "reason": string;
  "gate_phase": "none" | "start" | "completion";
  "evidence_refs": Array<EngineeringRef>;
  "runner_evidence_ref": string | null;
  "policy_ref": EngineeringRef | null;
};

export type WorkItemPrerequisite = {
  "kind": "contract" | "artifact" | "integration" | "environment";
  "subject_ref": EngineeringRef;
  "evidence_ref": EngineeringRef;
};

export type WorkItemView = {
  "work_item_id": string;
  "revision": number;
  "state": "pending" | "ready" | "running" | "blocked" | "submitted" | "accepted" | "failed" | "cancelled";
  "required": boolean;
  "goal": string;
  "blocked_reason": string | null;
  "accepted_input_set_ref": EngineeringRef | null;
  "owner_session_id": string | null;
  "waiting_for": Array<string>;
  "submitted_candidate_id": string | null;
  "dependency_candidates": Record<string, string>;
};

export type WorkspaceBinding = {
  "workspace_id": string;
  "project_id": string;
  "task_id": string;
  "work_item_id": string;
  "owner_user_id": string;
  "source_id": string;
  "source_revision": number;
  "source_revision_id": string;
  "base_commit": string;
  "workspace_revision": number;
  "write_generation": number;
};

export type WorkspaceChange = {
  "path": string;
  "kind": "added" | "modified" | "deleted";
  "before": WorkspaceFile | null;
  "after": WorkspaceFile | null;
};

export type WorkspaceCommandResult = {
  "command_id": string;
  "task_id": string;
  "kind": "create" | "materialize" | "mutate" | "candidate";
  "outcome": "created" | "accepted" | "rejected";
  "code": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "workspace_id": string | null;
  "binding": WorkspaceBinding | null;
  "operation_id": string | null;
  "request_digest": string | null;
};

export type WorkspaceDevelopmentCommandResult = {
  "command_id": string;
  "task_id": string;
  "workspace_id": string;
  "action": "prepare" | "suspend" | "resume" | "reset_data" | "dispose";
  "outcome": "accepted" | "rejected";
  "code": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "environment_id": string | null;
  "operation_id": string | null;
  "request_digest": string | null;
  "environment_revision": number | null;
};

export type WorkspaceDevelopmentEnvironmentListView = {
  "items": Array<WorkspaceDevelopmentEnvironmentView>;
};

export type WorkspaceDevelopmentEnvironmentObservation = {
  "schema_revision": "workspace-development-observation-r1";
  "environment_id": string;
  "operation_id": string;
  "request_digest": string;
  "profile_revision": "compose-dev-r1" | "container-dev-r1";
  "binding": WorkspaceBinding;
  "storage_ref": DevelopmentStorageRef;
  "source_manifest_digest": string;
  "services": Array<string>;
  "dev_image": string | null;
  "setup_commands": Array<Array<string>>;
  "migration_revision": string | null;
  "data_revision": string | null;
  "data_generation": number;
  "state": "preparing" | "ready" | "suspended" | "failed" | "disposed";
  "runtime_fact": WorkspaceDevelopmentRuntimeFact | null;
  "health_probe": WorkspaceDevelopmentProbeFact | null;
  "ready_probe": WorkspaceDevelopmentProbeFact | null;
  "stop_fact": WorkspaceDevelopmentStopFact | null;
  "failure_code": string | null;
};

export type WorkspaceDevelopmentEnvironmentView = {
  "environment_id": string;
  "workspace_id": string;
  "binding": WorkspaceBinding;
  "profile_revision": "compose-dev-r1" | "container-dev-r1";
  "environment_revision": number;
  "state": "preparing" | "ready" | "suspended" | "failed" | "disposed";
  "services": Array<string>;
  "data_revision": string | null;
  "data_generation": number;
  "pending_operation_ids": Array<string>;
  "latest_observation": WorkspaceDevelopmentEnvironmentObservation | null;
  "created_at": string | null;
  "updated_at": string | null;
};

export type WorkspaceDevelopmentOperationView = {
  "result": WorkspaceDevelopmentCommandResult;
  "accepted_environment_revision": number;
  "operation_state": "pending" | "unknown" | "succeeded" | "failed";
  "accepted_at": string;
  "closed_at": string | null;
  "observation": WorkspaceDevelopmentEnvironmentObservation | null;
};

export type WorkspaceDevelopmentProbeFact = {
  "probe_revision": "generic-dev-probes-r1";
  "path": string;
  "service": string | null;
  "outcome": "passed" | "failed" | "unknown";
  "response_digest": string;
  "process_id": string;
  "runner": WorkspaceDevelopmentRunnerIdentity;
  "binding": WorkspaceBinding;
  "source_manifest_digest": string;
  "observed_migration_revision": string | null;
};

export type WorkspaceDevelopmentRunnerIdentity = {
  "trust_source": "authenticated_dev_runner";
  "runner_id": string;
  "runner_generation": number;
  "observation_id": string;
  "observation_digest": string;
  "observed_at": string;
};

export type WorkspaceDevelopmentRuntimeFact = {
  "status": "running" | "stopped" | "unknown";
  "process_id": string | null;
  "runner": WorkspaceDevelopmentRunnerIdentity;
  "binding": WorkspaceBinding;
  "source_manifest_digest": string;
};

export type WorkspaceDevelopmentStopFact = {
  "outcome": "confirmed_stopped" | "still_running" | "unknown";
  "process_id": string | null;
  "runner": WorkspaceDevelopmentRunnerIdentity;
  "binding": WorkspaceBinding;
};

export type WorkspaceEditorRequest = {
  "path"?: string | null;
};

export type WorkspaceEditorView = {
  "input_set_ref": EngineeringRef;
  "binding": WorkspaceBinding;
  "manifest_digest": string;
  "file": WorkspaceFile | null;
  "content_utf8": string | null;
};

export type WorkspaceFile = {
  "path": string;
  "mode": "100644" | "100755";
  "size_bytes": number;
  "content_digest": string;
};

export type WorkspaceFiles = {
  "binding": WorkspaceBinding;
  "operation_id": string;
  "storage_id": string;
  "manifest_digest": string;
  "file_count": number;
  "total_bytes": number;
};

export type WorkspaceHandoffInputConfirmationRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "returned_snapshot": CandidateSnapshot;
};

export type WorkspaceHandoffInputConfirmationResult = {
  "command_id": string;
  "task_id": string;
  "handoff_id": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "input_status": "valid";
  "returned_snapshot_digest": string;
};

export type WorkspaceHandoffRecord = {
  "handoff_id": string;
  "workspace_id": string;
  "task_id": string;
  "human_user_id": string;
  "reason": string;
  "state": "handoff_pending" | "human_owned" | "return_pending" | "agent_owned";
  "takeover_spec": CandidateFreezeSpec;
  "return_spec": CandidateFreezeSpec | null;
  "baseline": CandidateFreezeReceipt | null;
  "returned": CandidateFreezeReceipt | null;
  "changes": Array<WorkspaceChange>;
  "created_at": string;
};

export type WorkspaceHandoffRequest = {
  "expected_version": number;
  "expected_control_revision": number;
  "expected_input_validity_revision": number;
  "input_set_ref": EngineeringRef;
  "expected_workspace_revision": number;
  "expected_write_generation": number;
  "action": "takeover" | "return";
  "expected_manifest_digest": string;
  "reason": string;
  "handoff_id"?: string | null;
};

export type WorkspaceHandoffResult = {
  "command_id": string;
  "version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "handoff": WorkspaceHandoffRecord;
};

export type WorkspaceMutationReceipt = {
  "schema_revision": "workspace-file-operation-r1";
  "operation_id": string;
  "request_digest": string;
  "binding": WorkspaceBinding;
  "materialization_operation_id": string;
  "action": "write" | "delete";
  "path": string;
  "outcome": "applied" | "not_applied";
  "before_file": WorkspaceFile | null;
  "after_file": WorkspaceFile | null;
  "before_manifest_digest": string;
  "after_manifest_digest": string;
  "observed_at": string;
};

export type WorkspaceMutationUpload = {
  "request": MutateWorkspaceFileRequest;
  "content_utf8"?: string | null;
};

export type WorkspaceOperationRegistration = {
  "operation_id": string;
  "request_digest": string;
  "receipt_digest": string;
  "receipt": WorkspaceFiles | WorkspaceMutationReceipt | CandidateFreezeReceipt;
  "applicable": boolean;
  "binding_after": WorkspaceBinding;
  "registered_task_version": number;
};

export type WorkspaceOperationView = {
  "result": WorkspaceCommandResult;
  "accepted_at": string;
  "state": "accepted" | "registered";
  "registration": WorkspaceOperationRegistration | null;
};

export type WorkspaceQuickEditRequest = {
  "action": "write" | "mkdir" | "rename" | "delete";
  "path": string;
  "new_path"?: string | null;
  "content_utf8"?: string | null;
  "expected_workspace_revision"?: number | null;
};

export type WorkspaceQuickEditResult = {
  "workspace_id": string;
  "workspace_revision": number;
  "write_generation": number;
  "changed_paths": Array<string>;
  "mode": "quick_edit" | "human_owned";
};

export type WorkspaceRecord = {
  "schema_revision": "workspace-records-r1";
  "binding": WorkspaceBinding;
  "binding_digest": string;
  "files": WorkspaceFiles | null;
  "files_digest": string | null;
  "created_by_command_id": string;
  "authorization_decision_id": string;
  "created_at": string;
};

export type WorkspaceView = {
  "workspace": WorkspaceRecord;
  "task_version": number;
  "control_revision": number;
  "input_validity_revision": number;
  "work_item_revision": number;
  "work_item_state": string;
  "pending_operation_ids": Array<string>;
};

// 常用端点响应别名

export type AgentSummary = TaskAgentSummary;

export type AgentRunDetail = TaskAgentRunDetail;

export type ProjectActions = ActionsOverview;
