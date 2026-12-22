import type { ProjectInbox as GeneratedProjectInbox } from "./agent-contract.generated";

export type Json = Record<string, unknown>;
export type ProjectInbox = GeneratedProjectInbox;
export type InboxPipelineItem = NonNullable<ProjectInbox["running_pipelines"]>[number];
export type InboxPendingApproval = NonNullable<ProjectInbox["pending_approvals"]>[number];
export type InboxConfigNeeded = NonNullable<ProjectInbox["config_needed"]>[number];
export type InboxIncidentAction = NonNullable<ProjectInbox["incident_actions"]>[number];
export type InboxTaskAttention = NonNullable<ProjectInbox["task_attentions"]>[number];
export type InboxHumanTest = NonNullable<ProjectInbox["human_tests"]>[number];
export type MissingParameterSlot = NonNullable<InboxConfigNeeded["missing_parameters"]>[number];
export type MissingSecretSlot = NonNullable<InboxConfigNeeded["missing_secret_slots"]>[number];

export interface ProjectAutomationSettingsView {
  project_id: string;
  project_revision: number;
  automation: ProjectAutomationSettings;
}

export interface PrepareDeploymentResult {
  command_id: string;
  project_id: string;
  binding_id: string;
  release_id: string;
  outcome: "planned" | "config_needed" | "rejected";
  code: string;
  config_revision_id: string | null;
  plan_id: string | null;
  plan_digest: string | null;
  readiness: DeploymentReadiness | null;
  missing_parameters: MissingParameterSlot[];
  missing_secret_slots: MissingSecretSlot[];
  available_secret_refs: string[];
}
export interface Identity { user_id: string; display_name: string; session_id: string; expires_at: string }
export type CollaborationMode = "single" | "multi";
export interface ProjectAutomationSettings {
  default_budget_amount: string;
  default_budget_currency: "USD" | "CNY";
  default_collaboration_mode: CollaborationMode;
  max_auto_continue_rounds: number;
  max_auto_rework_attempts: number;
  incident_investigation_budget_amount: string;
  default_deployment_binding_ids: string[];
}
export interface Project {
  project_id: string; name: string; revision: number; permission_revision: number; policy_revision: number;
  automation?: ProjectAutomationSettings;
}
export interface Blocker { code: string; object_kind: string; object_id: string | null }
export interface WorkAssignment {
  key: string; deliverable: string; writable_paths: string[]; depends_on: string[];
  budget_limit: string | null; base_commit: string; plan_revision: number; contract: string; contract_revision: number;
  confirmed_by: string; command_id: string; transferred_to: string | null;
  reply_timeout_minutes: number; rework_limit: number;
}
export interface RequirementChange {
  profile: "title" | "body" | "keyword" | "copy-initial" | "copy-revised" | "migration-initial" | "migration-revised";
  goal: string; contract: string;
  changes: { key: string; action: "modify" | "recheck" | "unchanged"; goal: string }[];
}
export interface WorkItem {
  work_item_id: string; revision: number; state: string; required: boolean;
  goal: string; blocked_reason: string | null; accepted_input_set_ref: EngineeringRef | null;
  assignment: WorkAssignment | null; waiting_for: string[]; owner_session_id: string | null;
  submitted_candidate_id: string | null; dependency_candidates: Record<string, string>;
}
export interface CompositionView {
  operation_id: string; state: "queued" | "ready" | "blocked"; code: string; workspace_id: string;
  input_validity_revision: number; contract_revision: number; base_commit: string;
  sources: {
    key: string; work_item_id: string; workspace_id: string; owner_session_id: string | null;
    candidate_id: string; candidate_commit: string; plan_revision: number; contract_revision: number;
  }[];
  candidate_id: string | null; candidate_commit: string | null;
  file_owners: Record<string, string>;
  conflict_path: string | null; conflict_owners: string[];
}
export type TaskStage =
  | "starting" | "planning" | "developing" | "composing" | "verifying"
  | "merging" | "completing" | "preparing_release" | "needs_attention" | "done";
