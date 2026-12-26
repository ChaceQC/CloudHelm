import type {
  ProjectInbox as GeneratedProjectInbox,
  ReadonlyAgentRunDetail,
} from "./agent-contract.generated";

export type Json = Record<string, unknown>;

export type BuildPlatform = "linux/amd64" | "linux/arm64";

export type ParameterKind = "enum" | "string" | "integer" | "boolean" | "url";
export type ConfigRequirementScope =
  | "build_arg"
  | "runtime_parameter"
  | "runtime_secret_env"
  | "runtime_secret_file"
  | "runtime_config_file";
export type ConfigUsageStage = "build" | "validation_or_runtime" | "runtime";
export type ConfigDefaultSource = "declared" | "compose_interpolation" | "none";
export type ConfigHintSource = "env_file" | "env_template";

export interface ServiceConfigRequirement {
  service: string;
  scope: ConfigRequirementScope;
  usage_stage: ConfigUsageStage;
  name: string;
  source_name: string;
  target?: string | null;
  purpose: string;
  parameter_type?: ParameterKind | null;
  constraints: Record<string, unknown>;
  required: boolean;
  default_value?: string | null;
  default_source: ConfigDefaultSource;
  mode?: string | null;
  declaration_location: string;
}

export interface ConfigHint {
  source: ConfigHintSource;
  path: string;
  services: string[];
  keys: string[];
  line_numbers: Record<string, number>;
  message: string;
}

export interface MissingParameterSlot {
  name: string;
  services: string[];
  kind: ParameterKind;
  allowed_values?: string[] | null;
  pattern?: string | null;
  min_length?: number | null;
  max_length?: number | null;
  min_value?: number | null;
  max_value?: number | null;
  allowed_schemes?: Array<"http" | "https"> | null;
  reason: string;
}

export interface MissingSecretSlot {
  name: string;
  services: string[];
  kind: "env" | "file";
  target: string;
  available_secret_refs?: string[];
  reason: string;
}

export interface MissingConfigFileSlot {
  name: string;
  services: string[];
  target: string;
  mode?: "0400" | "0440" | "0444";
  available_file_version_ids?: string[];
  reason: string;
}

type GeneratedInboxPendingApproval = NonNullable<GeneratedProjectInbox["pending_approvals"]>[number];
export type InboxPendingApproval = Omit<
  GeneratedInboxPendingApproval,
  "task_id" | "task_title"
> & {
  delivery_id?: string | null;
  source_revision_id?: string | null;
  task_id?: string | null;
  task_title?: string | null;
};

type GeneratedInboxConfigNeeded = NonNullable<GeneratedProjectInbox["config_needed"]>[number];
export type InboxConfigNeeded = Omit<
  GeneratedInboxConfigNeeded,
  "task_id" | "task_title" | "missing_parameters" | "missing_secret_slots" | "missing_config_files"
> & {
  todo_id?: string | null;
  delivery_id?: string | null;
  source_revision_id?: string | null;
  task_id?: string | null;
  task_title?: string | null;
  missing_parameters?: MissingParameterSlot[];
  missing_secret_slots?: MissingSecretSlot[];
  missing_config_files?: MissingConfigFileSlot[];
};
type GeneratedInboxIncidentAction = NonNullable<GeneratedProjectInbox["incident_actions"]>[number];
export type InboxIncidentAction = Omit<
  GeneratedInboxIncidentAction,
  "services" | "affected_services" | "diagnosis_recommendation" | "suggested_action"
> & {
  services?: string[];
  affected_services?: string[];
  diagnosis_recommendation?: "inspect_entry" | "request_restart" | "request_rollback" | "request_repair" | "inspect" | null;
  suggested_action: "request_restart" | "request_rollback" | "request_repair" | "close" | "inspect";
};
export type ProjectInbox = Omit<
  GeneratedProjectInbox,
  "pending_approvals" | "config_needed" | "incident_actions"
> & {
  pending_approvals?: InboxPendingApproval[];
  config_needed?: InboxConfigNeeded[];
  incident_actions?: InboxIncidentAction[];
};
export type InboxPipelineItem = NonNullable<ProjectInbox["running_pipelines"]>[number];
export type InboxTaskAttention = NonNullable<ProjectInbox["task_attentions"]>[number];
export type InboxHumanTest = NonNullable<ProjectInbox["human_tests"]>[number];

export interface RegistryImageSource {
  role: string;
  registry_host: string;
  repository: string;
  manifest_digest: string;
  config_digest: string;
  platform?: BuildPlatform;
  credential_id?: string | null;
  max_bytes?: number;
  archive_layout?: string | null;
}

export interface RegistryCredentialView {
  credential_id: string;
  project_id: string;
  name: string;
  registry_host: string;
  auth_kind: "basic" | "bearer";
  username: string | null;
  secret_sha256: string;
  status: "active" | "revoked";
  created_by: string;
  created_at: string;
  revoked_at: string | null;
}

export interface RegistryCredentialListView {
  items: RegistryCredentialView[];
}

export interface ComposeSecretFileMount {
  slot: string;
  secret_ref: string;
  target: string;
  mode?: "0400" | "0440";
}

export interface ComposeEnvConfigFileMount {
  slot: string;
  file_version_id: string;
  content_sha256: string;
  target: string;
  mode?: "0400" | "0440" | "0444";
}

export interface ComposeNetworkSpec {
  driver?: "bridge";
  egress?: "restricted" | "allowed";
  internal?: boolean;
}

export interface DeployedAppEndpoint {
  service: string;
  published_port: number;
  target_port?: number;
  host_ip?: string;
}

export interface DeploymentHealthProbe {
  service: string;
  kind?: "http" | "tcp" | "exec" | "process" | "none";
  port?: number | null;
  path?: string | null;
  expected_status?: number | null;
  expected_statuses?: number[];
  status_min?: number | null;
  status_max?: number | null;
  command?: string[] | null;
  timeout_seconds?: number;
}

export interface EnvironmentConfigFileRef {
  file_version_id: string;
  content_sha256: string;
}

export interface EnvironmentSecretView {
  secret_version_id: string;
  project_id: string;
  binding_id: string;
  name: string;
  version: number;
  secret_ref: string;
  kind: "env" | "file";
  content_sha256: string;
  size_bytes: number;
  filename: string | null;
  created_by: string;
  created_at: string;
  revoked_at: string | null;
  adopted_services?: string[];
  live_services?: string[];
}

export interface EnvironmentSecretListView {
  items: EnvironmentSecretView[];
}

export interface EnvironmentConfigFileView {
  file_version_id: string;
  project_id: string;
  binding_id: string;
  slot_name: string;
  version: number;
  content_sha256: string;
  size_bytes: number;
  content_utf8: string;
  created_by: string;
  created_at: string;
  adopted_services?: string[];
  live_services?: string[];
}

export interface EnvironmentConfigFileListView {
  items: EnvironmentConfigFileView[];
}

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
  delivery_id?: string | null;
  todo_id?: string | null;
  outcome: "planned" | "config_needed" | "rejected";
  code: string;
  config_revision_id: string | null;
  plan_id: string | null;
  plan_digest: string | null;
  readiness: DeploymentReadiness | null;
  resources: ResourceVector | null;
  available_capacity: ResourceVector | null;
  missing_resources: boolean;
  missing_parameters: MissingParameterSlot[];
  missing_secret_slots: MissingSecretSlot[];
  missing_config_files: MissingConfigFileSlot[];
}

export type ServiceConfigPreviewStatus =
  | "reused"
  | "defaulted"
  | "missing"
  | "invalid"
  | "confirmation_required"
  | "unmounted";

export type ServiceConfigPreviewValueSource =
  | "live_binding"
  | "adopted_config"
  | "declared_default"
  | "compose_interpolation"
  | "none";

export interface ServiceConfigPreviewItem {
  service: string;
  scope: "runtime_parameter" | "runtime_secret_env" | "runtime_secret_file" | "runtime_config_file";
  name: string;
  source_name: string;
  target?: string | null;
  purpose: string;
  required: boolean;
  status: ServiceConfigPreviewStatus;
  value_source: ServiceConfigPreviewValueSource;
  current_value?: string | null;
  next_value?: string | null;
  reason?: string | null;
  available_refs: string[];
}

