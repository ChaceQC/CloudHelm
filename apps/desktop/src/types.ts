import type {
  ActionsOverview,
  ActionsResult,
  AgentSessionCumulativeUsage,
  AgentSessionInputView,
  AgentSessionTurnItem,
  AgentToolIoView,
  BackupOperationView,
  ComposeDeploymentPlan,
  ComposeEnvironmentConfig,
  ComposeNetwork,
  CurrentIdentity,
  CustomModelPricing,
  CustomModelSpec,
  DeliveryObject,
  DeliveryPolicy,
  DeploymentPlan,
  DeploymentView,
  EnvironmentState,
  EvidenceWindow,
  Incident,
  IncidentAction,
  IncidentDetail,
  IncidentLiveSource,
  IncidentRepair,
  IncidentRepairList,
  IncidentRepairProgress,
  IncidentResponseItem,
  IncidentResponseList,
  InvestigationRunItem,
  MergeQueueEntry,
  ModelConfigView,
  ModelRequestOptions,
  NotificationChannelView,
  NotificationOverview,
  NotificationView,
  PreviewAccessRequest,
  PreviewEnvironmentView,
  ProbeEntry,
  ProbeOverview,
  ProbeSettings,
  ProjectInbox,
  ProjectOperationSummary,
  ProjectView,
  ReleaseManifest,
  ReleaseView,
  RepairProgressItem,
  RepairSource,
  RestartList,
  RestartOperation,
  RestartPlan,
  RestartResult,
  RestoreOperationView,
  RoleBindingView,
  ServiceConfigPreviewItem,
  ServiceConfigRequirement,
  ServiceLogTailResponse,
  TaskAgentDiff,
  TaskAgentSessionSummary,
  TaskView,
  TriggerSampleRef,
  WorkItemView,
  WorkspaceBinding,
  WorkspaceDevelopmentEnvironmentListView,
  WorkspaceDevelopmentEnvironmentView,
} from "./hub-contract.generated";

export * from "./hub-contract.generated";

// ── 纯前端与 Tauri IPC 桥接协议类型 ──────────────────────────────────────────

export type Json = Record<string, unknown>;

export type SyncDomain =
  | "overview"
  | "inbox"
  | "tasks"
  | "merge_queue"
  | "releases"
  | "deployments"
  | "environments"
  | "incidents"
  | "operations"
  | "deliveries"
  | "project"
  | "actions";

export interface HubRequest {
  method: "GET" | "POST" | "PATCH" | "DELETE";
  route: string;
  body?: Json;
  idempotency_key?: string;
}

export interface PendingCommand extends HubRequest {
  generation: string;
}

export interface SavedAccount {
  account_id: string;
  base_url: string;
  dev_loopback: boolean;
  user_id: string;
  username: string | null;
  display_name: string;
  last_used_at: string;
  auto_login: boolean;
  has_saved_session: boolean;
}

export interface Connected {
  identity: CurrentIdentity;
  generation: string;
  base_url: string;
  account_id: string;
  saved: boolean;
}

export interface HubSessionRefreshedPayload {
  generation: string;
  identity: CurrentIdentity;
}

export interface HubSessionRevokedPayload {
  generation: string;
  code: string;
}

export interface CommandReceipt {
  command_id: string;
  idempotency_key: string;
  status: number;
  result: Json;
  affected_domains?: SyncDomain[];
  affected_binding_ids?: string[];
}

export interface CommandRejection {
  idempotency_key: string;
  status: number;
  code: string;
  message?: string;
  hint?: string;
  result: Json;
}

export interface HttpReply {
  status: number;
  body: Json;
  receipt: null;
}

export type Reply = HttpReply | { receipt: CommandReceipt } | { rejection: CommandRejection };

export type Connection =
  | "disconnected"
  | "connecting"
  | "syncing"
  | "live"
  | "offline"
  | "revoked"
  | "forbidden"
  | "incompatible";

// ── SSE 实时流帧协议类型（OpenAPI 仅覆盖 JSON 端点）──────────────────────────

export interface SyncEvent {
  cursor: number;
  event_id: string;
  project_id: string;
  aggregate_kind: string;
  aggregate_id: string;
  aggregate_version: number;
  event_type: string;
  schema_version: string;
  affected_domains?: SyncDomain[];
  affected_binding_ids?: string[];
}

export interface SyncBatch {
  schema_revision: "sync-r1";
  stream_id: string;
  cursor: number;
  events: SyncEvent[];
}

export type Batch = SyncBatch;

export interface SyncNotice {
  subscription_id: string;
  kind: string;
  data: Batch | { code?: string } | null;
}

export type AgentSessionState = TaskAgentSessionSummary["state"];
export type AgentSessionKind = TaskAgentSessionSummary["session_kind"];
export type AgentSessionTurnKind = AgentSessionTurnItem["kind"];
export type AgentSessionInputMode = AgentSessionInputView["mode"];
export type AgentSessionInputState = AgentSessionInputView["state"];
export type ToolDisplayKind = AgentToolIoView["display_kind"];