export type TaskAttentionKind =
  | "paused" | "cancelling" | "failed" | "human_decision" | "human_handoff"
  | "human_test" | "budget_exhausted" | "rework_limit" | "merge_conflict"
  | "input_review" | "operation_unknown" | "blocked";
export interface TaskAttention {
  kind: TaskAttentionKind;
  code: string;
  summary: string;
  next_action: string;
}
export interface Task {
  task_id: string; project_id: string; state: string; version: number; control_revision: number;
  input_validity_revision: number; input_status: string; ordinary_progress_closed: boolean;
  is_internal?: boolean; collaboration_mode?: CollaborationMode;
  stage?: TaskStage; attention?: TaskAttention | null;
  declaration: { title: string; goal: string; budget: { amount: string; currency: string }; acceptance_assets_ref: EngineeringRef };
  cancellation: Json | null; completion_report_id: string | null; blockers: Blocker[];
  latest_requirement_change: (RequirementChange & {
    input_revision: number; previous_goal: string; confirmed_at: string; confirmed_by: string;
  }) | null;
  latest_composition: CompositionView | null;
  work_items: WorkItem[];
}
export interface PrincipalRef { kind: string; subject_id: string }
export interface HumanTestCompletionFact {
  policy_ref: EngineeringRef; is_completion_gate: boolean; policy_current: boolean; skip_allowed: boolean;
  session_id: string | null; conclusion: "passed" | "changes_requested" | "skipped" | null;
  concluded_by: PrincipalRef | null; concluded_at_utc: string | null;
  conclusion_evidence_ref: EngineeringRef | null; authorized_human_conclusion: boolean;
  applicable_to_final_input: boolean; skip_reason: string | null;
}
export interface TaskCompletionReport {
  report_id: string; task_id: string; committed_version: number; committed_control_revision: number;
  committed_at_utc: string; completion_command: Json;
  basis: {
    requirement_ref: EngineeringRef; acceptance_assets_ref: EngineeringRef;
    final_candidate_ref: EngineeringRef; integrated_source_ref: EngineeringRef;
    input_set_ref: EngineeringRef; input_validity_revision: number;
    required_check_ids: string[]; required_evidence_refs: EngineeringRef[];
    human_test: HumanTestCompletionFact;
  };
}
export interface VerificationPhase {
  phase_id: string; project_id: string; task_id: string; candidate_id: string; round_id: string;
  phase: "baseline" | "seed" | "verify-persisted" | "not-ready" | "site" | "node-pair";
  failure_detail?: string | null;
  setup_evidence_ref: EngineeringRef; asset_bundle_digest: string;
  passed_check_ids: string[]; failed_check_ids: string[]; integrity_errors: string[];
  exit_code: number | null; output_digest: string | null; observed_at: string;
}
export interface VerificationReport {
  schema_revision: string; report_id: string; project_id: string; task_id: string;
  candidate_id: string; build_operation_id: string; round_id: string;
  source_input_set_ref: EngineeringRef; source_ref: EngineeringRef;
  input_set: { input_set_id: string; references: EngineeringRef[]; set_digest: string };
  control_revision: number; input_validity_revision: number;
  acceptance_assets_ref: EngineeringRef; asset_bundle_digest: string;
  expected_check_ids: string[]; passed_check_ids: string[]; failed_check_ids: string[];
  missing_check_ids: string[]; integrity_errors: string[];
  phases: VerificationPhase[];
  evidence: {
    evidence_id: string; subject_ref: EngineeringRef; input_set_ref: EngineeringRef;
    method_ref: EngineeringRef; environment_ref: EngineeringRef;
    result: "passed" | "failed" | "unknown" | "not_run";
    observed_at: string; support_scope: string[];
  };
}
export interface VerificationView {
  report: VerificationReport; evidence_ref: EngineeringRef;
  applicability: "valid" | "needs_review"; usable: boolean; reason_code: string;
}
export interface FixedCandidateView {
  record: {
    schema_revision: string; candidate_id: string; command_id: string;
    project_id: string; task_id: string; task_version: number;
    control_revision: number; input_validity_revision: number;
    source_input_set_ref: EngineeringRef; build_operation_id: string;
    input_set: { input_set_id: string; references: EngineeringRef[]; set_digest: string };
    environment_ref: EngineeringRef;
    evidence: { scope: string; evidence_ref: EngineeringRef; subject_ref: EngineeringRef }[];
    created_at: string;
  };
  applicability: { applicability: string; reason_code?: string; evidence_id?: string; [key: string]: unknown }[];
}
export interface CandidateSnapshot {
  candidate_id: string; storage_id: string; manifest_digest: string;
  candidate_commit: string; parent_commit: string; freeze_operation_id: string;
  binding: {
    workspace_id: string; project_id: string; task_id: string; work_item_id: string;
    source_id: string; source_revision: number; workspace_revision: number; write_generation: number;
    owner_user_id: string; base_commit: string;
  };
  [key: string]: unknown;
}
export interface MergeQueueEntry {
  entry_id: string; command_id: string; project_id: string; task_id: string;
  version: number; control_revision: number; input_validity_revision: number;
  source_input_set_ref: EngineeringRef; source: Json; candidate: CandidateSnapshot;
  state: "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn";
  attempt_id: string; review_id: string | null; verification_report_id: string | null;
  apply_command_id: string | null; created_at: string;
}
export interface IntegrationAttempt {
  attempt_id: string; entry_id: string; project_id: string; task_id: string;
  base_commit: string; candidate_commit: string; state: "prepared" | "conflict";
  snapshot: CandidateSnapshot | null; changed_paths: string[]; conflict_paths: string[];
  conflict_paths_truncated: boolean; reason_code: string | null;
}
export interface IntegrationReview {
  review_id: string; entry_id: string; attempt_id: string; integrated_commit: string;
  input_set_ref: EngineeringRef; verification_report_id: string;
  conclusion: "approved" | "changes_requested"; reason: string;
  reviewed_by: PrincipalRef; authorization_decision_id: string; reviewed_at: string;
}
export interface MergeQueueView {
  entry: MergeQueueEntry; attempt: IntegrationAttempt | null; review: IntegrationReview | null;
  composition: CompositionView | null; eligible_report_ids: string[];
}
export interface AgentDiff {
  workspace_id: string | null; work_item_id: string; truncated: boolean;
  files: { path: string; patch: string | null; binary: boolean; truncated: boolean; reason_code: string | null }[];
}
export interface EngineeringRef {
  kind: string; object_id: string; revision: string; authority: string | null;
  digest: string | null; digest_algorithm: string | null;
}
export interface HumanTestOptions {
  candidates: { candidate_id: string; label: string; test_config_ref: EngineeringRef; dataset_ref: EngineeringRef }[];
  tester_id: string | null;
  unavailable_reason: string | null;
  skip_allowed: boolean;
}
export interface HumanTestSession {
  session_id: string; round_id: string; revision: number; task_version: number; control_revision: number;
  input_validity_revision: number; candidate_id: string; candidate_ref: EngineeringRef;
  final_input_set_ref: EngineeringRef; policy_ref: EngineeringRef; test_config_ref: EngineeringRef;
  dataset_ref: EngineeringRef; policy: { is_completion_gate: boolean; skip_allowed: boolean };
  tester: { kind: "human"; subject_id: string }; environment_id: string | null;
  state: "preparing" | "awaiting_human" | "testing" | "completed" | "expired" | "cancelled";
  preparation_reason: string | null; ready_at: string | null; expires_at: string | null;
  last_human_activity_at: string | null; idle_warning_at: string | null; renewed_at: string | null;
  feedback: { summary: string; steps: string | null; expected: string | null; actual: string | null } | null;
  conclusion: { conclusion: "passed" | "changes_requested" | "skipped"; concluded_at_utc: string;
    concluded_by: { subject_id: string }; skip_reason: string | null } | null;
}
export interface HumanTestEnvironment {
  environment_id: string; purpose: string; state: string; actual_revision: string | null;
  resource_reservation_id: string | null; expires_at: string | null; reason: string | null;
  revocation_status: string | null;
  my_authorization_id: string | null;
  my_access: "pending_redemption" | "redeemed" | "expired" | "revoking" | null;
  management_start_url?: string | null;
  entry_origin?: string | null;
  client_route?: "browser_windows_edge" | "browser_linux_chromium" | "external_windows_edge" |
    "external_linux_chromium" | "tauri_windows_webview2" | "tauri_linux_webkitgtk" | null;
}
export interface DeliveryObject {
  kind: "release" | "configuration" | "environment" | "plan"; object_id: string; digest: string;
  revision: number; binding_id?: string | null; release_id: string | null; config_revision_id: string | null;
  target_id: string | null; operation_id: string | null; approved: boolean; status?: string | null;
}
export interface ReleaseListItem {
  object_id: string;
  digest: string;
  value: {
    release_id: string;
    project_id: string;
    task_id: string;
    source_commit: string;
    [key: string]: unknown;
  };
}
export interface ReleaseListView {
  items: ReleaseListItem[];
}
export interface Snapshot {
  schema_revision: "p1-sync-r1"; stream_id: string; cursor: number; captured_at: string;
  project: Project; tasks: Task[]; objects: DeliveryObject[]; tombstones: string[];
  available_actions: string[];
}
export interface DomainObject { object_id: string; digest: string; value: Json }
export interface DeploymentStep {
  step_id: string; kind: string; max_runtime_seconds: number; stop_mode: string; on_failure: string;
  result_query_ref: string; input_ref: string; input_digest: string;
  preconditions_digest: string; postconditions_digest: string;
}
export interface DeploymentStepProgress {
  step_id: string;
  status: "not_started" | "permit_issued" | "running" | "succeeded" | "failed_known" | "unknown";
  reason_code: string | null; observed_at: string | null;
}
export interface RemoteCloseoutReceipt {
  schema_revision: "p1-archive-closeout-r2"; scope: "first_install_before_runtime" | "upgrade_before_runtime";
  operation_id: string; plan_digest: string; binding_id: string; target_id: string; installation_id: string;
  executor_instance: string; generation: number; environment_revision: number;
  fence_digest: string; ledger_facts_digest: string; physical_evidence_digest: string;
  closed_grant_ids: string[]; started_step_ids: string[]; retained_resources: ResourceVector;
  old_start_paths_closed: true; processes_stopped: boolean; runtime_objects_absent: boolean; observed_at: string;
  retained_state_digest: string | null; stopped_before_migration: boolean;
}
export interface DeploymentReadiness {
  plan_id: string; plan_digest: string; checked_at: string; ready: boolean;
  checks: {
    kind: "https" | "archive" | "resources" | "configuration" | "callback" | "plan";
    code: string; passed: boolean; detail: string; role: string | null;
  }[];
}
export interface DeploymentConfiguration {
  config_revision_id: string;
  parameters: Record<string, string>; secret_refs: Record<string, string>;
}
export interface DeploymentState extends Json {
  environment_revision: number; release_id: string | null; config_revision_id: string | null;
  database_revision: string | null; unregistered_resources: string[];
  services: Record<string, {
    state: "running" | "stopped"; loaded_image_id: string; manifest_digest: string | null;
    config_digest: string | null; release_id?: string; config_revision_id?: string; operation_id?: string;
  }>;
}
export type ProbeCoverage = "missing" | "current" | "stale";
export interface EnvironmentView extends Json {
  object_id: string; digest: string; value: Deployment["plan"]["value"]["binding"];
  environment_revision: number; config_revision: number; active_operation_id: string | null;
  observation: {
    observed_at: string; executor_instance: string; generation: number; reconciled: boolean;
    state: DeploymentState; available_secret_refs: string[];
  } | null;
  observation_state_digest: string | null; observation_status: Deployment["observation_status"];
  reported_recently: boolean;
  probe_coverage: { containers: Deployment["observation_status"]; internal_http: ProbeCoverage; external_http: ProbeCoverage };
}
export interface Deployment extends Json {
  node_runner_id: string | null;
  plan: DomainObject & { value: {
    project_id: string; release_id: string; start_before: string; max_runtime_seconds: number;
    health_window_seconds: number; on_disconnect: string; compensation: string;
    binding: { binding_id: string; environment_id: string; target_id: string; installation_id: string; namespace: string };
    expected_state: DeploymentState; expected_state_digest: string;
    recovery_of?: string;
    configuration: Json & { configuration: DeploymentConfiguration };
    normalized_spec: Json; steps: DeploymentStep[];
    step_inputs: Record<string, Json> & {
      service_update: { expected_loaded_image_ids: Record<string, string>; order: string[]; downtime_services: string[] };
      health_verify: {
        database_revision: string | null; entry_service: string; database_service?: string; migration_service?: string;
        http_probes: { service: string; port: number; path: string; expected_status: number }[];
      };
    };
  } };
  approval: {
    approval_id: string; approver_user_id: string; approved_at: string; expires_at: string; operation_id: string;
  } | null;
  operation_id: string | null;
  status: "approval_pending" | "awaiting_remote_agent" | "execution_registered" | "needs_reconciliation"
    | "failed_known" | "partially_applied" | "succeeded" | "closeout_pending" | "closed_retained";
  control_revision: number | null; cancellation_status: "cancel_requested" | "stopped" | null;
  observed_state: DeploymentState | null; observed_at: string | null; observed_state_digest: string | null;
  recovery_release_ids: string[];
  environment_revision: number; execution_revision: number | null; observed_environment_revision: number | null;
  observation_status: "missing" | "current" | "stale" | "unknown";
  step_progress: DeploymentStepProgress[];
  closeout_receipt_digest: string | null; closeout_receipt: RemoteCloseoutReceipt | null;
  latest_readiness?: DeploymentReadiness | null;
}
export interface HubRequest { method: "GET" | "POST"; route: string; body?: Json; idempotency_key?: string }
export interface PendingCommand extends HubRequest { generation: string }
export interface Connected { identity: Identity; generation: string }
export interface CommandReceipt { command_id: string; idempotency_key: string; status: number; result: Json }
export interface CommandRejection { idempotency_key: string; status: number; code: string; result: Json }
export interface HttpReply { status: number; body: Json; receipt: null }
export type Reply = HttpReply | { receipt: CommandReceipt } | { rejection: CommandRejection };
export interface SyncEvent {
  cursor: number; event_id: string; project_id: string; aggregate_kind: string;
  aggregate_id: string; aggregate_version: number; event_type: string; schema_version: string;
}
export interface Batch { schema_revision: string; stream_id: string; cursor: number; events: SyncEvent[] }
export interface SyncNotice { subscription_id: string; kind: string; data: Batch | null }
export type Connection = "disconnected" | "connecting" | "syncing" | "live" | "offline" | "revoked" | "incompatible";