export interface EnvironmentConfigPreview {
  project_id: string;
  binding_id: string;
  environment_id: string;
  release_id: string;
  delivery_id?: string | null;
  live_release_id?: string | null;
  live_config_revision_id?: string | null;
  adopted_config_revision_id?: string | null;
  expected_config_revision: number;
  compatible: boolean;
  missing_resources: boolean;
  items: ServiceConfigPreviewItem[];
  missing_parameters: MissingParameterSlot[];
  missing_secret_slots: MissingSecretSlot[];
  missing_config_files: MissingConfigFileSlot[];
  resources?: ResourceVector | null;
  available_capacity?: ResourceVector | null;
  todo_id?: string | null;
}

export type DeploymentFailureCategory = "environment_config" | "node_or_capacity" | "repository_code";

export interface DeploymentReworkResult {
  command_id: string;
  plan_id: string;
  binding_id: string;
  release_id: string;
  category: DeploymentFailureCategory;
  task_id?: string | null;
  todo_id?: string | null;
  approval_operation_id?: string | null;
  failed_step?: string | null;
  recommended_action: string;
  already_exists: boolean;
  trigger: "manual" | "auto";
  reason_codes: string[];
  summary: string;
}
export interface Identity { user_id: string; display_name: string; session_id: string; expires_at: string }
export type CollaborationMode = "single" | "multi";
export interface ProjectDeliveryPolicy {
  target_branch: string | null;
  default_resources: ResourceVector | null;
  acceptance: "project" | "required";
  release: "manual" | "after_acceptance" | "after_push";
  auto_deploy: boolean;
  monitoring: "disabled" | "environment";
  incident_actions: ("investigate" | "restart" | "rollback" | "repair")[];
  auto_close_resolved_incidents?: boolean;
}
export interface ProjectAutomationSettings {
  default_budget_amount: string;
  default_budget_currency: "USD" | "CNY";
  default_collaboration_mode: CollaborationMode;
  max_auto_continue_rounds: number;
  max_auto_rework_attempts: number;
  incident_investigation_budget_amount: string;
  default_deployment_binding_ids: string[];
  delivery_policy: ProjectDeliveryPolicy;
  web_access_enabled: boolean;
  web_allowed_domains: string[];
  default_human_test: "disabled" | "required";
  default_human_test_skip_allowed: boolean;
}
export interface Project {
  schema_revision: "identity-r1";
  project_id: string; name: string; owner_user_id: string;
  revision: number; permission_revision: number; policy_revision: number;
  automation: ProjectAutomationSettings;
}
export interface Blocker { code: string; object_kind: string; object_id: string | null }
export interface WorkAssignment {
  key: string; deliverable: string; writable_globs: string[]; depends_on: string[];
  budget_limit: string | null; base_commit: string; plan_revision: number; contract: string; contract_revision: number;
  confirmed_by: string; command_id: string; transferred_to: string | null;
  reply_timeout_minutes: number; rework_limit: number;
}
export interface RequirementChange {
  goal: string;
  contract: string;
  summary?: string | null;
  affected_paths?: string[];
  changes: { key: string; action: "modify" | "recheck" | "unchanged"; goal: string }[];
}
export interface WorkItem {
  work_item_id: string; revision: number; state: string; required: boolean;
  goal: string; blocked_reason: string | null; accepted_input_set_ref: EngineeringRef | null;
  assignment: WorkAssignment | null; waiting_for: string[]; owner_session_id: string | null;
  submitted_candidate_id: string | null; dependency_candidates: Record<string, string>;
}
export interface CompositionView {
  operation_id: string; command_id: string; project_id: string; task_id: string;
  version: number; control_revision: number; input_validity_revision: number;
  input_set_ref: EngineeringRef; contract_revision: number; base_commit: string;
  work_item_id: string; workspace_id: string;
  sources: {
    key: string; work_item_id: string; workspace_id: string; owner_session_id: string | null;
    candidate_id: string; candidate_commit: string; plan_revision: number; contract_revision: number;
    writable_globs: string[];
  }[];
  state: "queued" | "ready" | "blocked"; code: string;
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
  delivery_id: string | null;
  task_id: string; project_id: string; state: string; version: number; control_revision: number;
  input_validity_revision: number; input_status: string; ordinary_progress_closed: boolean;
  collaboration_mode?: CollaborationMode;
  stage?: TaskStage; attention?: TaskAttention | null;
  declaration: {
    title: string; goal: string; budget: { amount: string; currency: string };
    acceptance_assets_ref: EngineeringRef; source_ref: EngineeringRef;
    source_prefix: string | null; target_branch: string | null;
  };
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
export interface VerificationCheckResult {
  check_id: string;
  kind: "command" | "http" | "custom";
  status: "passed" | "failed" | "skipped" | "error";
  summary: string;
  exit_code: number | null;
  http_status: number | null;
  duration_ms: number | null;
  stdout_tail: string | null;
  stderr_tail: string | null;
}
export interface VerificationPhase {
  phase_id: string; project_id: string; task_id: string; candidate_id: string; round_id: string;
  phase: string;
  checks?: VerificationCheckResult[];
  failure_detail?: string | null;
  setup_evidence_ref: EngineeringRef; asset_bundle_digest: string;
  passed_check_ids: string[]; failed_check_ids: string[]; integrity_errors: string[];
  exit_code: number | null; output_digest: string | null;
  stdout_tail?: string | null; stderr_tail?: string | null;
  observed_at: string;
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
export type AcceptanceMode = "none" | "commands" | "http_checks";
export interface MergeQueueEntry {
  entry_id: string; command_id: string; project_id: string; task_id: string;
  version: number; control_revision: number; input_validity_revision: number;
  source_input_set_ref: EngineeringRef; source: RegisteredGitSourceView; candidate: CandidateSnapshot;
  state: "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn";
  attempt_id: string; acceptance_mode?: AcceptanceMode;
  review_id: string | null; verification_report_id: string | null;
  build_operation_id?: string | null;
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
  input_set_ref: EngineeringRef;
  verification_report_id: string | null;
  build_operation_id?: string | null;
  conclusion: "approved" | "changes_requested"; reason: string;
  reviewed_by: PrincipalRef; authorization_decision_id: string; reviewed_at: string;
}
export interface MergeQueueView {
  entry: MergeQueueEntry; attempt: IntegrationAttempt | null; review: IntegrationReview | null;
  composition: CompositionView | null;
  acceptance_mode?: AcceptanceMode;
  eligible_report_ids: string[];
  eligible_build_operation_ids?: string[];
  queue_rank?: number | null;
  is_head?: boolean;
}
export interface MergeQueuePage {
  items: MergeQueueEntry[];
  next_cursor: number | null;
  has_more: boolean;
  total: number;
}
export interface TaskMergeQueueView {
  entries: MergeQueueEntry[];
  candidates: CandidateSnapshot[];
  selected_report_id: string | null;
  selected_build_operation_id?: string | null;
  has_more_entries?: boolean;
  has_more_candidates?: boolean;
}
export type BuildSourceKind = "source_revision" | "candidate";

export interface BuildSourceSpec {
  source_kind: BuildSourceKind;
  repository_id: string;
  source_revision_id: string;
  commit_sha: string;
  subdirectory: string;
  tree_id?: string | null;
  file_manifest_digest: string;
}

export interface BuildTaskContext {
  task_id: string;
  candidate: CandidateSnapshot;
  expected_task_version: number;
  accepted_task_version: number;
  control_revision: number;
  input_validity_revision: number;
  source_input_set_ref: EngineeringRef;
  source_input_set: { input_set_id: string; references: EngineeringRef[]; set_digest: string };
  input_set: { input_set_id: string; references: EngineeringRef[]; set_digest: string };
}

export interface BuildArtifactRecord {
  role: string;
  storage_id: string;
  content_ref: EngineeringRef;
  archive_digest: string;
  archive_bytes: number;
  platform: BuildPlatform;
  manifest_digest: string;
  config_digest: string;
  image_id: string;
}

export interface BuildView {
  record: {
    build_run_id: string;
    operation_id: string;
    command_id: string;
    project_id: string;
    source_kind: BuildSourceKind;
    source: BuildSourceSpec;
    variant_digest: string;
    task_context?: BuildTaskContext | null;
    request_digest?: string;
    fixed_inputs: {
      source_kind: BuildSourceKind;
      source: BuildSourceSpec;
      definition?: Json;
      build_args?: Record<string, string>;
      variant_digest: string;
      task_context?: BuildTaskContext | null;
    };
    build_input_digest: string;
    accepted_at: string;
  };
  state: "accepted" | "running" | "failed" | "succeeded" | "unknown";
  content_verified: boolean;
  content?: {
    operation_id: string;
    build_input_digest: string;
    artifacts: BuildArtifactRecord[];
    observed_at: string;
    applicable: boolean;
  } | null;
  execution?: {
    observation: Json;
    applicable: boolean;
  } | null;
}

export interface BuildListView {
  items: BuildView[];
}

export type ReleaseSourceKind = "source_revision" | "task_merge";
export type ReleaseValidationState = "queued" | "running" | "succeeded" | "failed" | "revoked";
export type ReleaseValidationStage = "queued" | "running" | "cleanup" | "finished";

export interface SourceAcceptanceRecord {
  acceptance_id: string;
  project_id: string;
  source_revision_id: string;
  build_operation_id: string;
  command_id: string;
  status: "passed" | "failed" | "revoked";
  required_checks: string[];
  passed_checks: string[];
  failed_checks: string[];
  test_environment: Record<string, string>;
  summary: string;
  digest: string;
  revoked_at?: string | null;
  revoked_reason?: string | null;
  created_at: string;
}

export interface ReleaseValidationRecord {
  operation_id: string;
  command_id: string;
  project_id: string;
  source_kind: ReleaseSourceKind;
  source_revision_id: string;
  build_operation_id: string;
  task_id?: string | null;
  delivery_id?: string | null;
  state: ReleaseValidationState;
  stage: ReleaseValidationStage;
  reservation_id?: string | null;
  acceptance_ref?: EngineeringRef | null;
  human_test_ref?: EngineeringRef | null;
  variant_digest?: string | null;
  artifacts: BuildArtifactRecord[];
  artifacts_digest?: string | null;
  verification_config_digest?: string | null;
  verification_configuration?: DeploymentConfiguration | null;
  verification_refs: EngineeringRef[];
  reason_code?: string | null;
  revoked_at?: string | null;
  revoked_reason?: string | null;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface ReleaseValidationListView {
  items: ReleaseValidationRecord[];
}

export interface ReleaseValidityView {
  release_id: string;
  project_id: string;
  valid: boolean;
  reasons: string[];
  source_kind: ReleaseSourceKind;
  source_revision_id: string;
  build_operation_id: string;
  validation_operation_id: string;
  manifest_digest: string;
  revoked_at?: string | null;
  revoked_reason?: string | null;
}

export interface ProjectDeliveryCommandResult {
  command_id: string;
  project_id: string;
  delivery_id: string;
  origin: "source_revision" | "release";
  source_revision_id?: string | null;
  release_id?: string | null;
  binding_ids: string[];
  reused_build_operation_id?: string | null;
  build_operation_id?: string | null;
  validation_operation_id?: string | null;
  status: "accepted" | "completed" | "waiting_user" | "waiting_external";
}
export interface AgentDiff {
  workspace_id: string | null; work_item_id: string; truncated: boolean;
  files: { path: string; patch: string | null; binary: boolean; truncated: boolean; reason_code: string | null }[];
}
export interface EngineeringRef {
  kind: string; object_id: string; revision: string; authority: string | null;
  digest: string | null; digest_algorithm: string | null;
}
export type PreviewMode = "web_http" | "api_http" | "none";
export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD";
export type HumanTestVerificationMode = "live_preview" | "artifact_review";
export interface ProjectServiceBuild {
  context: string;
  dockerfile: string;
  target?: string | null;
  args?: Record<string, string>;
}
export interface ProjectServiceHealthcheck {
  kind: "http" | "tcp" | "exec" | "none";
  path?: string | null;
  port?: number | null;
  status_min?: number;
  status_max?: number;
  command?: string[];
  interval_seconds?: number;
  timeout_seconds?: number;
}
export interface ProjectServiceSpec {
  build?: ProjectServiceBuild | null;
  image?: string | null;
  ports?: number[];
  healthcheck?: ProjectServiceHealthcheck;
  depends_on?: string[];
  volumes?: string[];
  environment?: Record<string, string>;
  secrets?: string[];
  config_files?: string[];
}
export interface ProjectCommandSpec {
  id: string;
  command: string[];
  working_dir?: string;
  service?: string | null;
  paths?: string[];
  timeout_seconds?: number;
}
export interface ProjectHttpService {
  service: string;
  host?: string;
  port: number;
  allowed_methods?: HttpMethod[];
}
export interface ProjectDevEnvironment {
  image?: string | null;
  dockerfile?: string | null;
  setup_commands?: string[][];
  start_services?: string[];
  test_commands?: ProjectCommandSpec[];
  lint_commands?: ProjectCommandSpec[];
  build_commands?: ProjectCommandSpec[];
  http_probe_services?: ProjectHttpService[];
  sandbox_exec_enabled?: boolean;
  allowed_executables?: string[];
}
export interface ProjectHttpCheck {
  id: string;
  service?: string | null;
  url?: string | null;
  path?: string;
  method?: HttpMethod;
  headers?: Record<string, string>;
  expected_statuses?: number[];
  body_contains?: string | null;
  json_path?: string | null;
  json_equals?: string | number | boolean | null;
}
export interface ProjectAcceptanceConfig {
  mode: AcceptanceMode;
  commands?: ProjectCommandSpec[];
  http_checks?: ProjectHttpCheck[];
  protected_paths?: string[];
}
export interface ProjectMigrationConfig {
  service: string;
  command: string[];
  version_command?: string[] | null;
  database_service?: string | null;
}
export interface ProjectDependencyManifest {
  ecosystem: string;
  manifest_path: string;
  lock_path?: string | null;
}
export interface ProjectPreviewEntry {
  name: string;
  service: string;
  container_port: number;
  mode: "web_http" | "api_http";
  health_path: string;
  docs_path?: string | null;
}
export interface ProjectPreviewResourceLimit {
  memory_mib: number;
  cpu_millicores: number;
  pids_limit: number;
}
export interface ProjectPreviewConfig {
  mode: PreviewMode;
  entry_service: string | null;
  container_port: number | null;
  health_path: string;
  docs_path: string | null;
  entries?: ProjectPreviewEntry[];
  resources?: Record<string, ProjectPreviewResourceLimit>;
  default_resources?: ProjectPreviewResourceLimit | null;
  env_binding_id?: string | null;
  parameters?: Record<string, string>;
  seed_command?: ProjectCommandSpec | null;
}
export interface ProjectDescriptor {
  schema_revision: "project-descriptor-r2";
  project_kind: string;
  compose_path: string;
  entry_service?: string | null;
  services?: Record<string, ProjectServiceSpec>;
  dev_environment?: ProjectDevEnvironment | null;
  preview: ProjectPreviewConfig;
  acceptance: ProjectAcceptanceConfig;
  migrations?: ProjectMigrationConfig | null;
  mutable_path_globs?: string[];
  protected_path_globs?: string[];
  dependency_manifests?: ProjectDependencyManifest[];
  sandbox_exec_enabled?: boolean;
}
export type ClientRouteName =
  | "browser_windows_edge" | "browser_linux_chromium" | "external_windows_edge"
  | "external_linux_chromium" | "tauri_windows_webview2" | "tauri_linux_webkitgtk"
  | "local_dev_browser";
export interface PreviewEntryEndpoint {
  name: string;
  service: string;
  port: number;
  mode: "web_http" | "api_http";
  entry_origin: string;
  health_path: string;
  docs_path?: string | null;
}
export interface HumanTestOptionItem {
  candidate_id: string;
  label: string;
  test_config_ref: EngineeringRef;
  dataset_ref: EngineeringRef;
  verification_mode: HumanTestVerificationMode;
  preview_mode: PreviewMode;
  entry_service: string | null;
  health_path: string;
  docs_path: string | null;
  entries?: ProjectPreviewEntry[];
  verification_report_ref?: EngineeringRef | null;
  build_operation_id?: string | null;
  artifact_refs: EngineeringRef[];
}
export interface AvailableTester {
  user_id: string;
  display_name: string;
}
export interface HumanTestOptions {
  candidates: HumanTestOptionItem[];
  tester_id: string | null;
  unavailable_reason: string | null;
  skip_allowed: boolean;
  available_testers?: AvailableTester[];
}
export interface HumanTestSession {
  session_id: string; round_id: string; revision: number; task_version: number; control_revision: number;
  input_validity_revision: number; candidate_id: string; candidate_ref: EngineeringRef;
  verification_report_id: string | null;
  verification_report_ref: EngineeringRef | null;
  build_operation_id?: string | null;
  build_evidence_ref?: EngineeringRef | null;
  verification_mode: HumanTestVerificationMode;
  artifact_refs: EngineeringRef[];
  passed_check_ids: string[];
  final_input_set_ref: EngineeringRef; policy_ref: EngineeringRef; test_config_ref: EngineeringRef;
  dataset_ref: EngineeringRef; policy: { is_completion_gate: boolean; skip_allowed: boolean };
  tester: { kind: "human"; subject_id: string }; environment_id: string | null;
  tester_display_name?: string | null;
  concluded_by_display_name?: string | null;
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
  entries?: PreviewEntryEndpoint[];
  preview_mode: "web_http" | "api_http";
  entry_service: string;
  health_path: string;
  docs_path: string | null;
  client_route?: ClientRouteName | null;
}
export interface PreviewAccessParameters {
  expected_version: number;
  expected_control_revision: number;
  expected_input_validity_revision: number;
  expected_environment_revision: number;
  expires_at: string;
}
export interface PreviewEnvironmentCommandResult {
  command_id: string;
  environment: HumanTestEnvironment;
}
export interface DeliverySummaryItem {
  kind: "release" | "configuration" | "environment" | "plan"; object_id: string; digest: string;
  revision: number; binding_id?: string | null; environment_id?: string | null; release_id: string | null;
  config_revision_id: string | null; target_id: string | null; operation_id: string | null;
  approved: boolean; status?: string | null; created_at?: string | null; task_title?: string | null;
}
export interface ReleaseListItem {
  object_id: string;
  digest: string;
  value: {
    release_id: string;
    project_id: string;
    source_kind?: ReleaseSourceKind;
    repository_id?: string;
    source_revision_id?: string;
    task_id?: string | null;
    delivery_id?: string | null;
    build_run_id?: string;
    build_operation_id?: string;
    validation_operation_id?: string;
    source_commit: string;
    config_manifest?: ServiceConfigRequirement[];
    config_manifest_digest?: string | null;
    [key: string]: unknown;
  };
  created_at?: string;
  sequence_number?: number;
  source_kind?: ReleaseSourceKind;
  source_revision_id?: string | null;
  valid?: boolean;
  invalid_reasons?: string[];
  revoked_at?: string | null;
  revoked_reason?: string | null;
  task_title?: string | null;
  change_summary?: string | null;
}
export interface ReleaseListView {
  items: ReleaseListItem[];
}
export interface Snapshot {
  schema_revision: "sync-r1"; stream_id: string; cursor: number; captured_at: string;
  project: Project; tasks: Task[]; objects: DeliverySummaryItem[]; tombstones: string[];
  available_actions: string[];
}
export interface DeliveryObject { object_id: string; digest: string; value: Json }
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
  schema_revision: "archive-closeout-r2"; scope: "first_install_before_runtime" | "upgrade_before_runtime";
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
  parameters: Record<string, string>;
  secret_refs: Record<string, string>;
  config_files?: Record<string, EnvironmentConfigFileRef>;
}
export interface DeploymentState extends Json {
  environment_revision: number; release_id: string | null; config_revision_id: string | null;
  database_revision: string | null; unregistered_resources: string[];
  services: Record<string, {
    state: "running" | "stopped" | "completed"; loaded_image_id: string; manifest_digest: string | null;
    config_digest: string | null; release_id?: string; config_revision_id?: string; operation_id?: string;
    service_config_digest?: string | null;
  }>;
}
export type ObservationStatus = "missing" | "current" | "stale" | "unknown" | "executor_takeover_pending";
export type ProbeCoverage = "missing" | "current" | "stale";

export interface ServiceRuntimeOrigin {
  service: string;
  state: "running" | "stopped" | "completed" | "missing";
  status: "matched" | "retained" | "transitioning" | "partial_interrupted" | "drifted" | "unverified";
  loaded_image_id?: string | null;
  manifest_digest?: string | null;
  config_digest?: string | null;
  service_config_digest?: string | null;
  origin_operation_id?: string | null;
  origin_plan_id?: string | null;
  origin_release_id?: string | null;
  origin_config_revision_id?: string | null;
  secret_refs: Record<string, string>;
  config_files: Record<string, string>;
  issue_codes: string[];
}

export interface PreviousExecutorObservation {
  observation_id: string;
  executor_instance: string;
  generation: number;
  observed_at: string;
  release_id?: string | null;
  config_revision_id?: string | null;
}

export interface EnvironmentRuntimeState {
  version_status: "uninitialized" | "confirmed" | "mixed" | "unknown";
  effective_plan_id?: string | null;
  effective_operation_id?: string | null;
  effective_release_id?: string | null;
  effective_config_revision_id?: string | null;
  confirmed_plan_id?: string | null;
  confirmed_operation_id?: string | null;
  confirmed_release_id?: string | null;
  confirmed_config_revision_id?: string | null;
  confirmed_at?: string | null;
  confirmed_state_source?: "none" | "deployment" | "emergency_handback";
  adopted_config_revision?: number;
  adopted_config_revision_id?: string | null;
  active_operation_id?: string | null;
  target_plan_id?: string | null;
  target_release_id?: string | null;
  target_config_revision_id?: string | null;
  observation_id?: string | null;
  observed_at?: string | null;
  executor_instance?: string | null;
  generation?: number | null;
  observation_status: ObservationStatus;
  observation_issues: string[];
  previous_executor_observation?: PreviousExecutorObservation | null;
  can_mutate_from_live_source?: boolean;
  database_revision?: string | null;
  services: Record<string, ServiceRuntimeOrigin>;
}

export interface DeploymentMonitoringObservationView {
  operation_id: string;
  binding_id: string;
  plan_id: string;
  release_id: string;
  status: "pending_first_sample" | "passed" | "failed" | "gap";
  reason_code?: string | null;
  required_probe_keys: string[];
  passed_probe_keys: string[];
  failed_probe_key?: string | null;
  confirmed_at: string;
  passed_at?: string | null;
}

export interface EnvironmentView extends Json {
  object_id: string; digest: string; value: Deployment["plan"]["value"]["binding"];
  resources: ResourceVector | null;
  available_capacity: ResourceVector | null;
  environment_revision: number; config_revision: number; active_operation_id: string | null;
  observation: {
    observation_id?: string;
    observed_at: string; executor_instance: string; generation: number; reconciled: boolean;
    state: DeploymentState;
  } | null;
  observation_state_digest: string | null; observation_status: ObservationStatus;
  reported_recently: boolean;
  probe_coverage: { containers: ObservationStatus; internal_http: ProbeCoverage; external_http: ProbeCoverage };
  runtime?: EnvironmentRuntimeState | null;
  monitoring_observation?: DeploymentMonitoringObservationView | null;
}
export interface EnvironmentListView {
  items: EnvironmentView[];
}
export interface Deployment extends Json {
  node_runner_id: string | null;
  plan: DeliveryObject & { value: {
    project_id: string; release_id: string; start_before: string; max_runtime_seconds: number;
    health_window_seconds: number; on_disconnect: string; compensation: string;
    platform?: BuildPlatform;
    registry_sources?: RegistryImageSource[];
    allow_database_restart?: boolean;
    binding: { binding_id: string; environment_id: string; target_id: string; installation_id: string; namespace: string };
    expected_state: DeploymentState; expected_state_digest: string;
    recovery_of?: string;
    rollback_skip_migrations?: boolean;
    rollback_source_deployment_id?: string | null;
    rollback_risk_summary?: string | null;
    configuration: Json & { configuration: DeploymentConfiguration };
    normalized_spec: Json; steps: DeploymentStep[];
    step_inputs: Record<string, Json> & {
      service_update: { expected_loaded_image_ids: Record<string, string>; order: string[]; downtime_services: string[] };
      health_verify: {
        database_revision: string | null;
        entry_service?: string | null;
        database_service?: string | null;
        migration_service?: string | null;
        required_services?: string[];
        init_services?: string[];
        entry_endpoints?: DeployedAppEndpoint[];
        probes?: DeploymentHealthProbe[];
        http_probes?: { service: string; port: number; path: string; expected_status: number }[];
      };
    };
  } };
  approval: {
    approval_id: string; approver_user_id: string; approver_display_name?: string | null;
    preauthorization_revision: number | null;
    approved_at: string; expires_at: string; operation_id: string;
  } | null;
  operation_id: string | null;
  status: "approval_pending" | "awaiting_remote_agent" | "execution_registered" | "needs_reconciliation"
    | "failed_known" | "partially_applied" | "succeeded" | "closeout_pending" | "closed_retained";
  control_revision: number | null; cancellation_status: "cancel_requested" | "stopped" | null;
  observed_state: DeploymentState | null; observed_at: string | null; observed_state_digest: string | null;
  recovery_release_ids: string[];
  environment_revision: number; execution_revision: number | null; observed_environment_revision: number | null;
  observation_status: ObservationStatus;
  step_progress: DeploymentStepProgress[];
  closeout_receipt_digest: string | null; closeout_receipt: RemoteCloseoutReceipt | null;
  latest_readiness?: DeploymentReadiness | null;
}
export type DeploymentPlan = Deployment["plan"]["value"];

export interface DeliveryDeployment {
  binding_id: string;
  plan_id: string | null;
  operation_id?: string | null;
  state: Deployment["status"] | Deployment["cancellation_status"] | "config_needed" | "rejected" | null;
  last_completed_at?: string | null;
  reason_code: string | null;
  resume_by: string | null;
  monitoring_status?: "disabled" | "pending_first_sample" | "passed" | "failed" | "gap" | null;
  monitoring_reason?: string | null;
  required_probes?: number;
  passed_probes?: number;
}
export interface HubRequest { method: "GET" | "POST" | "PATCH"; route: string; body?: Json; idempotency_key?: string }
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

export type ApiProtocol = "openai_responses" | "openai_chat_completions" | "anthropic_messages";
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
  schema_revision: "model-config-r2";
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
  source_kind: "review" | "verification" | "human_test" | "integration";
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

export interface CandidateFreezeSpec {
  binding: WorkspaceBindingView;
  materialization_operation_id: string;
  candidate_id: string;
  expected_manifest_digest: string;
  runtime_scope_id: string;
}

export interface WorkspaceHandoffRecord {
  handoff_id: string;
  workspace_id: string;
  task_id: string;
  human_user_id: string;
  reason: string;
  state: "handoff_pending" | "human_owned" | "return_pending" | "agent_owned";
  takeover_spec: CandidateFreezeSpec;
  return_spec: CandidateFreezeSpec | null;
  baseline?: { snapshot?: Json } | null;
  returned?: { snapshot?: Json } | null;
  changes: Array<{ path: string; kind: "added" | "modified" | "deleted" }>;
  created_at: string;
}

export type WorkspaceDevelopmentProfile = "compose-dev-r1" | "container-dev-r1";

export interface DevelopmentEnvironmentView {
  environment_id: string;
  workspace_id: string;
  binding: WorkspaceBindingView;
  profile_revision: WorkspaceDevelopmentProfile;
  environment_revision: number;
  state: "preparing" | "ready" | "suspended" | "failed" | "disposed";
  services: string[];
  data_revision: string | null;
  data_generation: number;
  pending_operation_ids: string[];
  latest_observation: {
    environment_id: string;
    operation_id: string;
    profile_revision: WorkspaceDevelopmentProfile;
    state: "preparing" | "ready" | "suspended" | "failed" | "disposed";
    source_manifest_digest: string;
    services: string[];
    dev_image: string | null;
    setup_commands: string[][];
    migration_revision: string | null;
    data_revision: string | null;
    data_generation: number;
    failure_code: string | null;
    runtime_fact?: { status: string; process_id: string | null } | null;
    health_probe?: { outcome: string; path: string; service?: string | null } | null;
    ready_probe?: { outcome: string; path: string; service?: string | null; observed_migration_revision: string | null } | null;
    stop_fact?: { outcome: string } | null;
  } | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface DevelopmentEnvironmentListView {
  items: DevelopmentEnvironmentView[];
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
  schema_revision: "agent-stream-r1";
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
  arguments_summary?: string | null;
  output_summary?: string | null;
  duration_ms?: number | null;
  ok?: boolean | null;
}

export interface AgentRunStreamStatus {
  schema_revision: "agent-stream-r1";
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
  display_name?: string | null;
  role: MemberRole;
  actions: string[];
  revision: number;
  revoked: boolean;
}

export interface RoleBindingPage {
  items: RoleBindingView[];
  next_cursor: string | null;
}

export type SourceOperationKind = "git_url" | "empty_repo" | "git_fetch";
export type GitCredentialKind = "https_basic" | "ssh_key";
export type GitCredentialStatus = "active" | "revoked";

export interface GitCredentialView {
  credential_id: string;
  project_id: string;
  kind: GitCredentialKind;
  label: string;
  key_hint: string;
  status: GitCredentialStatus;
  created_by: string;
  created_at: string;
  revoked_at: string | null;
}

export interface GitCredentialListView {
  items: GitCredentialView[];
}

export interface RegisteredGitSourceView {
  schema_revision?: "workspace-git-r1";
  project_id: string;
  source_id: string;
  source_revision: number;
  kind?: "managed_bare" | "external";
  target_branch: string;
  source_prefix?: string;
  object_format?: "sha1" | "sha256";
  access_mode?: "read_only" | "read_write";
}

export interface SourceCommitSummary {
  sha: string;
  subject: string;
  authored_at: string;
}

export type RepositoryKind = "managed_bare" | "external";
export type SourceRevisionOriginKind = "git_url" | "empty_repo" | "git_fetch" | "merge";

export interface RepositoryView {
  repository_id: string;
  project_id: string;
  source_revision: number;
  kind: RepositoryKind;
  repository_url?: string | null;
  credential_id?: string | null;
  target_branch: string;
  subdirectory: string;
  latest_source_revision_id?: string | null;
  latest_commit?: string | null;
  source: RegisteredGitSourceView;
  latest_commit_summary?: SourceCommitSummary | null;
  registered_at: string;
  updated_at: string;
}

export interface RepositoryListView {
  items: RepositoryView[];
}

export interface SourceRevisionView {
  source_revision_id: string;
  project_id: string;
  repository_id: string;
  branch: string;
  commit_sha: string;
  subdirectory: string;
  tree_id: string;
  file_manifest_digest: string;
  git_ref: string;
  origin_kind: SourceRevisionOriginKind;
  origin_operation_id?: string | null;
  digest: string;
  created_at: string;
  source_ref?: EngineeringRef | null;
  commit_summary?: SourceCommitSummary | null;
}

export interface SourceRevisionListView {
  items: SourceRevisionView[];
}

export interface SourceImportView {
  source_kind: SourceOperationKind;
  operation_id: string;
  command_id: string;
  repository_id: string;
  source_revision_id?: string | null;
  state: "accepted" | "registered" | "failed";
  code:
    | "source_import_awaiting_executor"
    | "source_import_registered"
    | "git_import_fetch_failed"
    | "source_import_verification_failed";
  source: RegisteredGitSourceView;
  repository_url?: string | null;
  git_ref?: string | null;
  credential_id?: string | null;
  request_digest: string;
  accepted_project_revision: number;
  accepted_at: string;
  registration: {
    operation_id: string;
    source_revision_id: string;
    source_ref: EngineeringRef;
  } | null;
  latest_commit?: SourceCommitSummary | null;
  registered_source_refs?: EngineeringRef[];
}

export interface SourceImportListView {
  items: SourceImportView[];
}

export interface SourcePushView {
  operation_id: string;
  command_id: string;
  project_id: string;
  repository_id: string;
  source_id: string;
  trigger: "manual" | "auto_merge";
  source_branch: string;
  remote_branch: string;
  repository_url: string;
  credential_id?: string | null;
  force_with_lease: boolean;
  state: "accepted" | "pushed" | "failed";
  code: string;
  pushed_commit?: string | null;
  detail?: string | null;
  accepted_at: string;
  finished_at?: string | null;
}

export interface SourcePushListView {
  items: SourcePushView[];
}

export interface GitPushConfigView {
  command_id?: string | null;
  project_id: string;
  repository_id: string;
  project_revision: number;
  auto_push_on_merge: boolean;
  repository_url?: string | null;
  remote_branch?: string | null;
  credential_id?: string | null;
  updated_at?: string | null;
}

export interface DeploymentInventory {
  application_dirs: string[];
  deployment_files: string[];
  dependency_files: string[];
  descriptor_status: "missing" | "invalid" | "restricted" | "valid";
  compose_path: string | null;
  selection: "descriptor" | "candidate" | "manual" | "draft" | "none";
  preview?: ProjectPreviewConfig | null;
  acceptance?: ProjectAcceptanceConfig | null;
  suggested_descriptor?: Record<string, unknown> | null;
  issues: {
    source: "project" | "compose" | "runner" | "remote";
    path: string;
    field: string;
    code: string;
    message: string;
  }[];
}

export interface DeploymentRequirements extends DeploymentInventory {
  project_id: string;
  operation_id: string;
  commit: string;
  registered_commits: string[];
  manifest_digest: string;
  source_revision_id?: string | null;
  compose_digest?: string | null;
  services: {
    name: string;
    image_source: "build" | "image" | "missing";
    depends_on: string[];
    ports: string[];
  }[];
  config_manifest?: ServiceConfigRequirement[];
  build_args?: ServiceConfigRequirement[];
  config_hints?: ConfigHint[];
}

export interface ActionsTarget {
  repository: string;
  workflow_id: number;
  commit: string;
  api_base_url?: string;
  ref?: string | null;
  correlation_input?: string | null;
  title_prefix?: string | null;
  inputs?: Record<string, string>;
}

export type ActionsResultReason =
  | "matched" | "read_credential" | "dispatch_credential" | "tag_unavailable"
  | "tag_mismatch" | "ref_unavailable" | "ref_mismatch" | "dispatch_refused"
  | "lookup_failed" | "lookup_limit" | "multiple_runs" | "missing_run"
  | "run_unavailable" | "run_mismatch";

export type ActionsRunStatus =
  | "queued" | "in_progress" | "completed" | "waiting" | "requested" | "pending";

export type ActionsRunConclusion =
  | "action_required" | "cancelled" | "failure" | "neutral" | "skipped"
  | "stale" | "success" | "timed_out" | "startup_failure";

export interface ActionsResult {
  state: "matched" | "unverified" | "rejected" | "manual_review";
  reason: ActionsResultReason;
  run_id: number | null;
  status: ActionsRunStatus | null;
  conclusion: ActionsRunConclusion | null;
}

export interface ActionsOperation {
  operation_id: string;
  project_id: string;
  action: "link" | "dispatch";
  target: ActionsTarget;
  correlation_id: string | null;
  run_id: number | null;
  result?: ActionsResult | null;
  created_at: string;
  updated_at: string;
  revision?: number;
  api_version?: string;
  dispatch_limit?: number;
  dispatch_timeout_seconds?: number;
  lookup_timeout_seconds?: number;
}

export interface ProjectActionsView {
  target: ActionsTarget | null;
  reason: "ready" | "not_configured" | "invalid_configuration" | "source_mismatch";
  can_dispatch: boolean;
  operations: ActionsOperation[];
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
  heavy_slots: number;
  preview_slots: number;
}

export interface TargetListItemView {
  target_id: string;
  installation_id: string;
  physical_host_id: string;
  executor_instance: string;
  generation: number;
  platform: "linux/amd64" | "linux/arm64";
  docker_identity_kind: "oci_config" | "oci_manifest";
  supported_steps: string[];
  capacity: ResourceVector;
  allocated_capacity?: ResourceVector | null;
  available_capacity?: ResourceVector | null;
  display_host?: string | null;
  ssh_port?: number | null;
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
      action: "controlled_restart" | "restore_compatible_artifact"; service: string;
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

// Phase 4: 通用多探针、可配置通知渠道、实时日志、多服务重启、在线备份与常规回滚契约

export type ProbeSource = "internal_http" | "external_http" | "internal_tcp" | "external_tcp";
export type ProbeKind = "http" | "tcp";
export type ProbeHttpMethod = "GET" | "HEAD";
export type ProbeGapReason =
  | "missed_window"
  | "node_unreachable"
  | "sampler_error"
  | "worker_restart"
  | "executor_changed"
  | "policy_disabled"
  | "expired";
export type ProbeReason =
  | "ok" | "http_status" | "assertion_failed" | "timeout"
  | "unreachable" | "too_large" | "invalid_response" | "tcp_refused";

export interface ProbeSettings {
  probe_key: string;
  source: ProbeSource;
  kind: ProbeKind;
  service: string;
  port: number;
  path: string | null;
  method: ProbeHttpMethod;
  headers: Record<string, string>;
  expected_statuses: number[];
  body_contains: string | null;
  json_assertions: Record<string, string | number | boolean | null> | null;
  external_url: string | null;
  interval_seconds: number;
  timeout_seconds: number;
  failure_threshold: number;
  recovery_seconds: number;
  enabled: boolean;
}

export interface ProbeResult {
  status_code: number | null;
  duration_ms: number;
  passed: boolean;
  reason: ProbeReason;
}

export interface ProbePolicyRevision {
  command_id?: string;
  policy_id: string;
  probe_key: string;
  revision: number;
  settings: ProbeSettings;
  created_at: string;
}

export interface ProbeTrial {
  command_id?: string;
  trial_id: string;
  probe_key: string;
  settings: ProbeSettings;
  created_at: string;
  result: ProbeResult | null;
  expired: boolean;
}

export interface ObservedState {
  policy_id: string;
  sequence: number;
  executor_instance?: string | null;
  generation?: number | null;
  observed_at: string;
  received_at: string;
  result: ProbeResult;
  scheduled_at?: string | null;
  gap_before?: boolean;
  gap_reason?: ProbeGapReason | null;
  sampler_error?: string | null;
}

export interface DriftDifference {
  service: string;
  field: string;
  expected: string | null;
  actual: string | null;
}

export interface DriftRecordView {
  kind: "planned" | "partial" | "unexpected" | "matched";
  observed_at: string;
  differences: DriftDifference[];
}

export interface ProbeEntryView {
  probe_key: string;
  source: ProbeSource;
  available: boolean;
  policy: ProbePolicyRevision | null;
  trial: ProbeTrial | null;
  latest: ObservedState | null;
  last_success_at: string | null;
  coverage: ProbeCoverage;
  next_scheduled_at?: string | null;
  gap_reason?: ProbeGapReason | null;
  last_gap_at?: string | null;
  consecutive_gaps?: number;
  last_sampler_error?: string | null;
}

export interface ProbeOverviewView {
  can_manage: boolean;
  entries: ProbeEntryView[];
  drift: DriftRecordView | null;
}

export type NotificationChannelType = "webhook" | "slack" | "feishu" | "dingtalk" | "wecom" | "email_smtp";
export type NotificationSigningMode = "none" | "hmac_sha256" | "feishu_v2" | "dingtalk_v2";

export interface NotificationChannelView {
  channel_id: string;
  project_id: string;
  binding_id: string | null;
  name: string;
  channel_type: NotificationChannelType;
  target_url_display: string | null;
  allow_private_network: boolean;
  auth_header_name: string | null;
  signing_mode: NotificationSigningMode;
  smtp_host: string | null;
  smtp_port: number | null;
  smtp_from: string | null;
  smtp_to: string[];
  smtp_use_tls: boolean;
  has_secret: boolean;
  secret_sha256: string | null;
  timeout_seconds: number;
  max_retries: number;
  enabled: boolean;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface NotificationChannelListView {
  items: NotificationChannelView[];
}

export interface NotificationTestResult {
  channel_id: string;
  channel_type: NotificationChannelType;
  delivered: boolean;
  status_code: number | null;
  detail: string;
  tested_at: string;
}

export interface NotificationSettings {
  recipient_id: string;
  backup_id: string;
  delivery_seconds: number;
  ack_seconds: number;
  retry_seconds: number;
  cooldown_seconds: number;
  silence_until: string | null;
  channel_ids: string[];
}

export interface NotificationPolicyRevision {
  policy_id: string;
  command_id?: string;
  settings: NotificationSettings;
  revision: number;
  created_at: string;
}

export type NotificationChange = "opened" | "escalated" | "resolved" | "closed" | "remediation_stopped";
export type NotificationSuppressionReason =
  | "silenced" | "cooldown" | "incident_recovered" | "incident_acknowledged" | "channel_disabled";
export type NotificationEscalationReason = "delivery_failed" | "ack_timeout" | "manual_failed";
export type NotificationReconciliationStatus =
  | "none" | "query_pending" | "manual_required" | "manual_confirmed" | "manual_failed";
export type NotificationAttemptKind = "send" | "query" | "manual_resolve";
export type NotificationAttemptOutcome =
  | "in_progress" | "delivered" | "retryable_failed" | "failed"
  | "unknown" | "suppressed" | "manual_confirmed" | "manual_failed";
export type NotificationManualResolution = "confirmed_delivered" | "mark_failed" | "retry_query";

export interface NotificationAttemptView {
  attempt_id: string;
  attempt_no: number;
  kind: NotificationAttemptKind;
  started_at: string;
  finished_at?: string | null;
  outcome: NotificationAttemptOutcome;
  status_code?: number | null;
  detail?: string | null;
  external_ref?: string | null;
  actor_id?: string | null;
}

export interface NotificationDeliveryView {
  notification_id: string;
  channel_id?: string;
  policy_id?: string | null;
  policy_revision?: number;
  channel_name?: string | null;
  recipient_id: string;
  recipient_display_name?: string | null;
  change: NotificationChange;
  status: "pending" | "unknown" | "delivered" | "failed" | "suppressed";
  suppression_reason?: NotificationSuppressionReason | null;
  silence_until?: string | null;
  created_at: string;
  delivered_at: string | null;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  acknowledged_by_display_name?: string | null;
  attempts: number;
  next_attempt_at?: string | null;
  last_attempt_at?: string | null;
  last_status_code?: number | null;
  last_detail?: string | null;
  escalated_from_id?: string | null;
  escalation_reason?: NotificationEscalationReason | null;
  reconciliation_status?: NotificationReconciliationStatus;
  manual_resolved_by?: string | null;
  manual_resolved_at?: string | null;
  manual_resolution_note?: string | null;
  attempts_log?: NotificationAttemptView[];
}

export interface NotificationOverviewView {
  policy: NotificationPolicyRevision | null;
  channels?: NotificationChannelView[];
  channels_configured?: boolean;
  webhook_configured?: boolean;
  can_manage: boolean;
}

export type IncidentSource = "internal_http" | "external_http" | "internal_tcp" | "external_tcp" | "drift" | "container";
export type IncidentStatus = "investigating" | "observing" | "resolved" | "closed";

export interface TriggerSampleRefView {
  kind: "probe" | "container" | "drift";
  policy_id?: string | null;
  probe_key?: string | null;
  sequence?: number | null;
  scheduled_at?: string | null;
  observed_at: string;
  observation_id?: string | null;
  drift_id?: string | null;
}

export interface IncidentServiceOriginView {
  service: string;
  status: "confirmed" | "drifted" | "unverified" | "missing";
  origin_release_id?: string | null;
  origin_config_revision_id?: string | null;
  origin_plan_id?: string | null;
  origin_operation_id?: string | null;
  running_state?: string | null;
}

export interface IncidentLiveSourceView {
  version_status: "confirmed" | "mixed" | "unverified" | "not_deployed";
  observation_id?: string | null;
  observed_at?: string | null;
  environment_revision?: number | null;
  confirmed_plan_id?: string | null;
  confirmed_operation_id?: string | null;
  confirmed_release_id?: string | null;
  confirmed_config_revision_id?: string | null;
  active_operation_id?: string | null;
  services: IncidentServiceOriginView[];
  unverified_services: string[];
}

export type IncidentResponseKind = "investigation" | "restart" | "rollback" | "restore" | "repair" | "backmerge";
export type IncidentResponseOrigin = "manual" | "automatic";
export type IncidentResponseTargetKind =
  | "agent_run" | "restart_operation" | "deployment_plan" | "restore_operation" | "task";
export type IncidentRemediationStatus =
  | "active" | "waiting_action" | "waiting_observation" | "waiting_human" | "stopped" | "recovered";

export interface IncidentResponseItemView {
  response_id: string;
  incident_id: string;
  project_id: string;
  binding_id: string;
  kind: IncidentResponseKind;
  origin: IncidentResponseOrigin;
  target_kind: IncidentResponseTargetKind;
  target_id: string;
  observation_id?: string | null;
  observed_at?: string | null;
  environment_revision?: number | null;
  release_id?: string | null;
  target_services?: string[];
  delivery_id?: string | null;
  created_by?: string | null;
  created_by_display_name?: string | null;
  command_id?: string | null;
  created_at: string;
  live_status: string;
  live_detail?: string | null;
  summary?: string | null;
  finished_at?: string | null;
}

export interface IncidentResponseListView {
  incident_id: string;
  items: IncidentResponseItemView[];
}

export interface IncidentRemediationStateView {
  incident_id: string;
  status: IncidentRemediationStatus;
  investigate_count: number;
  restart_count: number;
  rollback_count: number;
  repair_count: number;
  rework_attempts_used: number;
  rework_attempts_limit: number;
  repair_budget_amount?: string | null;
  repair_budget_currency?: BudgetCurrency | null;
  repair_budget_spent: string;
  stop_reason?: string | null;
  pending_todo_kind?: string | null;
  pending_target_id?: string | null;
  last_action_kind?: IncidentResponseKind | null;
  last_response_id?: string | null;
  updated_at: string;
}

export interface IncidentView {
  incident_id: string;
  project_id: string;
  binding_id: string;
  environment_id: string;
  group_key?: string;
  source: IncidentSource;
  reason?: string;
  severity: "critical" | "warning";
  impact: string;
  policy_id?: string | null;
  command_id?: string | null;
  affected_services?: string[];
  status: IncidentStatus;
  opened_at: string;
  updated_at?: string;
  first_failed_at: string;
  last_observed_at?: string | null;
  trigger_sample?: TriggerSampleRefView | null;
  live_source?: IncidentLiveSourceView | null;
  owner_id: string | null;
  owner_display_name?: string | null;
  acknowledged_at?: string | null;
  acknowledged_by?: string | null;
  acknowledged_by_display_name?: string | null;
  has_business_probes?: boolean;
  required_probe_keys?: string[];
  previous_id: string | null;
  revision: number;
  resolved_at: string | null;
  closed_at: string | null;
  drift_id?: string | null;
  confirmed_plan_id?: string | null;
  confirmed_operation_id?: string | null;
  confirmed_release_id?: string | null;
  confirmed_services?: string[];
}

export interface IncidentDetailView {
  incident: IncidentView;
  services: string[];
  probes: ProbeEntryView[];
  policy: ProbePolicyRevision | null;
  samples: ObservedState[];
  drift: DriftRecordView | null;
  recovery: string[];
  notifications: NotificationDeliveryView[];
  deployment_id: string | null;
  active_operation_id: string | null;
  confirmed_plan_id?: string | null;
  confirmed_operation_id?: string | null;
  confirmed_release_id?: string | null;
  confirmed_services?: string[];
  incident_live_source?: IncidentLiveSourceView | null;
  current_runtime?: IncidentLiveSourceView | null;
  has_business_probes?: boolean;
  recovery_note?: string | null;
  responses?: IncidentResponseItemView[];
  remediation?: IncidentRemediationStateView | null;
}
export type IncidentDetail = IncidentDetailView;

export type InvestigationRequestedAction = "request_restart" | "request_rollback" | "request_repair";
export type DiagnosisRecommendation = InvestigationRequestedAction | "inspect" | "inspect_entry";

export interface DiagnosisReportView {
  generated_at: string;
  release_id: string | null;
  evidence: string[];
  inferences: string[];
  unknowns: string[];
  suggestions: string[];
  recommendation: DiagnosisRecommendation;
}

export interface InvestigationRunItemView {
  response_id: string;
  command_id: string;
  origin: IncidentResponseOrigin;
  run_id: string;
  session_id?: string | null;
  release_id?: string | null;
  observation_id?: string | null;
  budget: { amount: string; currency: BudgetCurrency };
  created_by?: string | null;
  created_at: string;
  run?: ReadonlyAgentRunDetail | null;
  run_state?: ReadonlyAgentRunDetail["state"] | null;
  reason_code?: string | null;
  agent_summary?: string | null;
  agent_requested_action?: InvestigationRequestedAction | null;
}

export interface InvestigationView {
  incident_id: string;
  report: DiagnosisReportView;
  can_start: boolean;
  budget: { amount: string; currency: BudgetCurrency } | null;
  run: ReadonlyAgentRunDetail | null;
  run_id: string | null;
  run_state: ReadonlyAgentRunDetail["state"] | null;
  reason_code: string | null;
  agent_summary: string | null;
  agent_requested_action: InvestigationRequestedAction | null;
  latest_response_id?: string | null;
  items?: InvestigationRunItemView[];
}

export type LogLevel = "DEBUG" | "INFO" | "WARN" | "ERROR" | "FATAL" | "OTHER";
export type LogStream = "stdout" | "stderr" | "tty";

export interface EvidenceLine {
  at: string;
  stream: LogStream;
  level?: LogLevel;
  message: string;
}

export interface EvidenceEvent {
  at: string;
  event_id: string;
  event_type: string;
}

export interface EvidenceMetric {
  at: string;
  period_seconds: 60 | 300;
  source: string;
  samples: number;
  state: "running" | "stopped" | "completed" | null;
  cpu_millicores: number | null;
  memory_bytes: number | null;
  duration_ms: number | null;
  failures: number;
  gap: boolean;
}

export interface EvidenceWindowView {
  binding_id?: string;
  service: string;
  since: string;
  until: string;
  truncated: boolean;
  log_gap: boolean;
  logs: EvidenceLine[];
  events: EvidenceEvent[];
  metrics: EvidenceMetric[];
}

export interface ServiceLogTailResponse {
  binding_id: string;
  service: string;
  lines: EvidenceLine[];
  truncated: boolean;
  log_gap: boolean;
  source: "live_node" | "stored_evidence";
}

export interface ServiceLogsStreamNotice {
  subscription_id: string;
  kind: "log" | "heartbeat" | "closed" | "error";
  data: unknown;
}

export type RestartStatus =
  | "pending" | "approved" | "expired" | "invalidated"
  | "issued" | "unknown" | "succeeded" | "not_started";

export interface RestartServiceSource {
  service: string;
  operation_id: string;
  release_id?: string | null;
  config_revision_id?: string | null;
  loaded_image_id?: string | null;
}

export interface RestartRequest {
  expected_environment_revision: number;
  services: string[];
  incident_id?: string | null;
  reason?: string | null;
}

export interface RestartPlanView {
  binding: { binding_id?: string; environment_id: string; target_id: string; installation_id?: string; namespace?: string };
  deployment_id?: string | null;
  environment_revision: number;
  release_id?: string | null;
  config_revision_id?: string | null;
  database_revision: string | null;
  services: string[];
  service_sources?: Record<string, RestartServiceSource>;
  loaded_image_ids: Record<string, string>;
  service_states: Record<string, "running" | "stopped" | "completed">;
  observation_id: string;
  state_digest?: string;
  executor_instance?: string;
  generation?: number;
  expires_at: string;
  impact: string;
}
export type RestartPlan = RestartPlanView;

export interface RestartResultView {
  operation_id?: string;
  status?: "succeeded" | "unknown" | "not_started";
  observed_at: string;
  container_digest?: string | null;
  before_digest: string | null;
  after_digest: string | null;
  loaded_image_ids?: Record<string, string>;
}

export interface RestartOperationView {
  operation_id: string;
  incident_id?: string | null;
  grant_id?: string | null;
  command_id?: string;
  approval_command_id?: string | null;
  status: RestartStatus;
  plan_digest: string;
  requested_by: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  preauthorization_revision?: number | null;
  revision?: number;
  reason?: string | null;
  plan: RestartPlanView;
  result: RestartResultView | null;
}
export type RestartOperation = RestartOperationView;

export interface RestartListView {
  items: RestartOperationView[];
  can_request: boolean;
  can_approve: boolean;
}

export interface RepairSourceView {
  binding_id?: string;
  environment_id: string;
  environment_revision: number;
  observation_id: string;
  observed_at: string;
  release_id: string;
  config_revision_id: string;
  database_revision: string | null;
  target_services?: string[];
  source_revision_id?: string | null;
  build_operation_id: string;
  repository_id: string;
  source_commit: string;
  services: Record<string, {
    state: "running" | "stopped" | "completed";
    loaded_image_id: string;
    release_id: string;
    config_revision_id: string;
    operation_id: string;
  }>;
}

export interface IncidentRepairView {
  command_id?: string;
  incident_id?: string;
  project_id?: string;
  task_id: string;
  source: RepairSourceView;
  maintenance_branch: string;
  acceptance_criteria: string;
  created_at: string;
  response_id?: string | null;
  origin?: IncidentResponseOrigin;
  delivery_id?: string | null;
  created_by?: string | null;
}

export interface IncidentRepairListView {
  incident_id: string;
  items: IncidentRepairView[];
}

export interface RepairProgressItemView {
  response_id: string;
  origin: IncidentResponseOrigin;
  repair_task_id: string;
  repair_state?: string | null;
  maintenance_branch?: string | null;
  delivery_id?: string | null;
  integrated_commit?: string | null;
  deployed_release_id?: string | null;
  deployment_id?: string | null;
  deployed_at?: string | null;
  backmerge_task_id?: string | null;
  backmerge_state?: string | null;
  backmerge_queue_state?: string | null;
  created_at?: string | null;
}

export interface IncidentRepairProgressView {
  incident_id?: string;
  status: IncidentStatus;
  resolved_at: string | null;
  repair_task_id: string | null;
  repair_state: string | null;
  maintenance_branch?: string | null;
  integrated_commit: string | null;
  deployed_release_id: string | null;
  deployment_id: string | null;
  deployed_at: string | null;
  backmerge_task_id: string | null;
  backmerge_state: string | null;
  backmerge_queue_state: string | null;
  items?: RepairProgressItemView[];
}

export type BackupStatus =
  | "pending" | "approved" | "issued" | "running" | "succeeded" | "failed"
  | "unknown" | "not_started" | "expired" | "invalidated" | "deleted";
export type RestoreStatus =
  | "pending" | "approved" | "issued" | "running" | "succeeded" | "failed"
  | "unknown" | "not_started" | "expired" | "invalidated";

export interface BackupArtifactEntry {
  kind: "database_dump" | "volume_archive";
  name: string;
  size_bytes: number;
  sha256: string;
}

export interface BackupOperationView {
  backup_id: string;
  project_id: string;
  binding_id: string;
  environment_id: string;
  operation_id: string;
  release_id: string | null;
  config_revision_id: string | null;
  database_revision: string | null;
  status: BackupStatus;
  plan_digest?: string | null;
  grant_id?: string | null;
  preauthorization_revision?: number | null;
  database_service?: string | null;
  volumes?: string[];
  start_before?: string | null;
  note: string | null;
  size_bytes: number | null;
  sha256_digest: string | null;
  encrypted: boolean;
  entries: BackupArtifactEntry[];
  reason_code: string | null;
  created_by: string;
  approved_by: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface BackupListView {
  items: BackupOperationView[];
  can_manage: boolean;
  can_approve: boolean;
}

export interface RestoreOperationView {
  restore_id: string;
  backup_id: string;
  project_id: string;
  binding_id: string;
  environment_id: string;
  operation_id: string;
  expected_sha256: string;
  expected_environment_revision: number;
  target_release_id: string | null;
  target_database_revision: string | null;
  status: RestoreStatus;
  plan_digest?: string | null;
  grant_id?: string | null;
  overwrite_summary?: string | null;
  overwrite_volumes?: string[];
  overwrite_database_service?: string | null;
  downtime_services?: string[];
  partial_overwrite?: boolean;
  touched_volumes?: string[];
  database_touched?: boolean;
  post_database_revision?: string | null;
  start_before?: string | null;
  reason_code: string | null;
  created_by: string;
  approved_by: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface RestoreListView {
  items: RestoreOperationView[];
}

export interface RollbackPlanResult {
  command_id: string;
  project_id: string;
  binding_id: string;
  outcome: "planned" | "migration_risk_confirmation_required" | "config_needed" | "rejected";
  code: string;
  target_release_id: string | null;
  source_deployment_id?: string | null;
  config_revision_id: string | null;
  suggested_config_revision_id?: string | null;
  suggested_parameters?: Record<string, string>;
  plan_id: string | null;
  plan_digest: string | null;
  readiness?: DeploymentReadiness | null;
  resources?: ResourceVector | null;
  available_capacity?: ResourceVector | null;
  missing_resources?: boolean;
  missing_parameters?: MissingParameterSlot[];
  missing_secret_slots?: MissingSecretSlot[];
  missing_config_files?: MissingConfigFileSlot[];
  current_database_revision: string | null;
  target_database_revision: string | null;
  risk_summary: string | null;
  todo_id?: string | null;
}

export type ProjectOperationKind =
  | "build"
  | "final_check"
  | "release_check"
  | "merge"
  | "preview"
  | "preview_stop"
  | "storage"
  | "runner_warmup"
  | "workspace"
  | "development"
  | "source"
  | "deployment"
  | "source_push"
  | "github_actions"
  | "restart"
  | "backup"
  | "restore";

export type ProjectOperationOwnerKind =
  | "task"
  | "human_test"
  | "environment"
  | "incident"
  | "project";

export interface ProjectOperationSummary {
  operation_id: string;
  kind: ProjectOperationKind;
  owner_kind: ProjectOperationOwnerKind;
  owner_id: string;
  command_id: string;
  record_id: string;
  authorization_action: string;
  input_version: string;
  control_revision: number | null;
  owner_name?: string | null;
  object_id?: string | null;
  object_name?: string | null;
  task_id?: string | null;
  action?: string | null;
  state: string;
  code?: string | null;
  summary?: string | null;
  created_at: string;
  updated_at?: string | null;
}

export interface ProjectOperationListView {
  items: ProjectOperationSummary[];
}

export interface ProjectOperationDetailView {
  summary: ProjectOperationSummary;
  detail: Json;
}