export interface AgentSessionMetrics {
  live?: boolean | null;
  context_tokens?: number | null;
  context_window_tokens?: number | null;
  context_usage_ratio?: number | null;
  input_tokens?: number | null;
  cached_input_tokens?: number | null;
  cache_write_tokens?: number | null;
  output_tokens?: number | null;
  ttft_ms?: number | null;
  generation_ms?: number | null;
  output_tps?: number | null;
  session_usage?: AgentSessionCumulativeUsage | null;
}

export type AgentSessionStreamFrameKind =
  | "request_started"
  | "thinking_delta"
  | "text_delta"
  | "tool_call"
  | "tool_result"
  | "user_message"
  | "input_queue"
  | "subagent"
  | "metrics"
  | "status"
  | "truncated";

export interface AgentSessionStreamFrame {
  schema_revision: "agent-session-stream-r1";
  session_id: string;
  run_id?: string | null;
  seq: number;
  kind: AgentSessionStreamFrameKind;
  created_at: string;
  request_sequence?: number | null;
  part_index?: number | null;
  request_record_id?: string | null;
  model_name?: string | null;
  api_protocol?: ApiProtocol | null;
  reasoning_effort?: ReasoningEffort | null;
  service_tier?: string | null;
  text?: string | null;
  input_id?: string | null;
  input_mode?: AgentSessionInputMode | null;
  input_state?: AgentSessionInputState | null;
  pending_inputs?: AgentSessionInputView[] | null;
  tool_call_id?: string | null;
  tool_name?: string | null;
  action?: string | null;
  display_kind?: ToolDisplayKind | null;
  tool_status?: "streaming" | "executing" | "returned" | "retry" | "deferred" | null;
  operation_id?: string | null;
  summary?: string | null;
  arguments_summary?: string | null;
  output_summary?: string | null;
  has_full_io?: boolean | null;
  duration_ms?: number | null;
  ok?: boolean | null;
  child_session_id?: string | null;
  child_title?: string | null;
  child_state?: AgentSessionState | null;
  session_state?: AgentSessionState | null;
  metrics?: AgentSessionMetrics | null;
}

export interface AgentSessionStreamStatus {
  schema_revision: "agent-session-stream-r1";
  session_id: string;
  run_id?: string | null;
  state: AgentSessionState;
  request_count: number;
  cursor: number;
  pending_input_count: number;
  pending_inputs: AgentSessionInputView[];
  metrics?: AgentSessionMetrics | null;
}

export interface AgentSessionStreamNotice {
  subscription_id: string;
  kind:
    | "chunk"
    | "status"
    | "done"
    | "end"
    | "access_revoked"
    | "unavailable"
    | "not_found"
    | "incompatible"
    | "offline"
    | "reset";
  data: unknown;
}

export interface ServiceLogsStreamNotice {
  subscription_id: string;
  kind: "log" | "heartbeat" | "closed" | "error";
  data: unknown;
}

// ── 通用结构体局部窄化（用于 DeploymentPlan.step_inputs 与 DeliveryObject.value）──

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

export interface TypedDeploymentStepInputs {
  artifact_prepare?: {
    images?: string[];
    artifact_routes?: Array<{ role: string; kind: string; registry_host?: string }>;
    [key: string]: unknown;
  };
  database_migrate?: {
    service?: string | null;
    from_revision?: string | null;
    to_revision?: string | null;
    [key: string]: unknown;
  };
  service_update: {
    order: string[];
    expected_loaded_image_ids: Record<string, string>;
    downtime_services: string[];
    [key: string]: unknown;
  };
  health_verify: {
    database_service: string | null;
    database_revision: string | null;
    probes: DeploymentHealthProbe[];
    http_probes?: DeploymentHealthProbe[];
    required_services?: string[];
    entry_endpoints?: DeployedAppEndpoint[];
    [key: string]: unknown;
  };
  [key: string]: Record<string, unknown> | undefined;
}

export interface AgentDiffFile {
  path: string;
  patch: string | null;
  binary: boolean;
  truncated: boolean;
  reason_code: string | null;
}

export type AgentDiff = Omit<TaskAgentDiff, "files"> & {
  files: AgentDiffFile[];
};

export type TypedDeploymentPlan = Omit<DeploymentPlan, "step_inputs" | "normalized_spec"> & {
  step_inputs: TypedDeploymentStepInputs;
  normalized_spec: ComposeDeploymentPlan & Record<string, unknown>;
};

export type Deployment = Omit<DeploymentView, "plan"> & {
  plan: Omit<DeliveryObject, "value"> & { value: TypedDeploymentPlan };
};

export type ReleaseListItem = Omit<ReleaseView, "value"> & {
  value: ReleaseManifest & Record<string, unknown>;
};