export type ApiProtocol = "openai_responses" | "openai_chat_completions";
export type ModelAuthMode = "secret_store" | "none";
export type PricingBasis = "custom" | "official_snapshot" | "free" | "unpriced";
export type BudgetCurrency = "USD" | "CNY";
export type ResponseModelMatch = "exact" | "prefix" | "any";
export type MissingCachePolicy = "strict" | "flat_input_rate";

export interface ModelRateTier {
  input_rate: string;
  output_rate: string;
  cached_input_rate: string | null;
  cache_write_rate: string | null;
}

export interface CustomModelPricing {
  basis: PricingBasis;
  currency: BudgetCurrency;
  token_unit: number;
  short: ModelRateTier | null;
  long_context_threshold_tokens: number | null;
  long: ModelRateTier | null;
  missing_cache_policy: MissingCachePolicy;
  service_tier_multipliers: Record<string, string>;
}

export interface CustomModelSpec {
  model_id: string;
  display_name: string | null;
  context_window_tokens: number;
  max_output_tokens: number;
  response_model_match: ResponseModelMatch;
  default_reasoning_effort: ReasoningEffort | null;
  default_service_tier: string | null;
  pricing: CustomModelPricing;
}

export type ReasoningEffort = "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";

export interface ModelRequestOptions {
  send_openai_store: boolean | null;
  service_tier: string | null;
  reasoning_effort: ReasoningEffort | null;
  temperature: number | null;
  extra_headers: Record<string, string>;
}

export interface ModelConfigView {
  config_id: string;
  revision: number;
  scope_kind: "global" | "project";
  project_id: string | null;
  display_name: string;
  api_protocol: ApiProtocol;
  base_url: string;
  auth_mode: ModelAuthMode;
  has_secret: boolean;
  secret_version_id: string | null;
  key_hint: string | null;
  request_options: ModelRequestOptions;
  models: CustomModelSpec[];
  default_model_name: string;
  price_revision: string;
  enabled: boolean;
  is_scope_default: boolean;
  is_effective_default: boolean;
  created_at: string;
}

export interface EffectiveModelSelection {
  config_id: string;
  revision: number;
  scope_kind: "global" | "project";
  project_id: string | null;
  model_name: string;
  reason: "project_explicit_default" | "project_latest_enabled" | "global_explicit_default"
    | "global_latest_enabled";
}

export interface ModelConfigCatalogView {
  schema_revision: "p2-model-config-r2";
  project_id: string | null;
  can_manage_global: boolean;
  can_manage_project: boolean;
  secret_store_ready: boolean;
  project_configs: ModelConfigView[];
  global_configs: ModelConfigView[];
  effective_default: EffectiveModelSelection | null;
  official_presets: CustomModelSpec[];
}

export interface ModelSecretReceipt {
  secret_version_id: string;
  scope_kind: "global" | "project";
  project_id: string | null;
  config_id: string;
  key_hint: string;
  status: "active" | "revoked";
  created_at: string;
}