// ── 从 OpenAPI 生成类型派生的单行别名映射（严禁手写重复字段）────────────────

export type Identity = CurrentIdentity;
export type Project = ProjectView;
export type ProjectDeliveryPolicy = DeliveryPolicy;
export type ProjectAutomationInput = NonNullable<ProjectView["automation"]>;
export type Task = TaskView;
export type WorkItem = WorkItemView;
export type MemberRole = RoleBindingView["role"];
export type AcceptanceMode = MergeQueueEntry["acceptance_mode"];
export type BuildPlatform = NonNullable<DeploymentPlan["platform"]>;
export type ConfigRequirementScope = ServiceConfigRequirement["scope"];
export type ServiceConfigPreviewValueSource = NonNullable<ServiceConfigPreviewItem["value_source"]>;
export type ComposeNetworkSpec = ComposeNetwork;
export type DeploymentConfiguration = ComposeEnvironmentConfig;
export type DeploymentState = EnvironmentState;
export type ObservationStatus = DeploymentView["observation_status"];
export type ReleaseSourceKind = ReleaseManifest["source_kind"];
export type WorkspaceBindingView = WorkspaceBinding;
export type DevelopmentEnvironmentView = WorkspaceDevelopmentEnvironmentView;
export type DevelopmentEnvironmentListView = WorkspaceDevelopmentEnvironmentListView;
export type HumanTestEnvironment = PreviewEnvironmentView;
export type PreviewMode = PreviewEnvironmentView["preview_mode"] | "none";
export type PreviewAccessParameters = PreviewAccessRequest;
export type ApiProtocol = ModelConfigView["api_protocol"];
export type ReasoningEffort = NonNullable<ModelRequestOptions["reasoning_effort"]>;
export type PricingBasis = CustomModelPricing["basis"];
export type BudgetCurrency = "USD" | "CNY";
export type ResponseModelMatch = CustomModelSpec["response_model_match"];
export type MissingCachePolicy = CustomModelPricing["missing_cache_policy"];
export type ProjectActionsView = ActionsOverview;
export type ActionsResultReason = NonNullable<ActionsResult["reason"]>;
export type ActionsRunStatus = NonNullable<ActionsResult["status"]>;
export type ActionsRunConclusion = NonNullable<ActionsResult["conclusion"]>;
export type ProbeSource = ProbeEntry["source"];
export type ProbeHttpMethod = ProbeSettings["method"];
export type ProbeReason = NonNullable<NonNullable<ProbeEntry["latest"]>["result"]["reason"]>;
export type ProbeEntryView = ProbeEntry;
export type ProbeOverviewView = ProbeOverview;
export type NotificationChannelType = NotificationChannelView["channel_type"];
export type NotificationSigningMode = NotificationChannelView["signing_mode"];
export type NotificationDeliveryView = NotificationView;
export type NotificationManualResolution = NonNullable<IncidentAction["resolution"]>;
export type NotificationOverviewView = NotificationOverview;
export type IncidentView = Incident;
export type IncidentDetailView = IncidentDetail;
export type IncidentLiveSourceView = IncidentLiveSource;
export type TriggerSampleRefView = TriggerSampleRef;
export type IncidentResponseItemView = IncidentResponseItem;
export type IncidentResponseListView = IncidentResponseList;
export type InvestigationRunItemView = InvestigationRunItem;
export type InvestigationRequestedAction = "request_restart" | "request_rollback" | "request_repair";
export type EvidenceWindowView = EvidenceWindow;
export type LogLevel = ServiceLogTailResponse["lines"][number]["level"];
export type LogStream = ServiceLogTailResponse["lines"][number]["stream"];
export type RestartStatus = RestartOperation["status"];
export type RestartPlanView = RestartPlan;
export type RestartResultView = RestartResult;
export type RestartOperationView = RestartOperation;
export type RestartListView = RestartList;
export type RepairSourceView = RepairSource;
export type IncidentRepairView = IncidentRepair;
export type IncidentRepairListView = IncidentRepairList;
export type RepairProgressItemView = RepairProgressItem;
export type IncidentRepairProgressView = IncidentRepairProgress;
export type BackupStatus = BackupOperationView["status"];
export type RestoreStatus = RestoreOperationView["status"];
export type ProjectOperationKind = ProjectOperationSummary["kind"];
export type ProjectOperationOwnerKind = ProjectOperationSummary["owner_kind"];
export type InboxPendingApproval = NonNullable<ProjectInbox["pending_approvals"]>[number];
export type InboxConfigNeeded = NonNullable<ProjectInbox["config_needed"]>[number];
export type InboxIncidentAction = NonNullable<ProjectInbox["incident_actions"]>[number];
export type InboxPipelineItem = NonNullable<ProjectInbox["running_pipelines"]>[number];
export type InboxTaskAttention = NonNullable<ProjectInbox["task_attentions"]>[number];
export type InboxHumanTest = NonNullable<ProjectInbox["human_tests"]>[number];