export interface ModelConfigTestResult {
  ok: boolean;
  code: string;
  http_status: number | null;
  latency_ms: number;
  api_protocol: ApiProtocol;
  model_found: boolean | null;
  discovered_model_count: number | null;
  resolved_model: string | null;
  observed_service_tier: string | null;
  message: string;
}

export interface ReworkIssueView {
  issue_id: string;
  task_id: string;
  work_item_id: string;
  owner_session_id: string | null;
  source_kind: "review" | "verification" | "human_test";
  source_id: string;
  candidate_id: string;
  candidate_commit: string;
  title: string;
  reason: string;
  severity: "blocking" | "advisory";
  path: string | null;
  line: number | null;
  check_ids: string[];
  previous_issue_ids: string[];
  state: "open" | "needs_review" | "resolved";
  resolution: Json | null;
}

export interface TaskReworkView {
  task_id: string;
  issues: ReworkIssueView[];
}

export interface WorkspaceBindingView {
  workspace_id: string;
  project_id: string;
  task_id: string;
  work_item_id: string;
  owner_user_id: string;
  source_id: string;
  source_revision: number;
  base_commit: string;
  workspace_revision: number;
  write_generation: number;
}

export interface WorkspaceView {
  workspace: {
    schema_revision: string;
    binding: WorkspaceBindingView;
    binding_digest: string;
    files: {
      binding: WorkspaceBindingView;
      operation_id: string;
      storage_id: string;
      manifest_digest: string;
      file_count: number;
      total_bytes: number;
    } | null;
    files_digest: string | null;
    created_by_command_id: string;
    authorization_decision_id: string;
    created_at: string;
  };
  task_version: number;
  control_revision: number;
  input_validity_revision: number;
  work_item_revision: number;
  work_item_state: string;
  pending_operation_ids: string[];
}

export interface WorkspaceHandoffRecord {
  handoff_id: string;
  workspace_id: string;
  task_id: string;
  human_user_id: string;
  reason: string;
  state: "handoff_pending" | "human_owned" | "return_pending" | "agent_owned";
  baseline?: { snapshot?: Json } | null;
  returned?: { snapshot?: Json } | null;
  changes: Array<{ path: string; kind: "added" | "modified" | "deleted" }>;
  created_at: string;
}

export interface DevelopmentEnvironmentView {
  environment_id: string;
  workspace_id: string;
  binding: WorkspaceBindingView;
  environment_revision: number;
  state: "preparing" | "ready" | "suspended" | "failed" | "disposed";
  pending_operation_ids: string[];
  latest_observation: {
    environment_id: string;
    operation_id: string;
    state: "preparing" | "ready" | "suspended" | "failed" | "disposed";
    source_manifest_digest: string;
    migration_revision: string;
    data_revision: string;
    data_generation: number;
    failure_code: string | null;
    runtime_fact?: { status: string; process_id: string | null } | null;
    health_probe?: { outcome: string; path: string } | null;
    ready_probe?: { outcome: string; path: string; observed_migration_revision: string | null } | null;
    stop_fact?: { outcome: string } | null;
  } | null;
}

export type AgentRunStreamChunkKind =
  | "request_started"
  | "thinking_delta"
  | "text_delta"
  | "tool_call"
  | "tool_result"
  | "handoff_started"
  | "truncated";

export interface AgentRunStreamChunk {
  schema_revision: "p2-agent-stream-r1";
  run_id: string;
  seq: number;
  kind: AgentRunStreamChunkKind;
  created_at: string;
  request_sequence?: number | null;
  request_record_id?: string | null;
  model_name?: string | null;
  api_protocol?: ApiProtocol | null;
  reasoning_effort?: ReasoningEffort | null;
  service_tier?: string | null;
  text?: string | null;
  tool_call_id?: string | null;
  tool_name?: string | null;
  tool_status?: "streaming" | "executing" | "returned" | "retry" | "deferred" | null;
  operation_id?: string | null;
  summary?: string | null;
}

export interface AgentRunStreamStatus {
  schema_revision: "p2-agent-stream-r1";
  run_id: string;
  state: "queued" | "running" | "succeeded" | "failed" | "interrupted";
  request_count: number;
  cursor: number;
}

export interface AgentRunStreamNotice {
  subscription_id: string;
  kind: "chunk" | "status" | "done" | "end" | "access_revoked" | "unavailable" | "not_found" | "incompatible" | "offline" | "reset";
  data: unknown;
}

export interface StackHealthView {
  status: "healthy" | "degraded";
  checked_at: string;
  database: {
    ready: boolean;
    installation_id: string | null;
    business_revision: string | null;
    application_version: string | null;
  };
  worker: {
    online: boolean;
    detail: "lock_active" | "lock_not_held" | "lock_unavailable" | "unsupported_platform";
  };
  resource_host: {
    configured: boolean;
    reachable: boolean;
  };
  remote_channel: {
    target_count: number;
    online_target_count: number;
    stale_target_count: number;
  };
  engineering_registered: boolean;
  hub_monitor_configured: boolean;
  warnings: string[];
}

export type MemberRole = "developer" | "reviewer" | "tester" | "deployment_approver";

export interface RoleBindingView {
  binding_id: string;
  project_id: string;
  user_id: string;
  role: MemberRole;
  actions: string[];
  revision: number;
  revoked: boolean;
}

export interface RoleBindingPage {
  items: RoleBindingView[];
  next_cursor: string | null;
}

export interface SourceImportView {
  source_kind: "reference" | "git_url";
  operation_id: string;
  command_id: string;
  state: "accepted" | "registered" | "failed";
  code: "source_import_awaiting_executor" | "source_import_registered" | "git_import_fetch_failed";
  source: {
    project_id: string;
    source_id: string;
    source_revision: number;
  };
  request_digest: string;
  accepted_project_revision: number;
  accepted_at: string;
  registration: {
    operation_id: string;
    source_ref: EngineeringRef;
  } | null;
}

export interface SourceImportListView {
  items: SourceImportView[];
}

export interface DeploymentRequirements {
  project_id: string;
  operation_id: string;
  commit: string;
  registered_commits: string[];
  manifest_digest: string;
  application_dirs: string[];
  deployment_files: string[];
  dependency_files: string[];
  descriptor_status: "missing" | "invalid" | "restricted" | "valid";
  compose_path: string | null;
  selection: "descriptor" | "candidate" | "manual" | "draft" | "none";
  services: {
    name: string;
    image_source: "build" | "image" | "missing";
    depends_on: string[];
    ports: string[];
  }[];
  issues: {
    source: "project" | "compose" | "runner" | "remote";
    path: string;
    field: string;
    code: string;
    message: string;
  }[];
}

export interface VerificationEnvironmentView {
  reference: EngineeringRef;
  description: string;
  support_scope: string[];
  source_id: string;
  observed_at_utc: string;
}

export interface VerificationEnvironmentListView {
  items: VerificationEnvironmentView[];
}

export interface VerificationSummaryItem {
  report_id: string;
  candidate_id: string;
  round_id: string;
  result: "passed" | "failed" | "unknown" | "not_run";
  applicability: "valid" | "needs_review";
  usable: boolean;
  reason_code: string;
  evidence_ref: EngineeringRef;
  passed_count: number;
  failed_count: number;
  observed_at: string;
}

export interface VerificationListView {
  items: VerificationSummaryItem[];
}

export interface ResourceVector {
  memory_mib: number;
  cpu_millicores: number;
  disk_bytes: number;
  pids: number;
}

export interface TargetListItemView {
  target_id: string;
  installation_id: string;
  executor_instance: string;
  generation: number;
  platform: "linux/amd64";
  docker_identity_kind: "oci_config" | "oci_manifest";
  supported_steps: string[];
  capacity: ResourceVector;
  binding_count: number;
  active_operation_count: number;
  heartbeat_status: "online" | "stale" | "never_observed";
  last_observed_at: string | null;
}

export interface TargetListView {
  items: TargetListItemView[];
}

export interface EmergencyMaintenanceView {
  maintenance_id: string;
  recheck_id: string | null;
  status: "needs_reconciliation" | "awaiting_hub" | "awaiting_local" | "handed_back";
  recovery_result_digest: string;
  report: {
    target_id: string; generation: number; observed_at: string;
    gate: {
      installation_id: string; executor_instance: string; local_admin_identity: string;
      resource_scope: string[]; original_operation_id: string;
    };
    original_status: "stopped" | "succeeded";
    plan: {
      binding_id: string; recovery_operation_id: string; source_operation_id: string | null;
      action: "controlled_restart" | "restore_compatible_artifact"; service: "backend" | "frontend";
      before: DeploymentState;
    };
    outcome: "succeeded" | "failed_known" | "unknown";
    state: DeploymentState;
  };
  decision: {
    expected_generation: number; environment_revision: number; hub_confirmation_ref: EngineeringRef;
    reconciliation_ref: EngineeringRef;
  } | null;
  receipt: {
    handback: { local_admin_confirmation_ref: EngineeringRef };
    environment_revision: number; unlocked_at: string;
  } | null;
}

export interface SshSystemProbe {
  checks: { key: string; passed: boolean; detail: string }[];
  os_pretty_name: string;
  arch: string;
  cgroup_v2: boolean;
  systemd_active: boolean;
  dockerd_present: boolean;
  iptables_present: boolean;
  python3_present: boolean;
  uv_present: boolean;
  privilege_mode: "root" | "sudo_nopasswd" | "sudo_password" | "unprivileged";
  free_disk_bytes: number;
}

export interface SshProbeResult {
  host: string;
  port: number;
  host_key_type: string;
  host_key_sha256: string;
  fingerprint_verified: boolean;
  system_probe: SshSystemProbe | null;
}

export interface RemoteBootstrapStepStatus {
  step: string;
  status: "ok" | "skipped" | "failed";
  detail: string;
}

export interface RemoteBootstrapResult {
  secret_refs: Record<string, string>;
  target_id: string;
  installation_id: string;
  executor_instance: string;
  generation: number;
  connection_mode: "direct_https" | "ssh_reverse_tunnel";
  hub_url_configured: string;
  service_unit: string;
  docker_unit: string;
  slice_unit: string;
  tunnel_pid: number | null;
  steps: RemoteBootstrapStepStatus[];
  registration: Json;
}

export interface RemoteReconcileExecutorResult {
  target_id: string;
  installation_id: string;
  previous_executor_instance: string;
  executor_instance: string;
  generation: number;
  reconciled_at: string;
}

export interface DeploymentPreflight {
  plan_id: string;
  operation_id: string;
  plan_digest: string;
  checked_at: string;
  status: "ready_for_remote_handoff";
  grants_start_permission: false;
}
